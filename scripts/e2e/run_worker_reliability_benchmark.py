"""Run frozen investigation pairs or explicitly import a reviewed publication."""

from __future__ import annotations

import argparse
import hashlib
import os
from pathlib import Path
from urllib.parse import urlparse

import httpx
from sqlalchemy import create_engine

from evaluation.m29_mutation_dispatcher import DisposableDbMemoryIsolationManager
from evaluation.m29_mutation_reviewer_client import OpenRouterNeutralReviewerClient
from evaluation.read_only_investigation_contract import (
    InvestigationManifest,
    import_verified_publication,
)
from evaluation.read_only_investigation_runner import DisposableInvestigationRunner
from repositories import create_session_factory, session_scope


def _is_loopback_url(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return host in {"127.0.0.1", "localhost", "::1", "host.docker.internal"}


def _run(args: argparse.Namespace) -> None:
    manifest = InvestigationManifest.model_validate_json(args.manifest.read_bytes())
    if not 0 <= args.start < (args.stop or len(manifest.cases)) <= len(manifest.cases):
        raise ValueError("The case range must be within the frozen manifest.")
    if args.output.exists():
        raise FileExistsError(f"Publication already exists at {args.output}")
    if not args.ack_disposable_stack:
        raise ValueError("--ack-disposable-stack is required for benchmark execution.")
    evaluator_url = args.evaluator_base_url.rstrip("/")
    api_key_eval = os.environ.get("OPENROUTER_API_KEY", "")
    if not api_key_eval and not _is_loopback_url(evaluator_url):
        raise KeyError("OPENROUTER_API_KEY is required for non-loopback evaluator endpoints.")
    memory = DisposableDbMemoryIsolationManager(os.environ["WORKER_RELIABILITY_DISPOSABLE_DB_URL"])
    api_key = os.environ["WORKER_RELIABILITY_DISPOSABLE_API_TOKEN"]
    with (
        httpx.Client(
            base_url=args.api_url, timeout=30.0, headers={"X-Webhook-Token": api_key}
        ) as client,
        httpx.Client(timeout=manifest.evaluator.budget.timeout_seconds) as evaluator,
    ):
        runner = DisposableInvestigationRunner(
            client=client,
            memory=memory,
            fixture=args.fixture,
            workspace_root=args.workspace_root,
            manifest=manifest,
            reviewer=OpenRouterNeutralReviewerClient(
                api_key=api_key_eval,
                base_url=evaluator_url,
                httpx_client=evaluator,
            ),
        )
        publication = runner.run(start=args.start, stop=args.stop)
    with args.output.open("xb") as file:
        data = publication.model_dump_json(indent=2).encode()
        file.write(data)
    print(f"Publication SHA-256 {hashlib.sha256(data).hexdigest()}")
    print(f"Prompt digest {publication.cohort.prompt_set_digest}")
    print(f"Acceptance rules digest {publication.cohort.acceptance_rules_digest}")


def _import(args: argparse.Namespace) -> None:
    engine = create_engine(os.environ["WORKER_RELIABILITY_PUBLISH_DB_URL"])
    try:
        with session_scope(create_session_factory(engine)) as session:
            count = import_verified_publication(
                session, args.publication.read_bytes(), expected_sha256=args.sha256
            )
    finally:
        engine.dispose()
    print(f"Verified {count} benchmark pairs in the destination database.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run")
    run.add_argument("--manifest", required=True, type=Path)
    run.add_argument("--fixture", required=True, type=Path)
    run.add_argument("--workspace-root", required=True, type=Path)
    run.add_argument("--api-url", required=True)
    run.add_argument("--evaluator-base-url", default="https://openrouter.ai/api/v1")
    run.add_argument("--output", required=True, type=Path)
    run.add_argument("--start", type=int, default=0)
    run.add_argument("--stop", type=int)
    run.add_argument("--ack-disposable-stack", action="store_true")
    run.set_defaults(handler=_run)
    publish = commands.add_parser("import")
    publish.add_argument("--publication", required=True, type=Path)
    publish.add_argument("--sha256", required=True)
    publish.set_defaults(handler=_import)
    arguments = parser.parse_args()
    arguments.handler(arguments)


if __name__ == "__main__":
    main()
