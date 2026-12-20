"""Unit tests for deterministic scoring / workflow rules."""

from __future__ import annotations

import pytest

from app.models.enums import ClashMode, IssueStatus
from app.services.scoring import (
    InvalidStatusTransition,
    clash_severity,
    compute_accuracy_pct,
    fingerprint,
    ids_severity,
    validate_transition,
)


def test_ids_severity_mapping() -> None:
    assert ids_severity("property", target="FireRating") == 4
    assert ids_severity("property", target="LoadBearing") == 4
    assert ids_severity("property", target="IsExternal") == 3
    assert ids_severity("material") == 3
    assert ids_severity("attribute") == 2
    assert ids_severity("classification") == 2
    assert ids_severity("entity") == 2
    assert ids_severity("Property", target="Pset_WallCommon.FireRating") == 3


def test_clash_severity_mapping() -> None:
    assert clash_severity(ClashMode.COLLISION) == 5
    assert clash_severity("intersection") == 4
    # Clearance ratio = distance / required clearance
    assert clash_severity("clearance", distance=0.03, clearance=0.1) == 4  # 30 %
    assert clash_severity("clearance", distance=0.035, clearance=0.1) == 4  # 35 %
    assert clash_severity("clearance", distance=0.05, clearance=0.1) == 3  # 50 %
    assert clash_severity("clearance", distance=0.07, clearance=0.1) == 3  # 70 %
    assert clash_severity("clearance", distance=0.08, clearance=0.1) == 2  # 80 %
    assert clash_severity("clearance", distance=0.0, clearance=None) == 2
    assert clash_severity("clearance", distance=0.0, clearance=0.0) == 2


def test_compute_accuracy_pct() -> None:
    assert compute_accuracy_pct(8, 12) == 66.67
    assert compute_accuracy_pct(12, 12) == 100.0
    assert compute_accuracy_pct(0, 12) == 0.0
    assert compute_accuracy_pct(0, 0) is None


@pytest.mark.parametrize(
    ("current", "new"),
    [
        (IssueStatus.UNREVIEWED, IssueStatus.IN_REVIEW),
        (IssueStatus.UNREVIEWED, IssueStatus.RESOLVED),
        (IssueStatus.UNREVIEWED, IssueStatus.EXCEPTION),
        (IssueStatus.UNREVIEWED, IssueStatus.FALSE_POSITIVE),
        (IssueStatus.IN_REVIEW, IssueStatus.UNREVIEWED),
        (IssueStatus.IN_REVIEW, IssueStatus.RESOLVED),
        (IssueStatus.RESOLVED, IssueStatus.IN_REVIEW),
        (IssueStatus.EXCEPTION, IssueStatus.IN_REVIEW),
        (IssueStatus.FALSE_POSITIVE, IssueStatus.IN_REVIEW),
        (IssueStatus.RESOLVED, IssueStatus.RESOLVED),
    ],
)
def test_valid_transitions(current: IssueStatus, new: IssueStatus) -> None:
    validate_transition(current, new)


@pytest.mark.parametrize(
    ("current", "new"),
    [
        (IssueStatus.RESOLVED, IssueStatus.UNREVIEWED),
        (IssueStatus.RESOLVED, IssueStatus.FALSE_POSITIVE),
        (IssueStatus.RESOLVED, IssueStatus.EXCEPTION),
        (IssueStatus.FALSE_POSITIVE, IssueStatus.RESOLVED),
        (IssueStatus.EXCEPTION, IssueStatus.FALSE_POSITIVE),
    ],
)
def test_invalid_transitions_raise(current: IssueStatus, new: IssueStatus) -> None:
    with pytest.raises(InvalidStatusTransition) as excinfo:
        validate_transition(current, new)
    assert "Allowed:" in str(excinfo.value)


def test_invalid_transition_message_lists_allowed_states() -> None:
    with pytest.raises(InvalidStatusTransition) as excinfo:
        validate_transition(IssueStatus.RESOLVED, IssueStatus.UNREVIEWED)
    message = str(excinfo.value)
    assert "resolved" in message and "unreviewed" in message
    assert "in_review" in message


def test_fingerprint_is_stable_and_normalised() -> None:
    assert fingerprint("clash", "abc", "def") == fingerprint("clash", "abc", "def")
    assert fingerprint(" clash ", "ABC") == fingerprint("clash", "abc")
    assert fingerprint("clash", "abc", "def") != fingerprint("clash", "def", "abc")
