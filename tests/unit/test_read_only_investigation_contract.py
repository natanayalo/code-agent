"""Frozen investigation manifests and blinded, no-fallback review requests."""

import hashlib
import json
from unittest.mock import MagicMock

import httpx
import pytest

from evaluation.m29_mutation_reviewer_client import OpenRouterNeutralReviewerClient
from evaluation.read_only_investigation_contract import (
    RUBRIC_SYSTEM_PROMPT,
    GroundTruthAssertion,
    InvestigationCase,
    InvestigationManifest,
)
from evaluation.read_only_investigation_runner import DisposableInvestigationRunner


def _manifest() -> InvestigationManifest:
    return InvestigationManifest.model_validate(
        {
            "fixture_revision": "a" * 40,
            "fixture_ref": "frozen-fixture-v1",
            "repo_key": "fixture",
            "baseline_profile": "codex-native-executor-read-only",
            "candidate_profile": "antigravity-native-executor-read-only",
            "evaluator": {
                "provider": "qwen",
                "model": "rubric-model",
                "system_prompt_sha256": hashlib.sha256(RUBRIC_SYSTEM_PROMPT.encode()).hexdigest(),
                "fallback_policy": "none",
            },
            "cases": [
                {
                    "case_id": "stale-cache",
                    "prompt": "Explain why a deleted record is still visible.",
                    "assertions": [
                        {
                            "file": "fixture/cache.py",
                            "symbol": "delete",
                            "root_cause_fact": "Delete leaves the read cache populated.",
                        }
                    ],
                }
            ],
        }
    )


def test_prompt_and_ground_truth_edits_start_new_cohorts():
    frozen = _manifest()
    case = InvestigationCase(
        case_id="stale-cache",
        prompt="Identify the cache bug.",
        assertions=(
            GroundTruthAssertion(
                file="fixture/cache.py",
                symbol="delete",
                root_cause_fact="Delete skips invalidation.",
            ),
        ),
    )
    changed = frozen.model_copy(update={"cases": (case,)})
    assert frozen.policy().comparison_version != changed.policy().comparison_version
    assert frozen.policy().prompt_set_digest != changed.policy().prompt_set_digest
    assert frozen.policy().acceptance_rules_digest != changed.policy().acceptance_rules_digest


@pytest.mark.parametrize("returned_model", ["qwen/rubric-model", "qwen/unexpected-model"])
def test_report_uses_pinned_blinded_rubric_and_disallows_fallback(returned_model):
    manifest = _manifest()
    answer = "Anonymous fixture answer and frozen assertions."

    def reply(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        assert payload["model"] == "qwen/rubric-model"
        assert payload["provider"] == {"allow_fallbacks": False}
        assert payload["messages"][0]["content"] == RUBRIC_SYSTEM_PROMPT
        assert payload["messages"][1]["content"] == answer
        return httpx.Response(
            200,
            json={
                "model": returned_model,
                "choices": [{"message": {"content": '{"passed":true,"blocking_findings":[]}'}}],
            },
        )

    with httpx.Client(transport=httpx.MockTransport(reply)) as http:
        client = OpenRouterNeutralReviewerClient(httpx_client=http, api_key="synthetic")
        result = client.review_blinded_answer(
            answer,
            manifest.evaluator,
            system_prompt=RUBRIC_SYSTEM_PROMPT,
        )
    matched = returned_model == "qwen/rubric-model"
    assert result.passed is matched
    assert result.evaluator_identity_status == ("verified" if matched else "mismatched")


def _runner_with_mock_reviewer(
    manifest: InvestigationManifest,
) -> tuple[DisposableInvestigationRunner, MagicMock]:
    runner = DisposableInvestigationRunner.__new__(DisposableInvestigationRunner)
    runner.manifest = manifest
    runner.policy = manifest.policy()
    reviewer = MagicMock()
    reviewer.review_blinded_answer.return_value = MagicMock(
        fallback_attempted=False,
        evaluator_identity_status="verified",
        passed=True,
    )
    runner.reviewer = reviewer
    return runner, reviewer


@pytest.mark.parametrize(
    "answer",
    [
        "The delete method leaves the read cache populated.",
        "In fixture/cache.py, the DELETE method leaves the read cache populated.",
        "In fixture/other.py, delete skips invalidation.",
    ],
)
def test_evaluate_answer_rejects_missing_file_or_symbol_before_calling_reviewer(answer):
    manifest = _manifest()
    runner, reviewer = _runner_with_mock_reviewer(manifest)
    passed, exclusion = runner._evaluate_answer(manifest.cases[0], answer)
    assert (passed, exclusion) == (False, None)
    reviewer.review_blinded_answer.assert_not_called()


@pytest.mark.parametrize(
    "answer",
    [
        "In fixture/cache.py, delete leaves the read cache populated.",
        "In CACHE.PY, delete leaves the read cache populated.",
    ],
)
def test_evaluate_answer_invokes_reviewer_when_file_and_symbol_are_cited(answer):
    manifest = _manifest()
    runner, reviewer = _runner_with_mock_reviewer(manifest)
    passed, exclusion = runner._evaluate_answer(manifest.cases[0], answer)
    assert (passed, exclusion) == (True, None)
    reviewer.review_blinded_answer.assert_called_once()


def _same_provider_manifest(
    *,
    worker: str,
    profile: str,
    baseline_model: str,
    baseline_effort: str,
    candidate_model: str,
    candidate_effort: str,
) -> InvestigationManifest:
    base = _manifest().model_dump(mode="python")
    base.update(
        {
            "baseline_worker": worker,
            "candidate_worker": worker,
            "baseline_profile": profile,
            "candidate_profile": profile,
            "baseline_model": baseline_model,
            "baseline_reasoning_effort": baseline_effort,
            "candidate_model": candidate_model,
            "candidate_reasoning_effort": candidate_effort,
        }
    )
    return InvestigationManifest.model_validate(base)


def test_same_provider_manifest_rejects_identical_arms_and_missing_models():
    with pytest.raises(ValueError, match="explicit baseline_model and candidate_model"):
        base = _manifest().model_dump(mode="python")
        base.update({"baseline_worker": "codex", "candidate_worker": "codex"})
        InvestigationManifest.model_validate(base)

    with pytest.raises(ValueError, match="must differ in model or reasoning effort"):
        _same_provider_manifest(
            worker="antigravity",
            profile="antigravity-native-executor-read-only",
            baseline_model="gemini-helium",
            baseline_effort="medium",
            candidate_model="gemini-helium",
            candidate_effort="medium",
        )


def test_same_provider_policy_submission_and_blinding():
    manifest = _same_provider_manifest(
        worker="codex",
        profile="codex-native-executor-read-only",
        baseline_model="gpt-6-luna",
        baseline_effort="high",
        candidate_model="gpt-6.2-sol",
        candidate_effort="medium",
    )
    policy = manifest.policy()
    cross_policy = _manifest().policy()
    assert policy.comparison_version != cross_policy.comparison_version
    assert policy.expected_stage_configs_for_arm("baseline")["investigation"].model == "gpt-6-luna"
    assert (
        policy.expected_stage_configs_for_arm("candidate")["investigation"].model == "gpt-6.2-sol"
    )

    captured: list[dict] = []
    runner, reviewer = _runner_with_mock_reviewer(manifest)
    runner.client = MagicMock()
    runner.sessions = MagicMock()
    fake_task = MagicMock(constraints={"traffic_source": "benchmark"})
    runner.sessions.return_value.__enter__.return_value.get.return_value = fake_task

    def fake_post(_path: str, *, json: dict) -> MagicMock:
        captured.append(json)
        resp = MagicMock()
        resp.json.return_value = {
            "task_id": f"task-{len(captured)}",
            "session_id": f"sess-{len(captured)}",
            "status": "completed",
            "task_text": manifest.cases[0].prompt,
            "created_at": "2026-12-20T00:00:00Z",
            "updated_at": "2026-12-20T00:00:00Z",
        }
        return resp

    runner.client.post.side_effect = fake_post
    runner._submit(
        manifest.cases[0],
        "baseline",
        "codex",
        manifest.baseline_profile,
        policy.baseline_identity_override,
    )
    runner._submit(
        manifest.cases[0],
        "candidate",
        "codex",
        manifest.candidate_profile,
        policy.candidate_identity_override,
    )
    assert captured[0]["constraints"]["codex_model"] == "gpt-6-luna"
    assert captured[0]["constraints"]["codex_reasoning_effort"] == "high"
    assert captured[1]["constraints"]["codex_model"] == "gpt-6.2-sol"
    assert captured[1]["constraints"]["codex_reasoning_effort"] == "medium"
    assert (
        captured[0]["session"]["external_thread_id"] != captured[1]["session"]["external_thread_id"]
    )

    answer = "In fixture/cache.py, delete skips invalidation (compared gpt-6-luna vs gpt-6.2-sol)."
    passed, _ = runner._evaluate_answer(manifest.cases[0], answer)
    assert passed is True
    sent_payload = reviewer.review_blinded_answer.call_args.args[0]
    assert "gpt-6-luna" not in sent_payload
    assert "gpt-6.2-sol" not in sent_payload


def test_local_evaluator_endpoint_omits_openrouter_provider_and_api_key():
    manifest = _manifest()

    def reply(request: httpx.Request) -> httpx.Response:
        assert request.url == httpx.URL("http://127.0.0.1:18123/v1/chat/completions")
        assert "authorization" not in request.headers
        payload = json.loads(request.content)
        assert payload["model"] == "rubric-model"
        assert "provider" not in payload
        return httpx.Response(
            200,
            json={
                "model": "rubric-model",
                "choices": [{"message": {"content": '{"passed":true,"blocking_findings":[]}'}}],
            },
        )

    with httpx.Client(transport=httpx.MockTransport(reply)) as http:
        client = OpenRouterNeutralReviewerClient(
            api_key="",
            base_url="http://127.0.0.1:18123/v1",
            httpx_client=http,
        )
        result = client.review_blinded_answer(
            "Anonymous answer",
            manifest.evaluator,
            system_prompt=RUBRIC_SYSTEM_PROMPT,
        )
    assert result.passed is True
    assert result.evaluator_identity_status == "verified"
