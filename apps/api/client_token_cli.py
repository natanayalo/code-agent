"""Operator CLI for minting, inspecting, revoking, and rotating scoped client tokens."""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from sqlalchemy.orm import Session, sessionmaker

from apps.api.client_tokens import (
    DEFAULT_TOKEN_TTL_DAYS,
    ClientTokenNotFoundError,
    ClientTokenStateError,
    ClientTokenValidationError,
    ClientTokenView,
    MintedClientToken,
    inspect_client_token,
    list_client_tokens,
    mint_client_token,
    revoke_client_token,
    rotate_client_token,
)
from apps.api.config import SystemConfig
from apps.api.task_service_factory import build_session_factory_from_env


def _split_csv_flags(values: Sequence[str] | None) -> list[str] | None:
    if values is None:
        return None
    items: list[str] = []
    for raw in values:
        parts = raw.split(",")
        items.extend(part.strip() for part in parts)
    return items


def _build_common_parent() -> argparse.ArgumentParser:
    parent = argparse.ArgumentParser(add_help=False)
    parent.add_argument(
        "--database-url-env",
        type=str,
        default=None,
        help="Optional environment variable name holding DATABASE_URL.",
    )
    parent.add_argument(
        "--json",
        action="store_true",
        dest="output_json",
        help="Emit machine-readable JSON output.",
    )
    return parent


def _add_mint_subparser(subparsers: Any, common: argparse.ArgumentParser) -> None:
    mint_parser = subparsers.add_parser("mint", parents=[common], help="Mint a new client token.")
    mint_parser.add_argument("--client-id", required=True, help="Stable client identifier.")
    mint_parser.add_argument(
        "--scope",
        action="append",
        required=True,
        help="Allowed scope (tasks:read, tasks:submit, tasks:cancel). Repeatable or CSV.",
    )
    mint_parser.add_argument(
        "--repo",
        action="append",
        required=True,
        help="Configured repository key from CODE_AGENT_ALLOWED_REPOS. Repeatable or CSV.",
    )
    mint_parser.add_argument(
        "--ttl-days",
        type=int,
        default=DEFAULT_TOKEN_TTL_DAYS,
        help=f"Token lifetime in days (default: {DEFAULT_TOKEN_TTL_DAYS}).",
    )


def _add_inspect_subparser(subparsers: Any, common: argparse.ArgumentParser) -> None:
    inspect_parser = subparsers.add_parser(
        "inspect",
        parents=[common],
        help="Inspect persisted token metadata without revealing secrets.",
    )
    target_group = inspect_parser.add_mutually_exclusive_group()
    target_group.add_argument("--token-id", help="Inspect one token by UUID.")
    target_group.add_argument("--client-id", help="Filter tokens by stable client identity.")
    inspect_parser.add_argument(
        "--active-only",
        action="store_true",
        help="Exclude revoked and expired tokens when listing.",
    )


def _add_revoke_subparser(subparsers: Any, common: argparse.ArgumentParser) -> None:
    revoke_parser = subparsers.add_parser(
        "revoke", parents=[common], help="Immediately revoke a token while retaining audit history."
    )
    revoke_parser.add_argument("--token-id", required=True, help="Token UUID to revoke.")
    revoke_parser.add_argument(
        "--reason",
        default="operator_revoked",
        help="Non-secret revocation reason stored in audit metadata.",
    )


def _add_rotate_subparser(subparsers: Any, common: argparse.ArgumentParser) -> None:
    rotate_parser = subparsers.add_parser(
        "rotate",
        parents=[common],
        help="Revoke an unrevoked token and mint a replacement keeping its client_id.",
    )
    rotate_parser.add_argument("--token-id", required=True, help="Token UUID to rotate.")
    rotate_parser.add_argument(
        "--scope",
        action="append",
        default=None,
        help="Optional replacement scopes; defaults to existing token scopes.",
    )
    rotate_parser.add_argument(
        "--repo",
        action="append",
        default=None,
        help="Optional replacement repository keys; defaults to existing token keys.",
    )
    rotate_parser.add_argument(
        "--ttl-days",
        type=int,
        default=DEFAULT_TOKEN_TTL_DAYS,
        help=f"Replacement token lifetime in days (default: {DEFAULT_TOKEN_TTL_DAYS}).",
    )
    rotate_parser.add_argument(
        "--reason",
        default="rotated",
        help="Revocation reason recorded on the replaced token.",
    )


def build_parser() -> argparse.ArgumentParser:
    """Construct the operator CLI parser for scoped client token management."""
    common = _build_common_parent()
    parser = argparse.ArgumentParser(
        prog="python -m apps.api.client_token_cli",
        description="Manage revocable, expiring, repository-scoped bridge bearer tokens.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    _add_mint_subparser(subparsers, common)
    _add_inspect_subparser(subparsers, common)
    _add_revoke_subparser(subparsers, common)
    _add_rotate_subparser(subparsers, common)
    return parser


def _resolve_session_factory(
    args: argparse.Namespace,
    environ: Mapping[str, str],
) -> sessionmaker[Session]:
    if args.database_url_env:
        url = environ.get(args.database_url_env, "").strip()
        if not url:
            raise RuntimeError(
                f"Environment variable '{args.database_url_env}' is not set or empty."
            )
        return build_session_factory_from_env({"DATABASE_URL": url})
    return build_session_factory_from_env(environ)


def _format_token_view(view: ClientTokenView) -> str:
    lines = [
        f"Token ID: {view.token_id}",
        f"Client ID: {view.client_id}",
        f"Status: {view.status}",
        f"Scopes: {', '.join(view.scopes)}",
        f"Repositories: {', '.join(view.repo_keys)}",
        f"Created At: {view.created_at.isoformat()}",
        f"Expires At: {view.expires_at.isoformat()}",
        f"Revoked At: {view.revoked_at.isoformat() if view.revoked_at else 'none'}",
        f"Revoked Reason: {view.revoked_reason or 'none'}",
        f"Rotated From: {view.rotated_from_token_id or 'none'}",
    ]
    return "\n".join(lines)


def _print_minted(result: MintedClientToken, *, as_json: bool) -> None:
    if as_json:
        print(json.dumps(result.model_dump(mode="json"), indent=2))
        return
    print(_format_token_view(result.metadata))
    print(f"Token: {result.token}")
    print("Notice: Save this bearer token now; it will not be shown again.")


def _handle_mint(
    args: argparse.Namespace,
    session_factory: sessionmaker[Session],
    system_config: SystemConfig,
) -> int:
    minted = mint_client_token(
        session_factory,
        client_id=args.client_id,
        scopes=_split_csv_flags(args.scope) or [],
        repo_keys=_split_csv_flags(args.repo) or [],
        system_config=system_config,
        ttl_days=args.ttl_days,
    )
    _print_minted(minted, as_json=args.output_json)
    return 0


def _handle_inspect(
    args: argparse.Namespace,
    session_factory: sessionmaker[Session],
) -> int:
    if args.token_id:
        view = inspect_client_token(session_factory, token_id=args.token_id)
        if args.output_json:
            print(json.dumps(view.model_dump(mode="json"), indent=2))
        else:
            print(_format_token_view(view))
        return 0

    views = list_client_tokens(
        session_factory,
        client_id=args.client_id,
        include_revoked=not args.active_only,
    )
    if args.active_only:
        views = [item for item in views if item.status == "active"]
    if args.output_json:
        print(json.dumps([item.model_dump(mode="json") for item in views], indent=2))
    elif not views:
        print("No matching scoped client tokens found.")
    else:
        print("\n---\n".join(_format_token_view(item) for item in views))
    return 0


def _handle_revoke(
    args: argparse.Namespace,
    session_factory: sessionmaker[Session],
) -> int:
    view, changed = revoke_client_token(
        session_factory,
        token_id=args.token_id,
        reason=args.reason,
    )
    if args.output_json:
        print(json.dumps({"changed": changed, "metadata": view.model_dump(mode="json")}, indent=2))
    else:
        print(_format_token_view(view))
        print(f"Changed: {'true' if changed else 'false'}")
    return 0


def _handle_rotate(
    args: argparse.Namespace,
    session_factory: sessionmaker[Session],
    system_config: SystemConfig,
) -> int:
    rotated = rotate_client_token(
        session_factory,
        token_id=args.token_id,
        system_config=system_config,
        scopes=_split_csv_flags(args.scope),
        repo_keys=_split_csv_flags(args.repo),
        ttl_days=args.ttl_days,
        reason=args.reason,
    )
    _print_minted(rotated, as_json=args.output_json)
    return 0


def run_cli(
    argv: Sequence[str] | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    session_factory: sessionmaker[Session] | None = None,
    system_config: SystemConfig | None = None,
) -> int:
    """Execute the operator token CLI and return a process exit code."""
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    resolved_env = os.environ if environ is None else environ

    try:
        resolved_factory = (
            session_factory
            if session_factory is not None
            else _resolve_session_factory(args, resolved_env)
        )
        resolved_config = (
            system_config if system_config is not None else SystemConfig.load_from_env(resolved_env)
        )
        handlers: dict[str, Callable[[], int]] = {
            "mint": lambda: _handle_mint(args, resolved_factory, resolved_config),
            "inspect": lambda: _handle_inspect(args, resolved_factory),
            "revoke": lambda: _handle_revoke(args, resolved_factory),
            "rotate": lambda: _handle_rotate(args, resolved_factory, resolved_config),
        }
        return handlers[args.command]()
    except (
        ClientTokenNotFoundError,
        ClientTokenStateError,
        ClientTokenValidationError,
        RuntimeError,
        ValueError,
    ) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


def main() -> None:
    """CLI entrypoint."""
    raise SystemExit(run_cli())


if __name__ == "__main__":  # pragma: no cover
    main()
