"""Verify the reviewed PR revision and merge it through SeenemAll's GitHub App."""

from __future__ import annotations

import re
from typing import Any

import httpx

from apps.api.seenemall_releases import REPOSITORY

REVIEWER = "natanayalo"
MERGE_BOT = "seenemall-code-agent[bot]"
SHA = re.compile(r"[a-f0-9]{40}")


class MergeNotReady(ValueError):
    """The PR no longer meets the requirements for a dashboard merge."""


def _pull(client: httpx.Client, number: int) -> dict[str, Any]:
    response = client.get(f"pulls/{number}")
    response.raise_for_status()
    pull = response.json()
    if pull["base"]["repo"]["full_name"].lower() != REPOSITORY.lower():
        raise MergeNotReady("Select a SeenemAll pull request.")
    if pull["base"]["ref"] != "master":
        raise MergeNotReady("The pull request must target master.")
    return pull


def _review_decision(client: httpx.Client, number: int) -> dict[str, Any]:
    decision: dict[str, Any] = {}
    page = 1
    while True:
        response = client.get(f"pulls/{number}/reviews", params={"per_page": 100, "page": page})
        response.raise_for_status()
        for review in response.json():
            if (review.get("user") or {}).get("login") == REVIEWER and review.get("state") in (
                "APPROVED",
                "CHANGES_REQUESTED",
                "DISMISSED",
            ):
                decision = review
        if "next" not in response.links:
            return decision
        page += 1


def check_ready(client: httpx.Client, number: int, head: str, *, existing: bool = False) -> bool:
    pull = _pull(client, number)
    if pull["head"]["sha"] != head:
        raise MergeNotReady(
            "This pull request changed. Refresh the card and review the new revision."
        )
    if existing and pull.get("merged") and (pull.get("merged_by") or {}).get("login") == MERGE_BOT:
        return False
    if pull["state"] != "open" or pull.get("draft"):
        raise MergeNotReady("The pull request must be open and ready for review.")
    if pull.get("mergeable") is not True or pull.get("mergeable_state") != "clean":
        raise MergeNotReady("Wait for the merge checks to pass on GitHub.")
    review = _review_decision(client, number)
    if review.get("state") != "APPROVED" or review.get("commit_id") != head:
        raise MergeNotReady("Approve this revision on GitHub first.")
    return True


def merge_reviewed_head(client: httpx.Client, number: int, head: str) -> None:
    response = client.put(f"pulls/{number}/merge", json={"sha": head, "merge_method": "squash"})
    if response.status_code in {405, 409}:
        pull = _pull(client, number)
        if (
            pull.get("merged") is True
            and pull["head"]["sha"] == head
            and (pull.get("merged_by") or {}).get("login") == MERGE_BOT
        ):
            return
        raise MergeNotReady("GitHub could not merge this revision. Check the PR before retrying.")
    response.raise_for_status()
    result = response.json()
    if result.get("merged") is not True or not SHA.fullmatch(result.get("sha") or ""):
        raise MergeNotReady("GitHub did not confirm the merge.")
