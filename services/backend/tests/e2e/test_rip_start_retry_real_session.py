"""Real-session (aiosqlite) test for rip-start of a retry served from the kept disc backup.

retry-failed arms the job (`retry_armed`) and sets it `remuxing`; the ripper's rip-start swaps the arm for
`retrying`, which rip-complete reads to give the retried titles encodes. The job is already `remuxing`, so the
status doesn't change, and the swap was never committed: `tests._fakes.FakeSession` hands back the same live
objects whether or not anything commits, so only a real session shows the flags a later request reads.
"""

from __future__ import annotations

import secrets
from collections.abc import AsyncIterator
from pathlib import Path

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlmodel import SQLModel, col, select

import arm_common.models  # noqa: F401  (populate SQLModel.metadata)
from arm_backend.db import get_session
from arm_backend.routers import ripper as ripper_router
from arm_common import (
    DiscType,
    Drive,
    DriveStatus,
    IdentificationMode,
    Job,
    JobStatus,
    MediaType,
    OutputMode,
    RipPreset,
    Track,
    TrackKind,
    TrackSelection,
    TrackStatus,
)
from arm_common.schemas.job_metadata import flag_is_set
from tests.e2e.test_dispatcher_real_session import (
    _restore_column_types,
    _retype_pg_columns_to_json,
)

_JOB = "job_01JZXR7K3M5Q8N4VWA00000003"
_SCAN = {"disc_type": "bluray", "titles": [{"index": i, "duration_seconds": 1447} for i in range(2)]}


class _Hub:
    async def emit(self, *_a: object, **_kw: object) -> None:
        return None


def _rows() -> list[object]:
    return [
        Drive(id="drv_x", hostname="host", device_path="/dev/sr0", status=DriveStatus.ONLINE),
        RipPreset(
            id="rpr_builtin_movie_archive",
            name="Movie archive",
            media_type=MediaType.MOVIE,
            is_builtin=True,
            track_selection=TrackSelection.ALL_TRACKS,
            identification_mode=IdentificationMode.SKIP,
            output_mode=OutputMode.TRACKS,
        ),
        Job(
            id=_JOB,
            drive_id="drv_x",
            disc_type=DiscType.BLURAY,
            title="Steins;Gate",
            year=2013,
            status=JobStatus.REMUXING,
            metadata_json={"scan_result": _SCAN, "flags": {"retry_armed": True}},
        ),
        Track(
            id="trk_0",
            job_id=_JOB,
            kind=TrackKind.VIDEO_TITLE,
            index=0,
            source_ref="0",
            status=TrackStatus.QUEUED,
        ),
        Track(
            id="trk_1",
            job_id=_JOB,
            kind=TrackKind.VIDEO_TITLE,
            index=1,
            source_ref="1",
            status=TrackStatus.DONE,
            output_path=f"/raw/{_JOB}/t01.mkv",
        ),
    ]


def _app(factory: async_sessionmaker[AsyncSession]) -> FastAPI:
    app = FastAPI()
    app.state.signing_key = secrets.token_bytes(32)
    app.state.ws_hub = _Hub()
    app.include_router(ripper_router.router)

    async def _session() -> AsyncIterator[AsyncSession]:
        async with factory() as s:
            yield s

    app.dependency_overrides[get_session] = _session
    return app


async def test_a_backup_retry_rip_start_saves_its_retry_flags(tmp_path: Path) -> None:
    saved_types = _retype_pg_columns_to_json()
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/x.db")
    try:
        async with engine.begin() as conn:
            await conn.run_sync(SQLModel.metadata.create_all)
        factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
        async with factory() as db:
            db.add_all(_rows())
            await db.commit()

        headers = {"Authorization": "Bearer tok-service", "X-ARM-Hostname": "host"}
        async with AsyncClient(transport=ASGITransport(app=_app(factory)), base_url="http://t") as client:
            r = await client.post(f"/api/ripper/jobs/{_JOB}/rip-start", headers=headers)
        assert r.status_code == 200, r.text
        assert r.json()["retry"] is True

        async with factory() as db:
            job = (await db.execute(select(Job).where(col(Job.id) == _JOB))).scalar_one()
    finally:
        await engine.dispose()
        _restore_column_types(saved_types)

    assert job.status == JobStatus.REMUXING
    assert not flag_is_set(job.metadata_json, "retry_armed")
    assert flag_is_set(job.metadata_json, "retrying")
