"""A job's disc backup stays after its rip until every title ever ticked has ripped, whatever is ticked now
(owner's rule 2026-12-10). The backend decides at rip-complete, for every job (`backup_hold`)."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

os.environ.setdefault("DATABASE_URL", "postgresql://x:x@localhost/x")
os.environ.setdefault("ARM_SERVICE_TOKEN", "tok-service")

import pytest  # noqa: E402

import arm_backend.backup_hold as hold_module  # noqa: E402
import arm_backend.raw_backup as raw_backup_module  # noqa: E402
from arm_backend.backup_hold import backup_holders, settle_backup, was_ever_ticked  # noqa: E402
from arm_common import JobStatus, TrackStatus  # noqa: E402
from arm_common.models import Track  # noqa: E402
from tests.test_choose_titles import _db, _job, _menu, _title  # noqa: E402
from tests.test_retry_failed import _SERVICE_AUTH, JOB_ID, _backup, _Hub, _ripper  # noqa: E402

_Q, _IP, _D, _F, _S = (
    TrackStatus.QUEUED,
    TrackStatus.IN_PROGRESS,
    TrackStatus.DONE,
    TrackStatus.FAILED,
    TrackStatus.SKIPPED,
)


@pytest.fixture
def raw_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(raw_backup_module.settings, "RAW_ROOT", str(tmp_path))
    return tmp_path


def _track(status: TrackStatus, *, excluded: bool, attempts: int) -> Track:
    track = _title(1, status=status, excluded=excluded)
    track.attempts = attempts
    return track


@pytest.mark.parametrize(
    ("status", "excluded", "attempts", "ticked"),
    [
        (_Q, False, 0, True),
        (_Q, True, 1, True),
        (_F, True, 0, True),
        (_Q, True, 0, False),
    ],
    ids=["ticked-now", "started-then-unticked", "failed-then-unticked", "never-ticked"],
)
def test_was_ever_ticked(status: TrackStatus, excluded: bool, attempts: int, ticked: bool) -> None:
    assert was_ever_ticked(_track(status, excluded=excluded, attempts=attempts)) is ticked


@pytest.mark.parametrize(
    ("status", "excluded", "attempts", "holds"),
    [
        (_F, True, 1, True),
        (_F, False, 1, True),
        (_IP, True, 1, True),
        (_Q, False, 0, True),
        (_Q, True, 0, False),
        (_D, False, 1, False),
        (_D, True, 1, False),
        (_S, False, 1, False),
    ],
    ids=[
        "failed-unticked",
        "failed-ticked",
        "in-progress-unticked",
        "ticked-not-ripped",
        "never-ticked",
        "done",
        "done-unticked",
        "skipped-menu",
    ],
)
def test_backup_holders(status: TrackStatus, excluded: bool, attempts: int, holds: bool) -> None:
    track = _track(status, excluded=excluded, attempts=attempts)
    assert backup_holders([track]) == ([track] if holds else [])


async def test_a_backup_a_title_still_needs_stays(raw_root: Path, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level("INFO", logger="arm_backend.backup_hold")
    _backup(raw_root, complete=True)
    failed = _track(_F, excluded=True, attempts=1)

    await settle_backup(_job(JobStatus.RIPPED_PARTIAL), [failed, _title(2, excluded=True), _menu()])

    assert (raw_root / JOB_ID / ".backup").exists()
    assert "tracks [1] haven't ripped yet" in caplog.text


async def test_a_backup_no_title_needs_goes(raw_root: Path) -> None:
    _backup(raw_root, complete=True)

    await settle_backup(_job(JobStatus.RIPPED), [_title(1, status=_D), _title(2, excluded=True), _menu()])

    assert not (raw_root / JOB_ID / ".backup").exists()


async def test_a_backup_that_cant_be_deleted_is_logged(
    raw_root: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def boom(_job_id: str) -> bool:
        raise OSError("read-only")

    monkeypatch.setattr(hold_module, "delete_backup", boom)

    await settle_backup(_job(JobStatus.RIPPED), [_title(1, status=_D)])

    assert "could not delete the disc backup" in caplog.text


@pytest.mark.parametrize(
    ("parked", "unticked_failed", "status", "kept"),
    [(True, False, "ripped", False), (False, False, "ripped", False), (True, True, "ripped_partial", True)],
    ids=["parked", "not-parked", "unticked-title-failed"],
)
def test_rip_complete_settles_the_backup(
    raw_root: Path, monkeypatch: pytest.MonkeyPatch, parked: bool, unticked_failed: bool, status: str, kept: bool
) -> None:
    import arm_backend.routers.ripper as ripper_router

    _backup(raw_root, complete=True)
    other = _track(_F, excluded=True, attempts=1) if unticked_failed else _title(0, excluded=True)
    other.id, other.index = "trk_0", 0
    job = _job(JobStatus.REMUXING, metadata_json={"flags": {"parked": parked}})
    db = _db(job=job, tracks=[other, _title(1, status=_D)])

    async def no_after_rip(*_a: Any, **_kw: Any) -> None:
        return None

    monkeypatch.setattr(ripper_router, "after_rip", no_after_rip)
    r = _ripper(db, _Hub()).post(f"/api/ripper/jobs/{JOB_ID}/rip-complete", json={}, headers=_SERVICE_AUTH)

    assert r.status_code == 200, r.text
    assert r.json()["status"] == status
    assert (raw_root / JOB_ID / ".backup").exists() is kept
