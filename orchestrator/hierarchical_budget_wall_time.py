"""Timeline human-wait exclusion helpers for hierarchical budget wall-clock accounting."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime

from orchestrator.state import OrchestratorState, TaskTimelineEventState

_APPROVAL_CLOSE_EVENTS = frozenset({"approval_granted", "approval_rejected"})
_INTERACTION_CLOSE_EVENTS = frozenset({"interaction_resolved", "human_interaction_resolved"})


def _to_utc(dt: datetime) -> datetime:
    """Normalize a datetime to UTC for safe timeline arithmetic."""
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


def _is_actual_approval_request(event: TaskTimelineEventState) -> bool:
    """Distinguish blocking approval requests from no-op `approval not required` markers."""
    if isinstance(event.payload, Mapping) and event.payload.get("required") is False:
        return False
    if isinstance(event.message, str) and event.message.strip() == "Approval not required.":
        return False
    return True


def _merge_interval_seconds(intervals: list[tuple[datetime, datetime]]) -> float:
    """Merge overlapping pause intervals and return total elapsed seconds."""
    valid = sorted((start, end) for start, end in intervals if end > start)
    if not valid:
        return 0.0

    merged_start, merged_end = valid[0]
    total_seconds = 0.0
    for start, end in valid[1:]:
        if start <= merged_end:
            if end > merged_end:
                merged_end = end
        else:
            total_seconds += (merged_end - merged_start).total_seconds()
            merged_start, merged_end = start, end

    total_seconds += (merged_end - merged_start).total_seconds()
    return total_seconds


def compute_human_wait_seconds(events: Sequence[TaskTimelineEventState]) -> float:
    """Return total seconds spent waiting on human approval or interaction resolution."""
    timestamped = [
        (_to_utc(event.created_at), event.sequence_number, idx, event)
        for idx, event in enumerate(events)
        if event.created_at is not None
    ]
    if len(timestamped) < 2:
        return 0.0

    timestamped.sort(key=lambda item: (item[0], item[1], item[2]))
    max_ts = timestamped[-1][0]

    intervals: list[tuple[datetime, datetime]] = []
    pending_approval: datetime | None = None
    pending_interaction: datetime | None = None

    for ts, _seq, _idx, event in timestamped:
        etype = str(event.event_type or "").strip().lower()
        if etype == "approval_requested" and _is_actual_approval_request(event):
            if pending_approval is None:
                pending_approval = ts
        elif etype in _APPROVAL_CLOSE_EVENTS:
            if pending_approval is not None:
                intervals.append((pending_approval, ts))
                pending_approval = None
        elif etype == "interaction_requested":
            if pending_interaction is None:
                pending_interaction = ts
        elif etype in _INTERACTION_CLOSE_EVENTS:
            if pending_interaction is not None:
                intervals.append((pending_interaction, ts))
                pending_interaction = None
            elif pending_approval is not None:
                intervals.append((pending_approval, ts))
                pending_approval = None

    if pending_approval is not None:
        intervals.append((pending_approval, max_ts))
    if pending_interaction is not None:
        intervals.append((pending_interaction, max_ts))

    return _merge_interval_seconds(intervals)


def compute_wall_seconds_used(state: OrchestratorState) -> float:
    """Return active wall-clock seconds excluding human approval and interaction waits."""
    created_ats = [
        _to_utc(event.created_at) for event in state.timeline_events if event.created_at is not None
    ]
    timeline_span = (
        (max(created_ats) - min(created_ats)).total_seconds() if len(created_ats) >= 2 else 0.0
    )
    active_timeline_span = max(
        timeline_span - compute_human_wait_seconds(state.timeline_events), 0.0
    )

    all_results = [
        state.result,
        *(outcome.result for outcome in state.node_outcomes),
        *(phase.result for phase in state.scout_phase_results),
    ]
    summed_wall = sum(
        float(result.budget_usage.get("wall_clock_seconds") or 0.0)
        for result in all_results
        if result and result.budget_usage
    )
    return max(active_timeline_span, summed_wall)
