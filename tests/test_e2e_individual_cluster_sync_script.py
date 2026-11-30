"""Unit coverage for the standalone cluster-sync E2E qualification helpers."""

from __future__ import annotations

import pytest

from scripts.e2e_individual_cluster_sync import (
    HttpResult,
    QualificationError,
    assert_sync_response,
    discover_cluster_name,
)


def _result(payload: object, *, status: int = 200) -> HttpResult:
    import json

    return HttpResult(status=status, body=json.dumps(payload), payload=payload)


def test_discover_cluster_name_requires_one_named_cluster() -> None:
    assert discover_cluster_name([{"name": "mock-cluster"}]) == "mock-cluster"

    with pytest.raises(QualificationError, match="exactly one cluster"):
        discover_cluster_name([])
    with pytest.raises(QualificationError, match="no string name"):
        discover_cluster_name([{"name": None}])


@pytest.mark.parametrize(
    ("label", "payload", "action", "dry_run"),
    [
        (
            "dry run",
            {"action": "dry_run", "dry_run": True, "error": None},
            "dry_run",
            True,
        ),
        (
            "first sync",
            {"action": "created", "dry_run": False, "error": None},
            "created",
            False,
        ),
        (
            "repeat sync",
            {"action": "unchanged", "dry_run": False, "error": None},
            "unchanged",
            False,
        ),
    ],
)
def test_assert_sync_response_accepts_qualification_sequence(
    label: str,
    payload: dict[str, object],
    action: str,
    dry_run: bool,
) -> None:
    assert_sync_response(
        _result(payload),
        label=label,
        expected_action=action,
        expected_dry_run=dry_run,
    )


def test_assert_sync_response_rejects_plugin_config_regression() -> None:
    payload = {
        "action": "error",
        "dry_run": False,
        "error": "Could not import PLUGINS CONFIG from configuration.py",
    }

    with pytest.raises(QualificationError, match="PLUGINS CONFIG"):
        assert_sync_response(
            _result(payload),
            label="first sync",
            expected_action="created",
            expected_dry_run=False,
        )


@pytest.mark.parametrize(
    "result",
    [
        _result({"action": "updated", "dry_run": False, "error": None}),
        _result({"action": "unchanged", "dry_run": True, "error": None}),
        _result({"action": "unchanged", "dry_run": False, "error": "failed"}),
        _result({"action": "unchanged", "dry_run": False, "error": None}, status=500),
    ],
)
def test_assert_sync_response_rejects_non_idempotent_or_failed_repeat(
    result: HttpResult,
) -> None:
    with pytest.raises(QualificationError):
        assert_sync_response(
            result,
            label="repeat sync",
            expected_action="unchanged",
            expected_dry_run=False,
        )
