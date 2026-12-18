"""Frozen investigation manifests and blinded, no-fallback review requests."""

import hashlib
import json

import httpx
import pytest

from evaluation.m29_mutation_reviewer_client import OpenRouterNeutralReviewerClient
from evaluation.read_only_investigation_contract import (
    RUBRIC_SYSTEM_PROMPT,
    GroundTruthAssertion,
    InvestigationCase,
    InvestigationManifest,
)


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
