"""Which session application and job a transcode task belongs to (`arm_backend.task_owner`)."""

from __future__ import annotations

import os

os.environ.setdefault("DATABASE_URL", "postgresql://x:x@localhost/x")
os.environ.setdefault("ARM_SERVICE_TOKEN", "tok-service")

from arm_backend.task_owner import job_id_of, task_application, task_job_id  # noqa: E402
from arm_common import (  # noqa: E402
    SessionApplication,
    SessionApplicationStatus,
    Track,
    TrackKind,
    TrackStatus,
    TranscodeTask,
    TranscodeTaskKind,
)
from tests._fakes import FakeSession  # noqa: E402

APP_JOB = "job_01JZXR7K3M5Q8N4VWA00000001"
TRACK_JOB = "job_01JZXR7K3M5Q8N4VWA00000002"


def _db() -> FakeSession:
    db = FakeSession()
    db.rows["session_applications"] = [
        SessionApplication(
            id="sap_x", session_id="ses_x", job_id=APP_JOB, status=SessionApplicationStatus.QUEUED, overwrite=False
        )
    ]
    db.rows["tracks"] = [
        Track(id="trk_menu", job_id=TRACK_JOB, kind=TrackKind.DISC_MENU, index=-1, source_ref="menu",
              status=TrackStatus.DONE, attempts=0)
    ]  # fmt: skip
    return db


def _task(application: str | None, track: str = "trk_menu") -> TranscodeTask:
    return TranscodeTask(
        id="txt_1", session_application_id=application, source_track_id=track, kind=TranscodeTaskKind.MENU_PREVIEW
    )


async def test_an_encode_belongs_to_its_application_and_its_job() -> None:
    db = _db()
    task = _task("sap_x")
    application = await task_application(db, task)  # type: ignore[arg-type]
    assert application is not None and application.id == "sap_x"
    assert await task_job_id(db, task) == APP_JOB  # type: ignore[arg-type]


async def test_a_preview_has_no_application_and_its_tracks_job() -> None:
    db = _db()
    task = _task(None)
    assert await task_application(db, task) is None  # type: ignore[arg-type]
    assert await task_job_id(db, task) == TRACK_JOB  # type: ignore[arg-type]


async def test_a_gone_application_falls_back_to_the_track() -> None:
    db = _db()
    task = _task("sap_gone")
    assert await task_application(db, task) is None  # type: ignore[arg-type]
    assert await task_job_id(db, task) == TRACK_JOB  # type: ignore[arg-type]


async def test_no_application_and_no_track_has_no_job() -> None:
    assert await job_id_of(_db(), _task(None, track="trk_gone"), None) is None  # type: ignore[arg-type]
