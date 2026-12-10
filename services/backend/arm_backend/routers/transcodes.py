"""Transcode-task list + delete.

`DELETE /api/transcodes/{id}` is a true delete: the row vanishes from
the DB whatever its prior state. For `IN_PROGRESS` we first kick off
`cancel_running` (WS cancel + grace + docker-stop fallback) so the
spawned container actually dies; the dispatcher's tail then deletes
the row instead of marking it FAILED. For other states the delete is
synchronous. In every case we emit `task.deleted` over WS so the UI
removes the row immediately.
"""

import asyncio
import io
import zipfile
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, select

from arm_backend.auth import require_jwt, require_writer
from arm_backend.gpu_claim import release_gpu_for_task
from arm_backend.transcode_queue import count_queued_encode_tasks, max_parallel_transcodes
from arm_backend.db import get_session
from arm_backend.log_reader import LOG_DIR, effective_cap, file_log_lines, file_log_slice
from arm_backend.task_kinds import rules_for
from arm_backend.task_owner import task_job_id
from arm_common import Gpu, GpuStatus, SessionApplication, TranscodeTaskStatus, User
from arm_common.encoders import gpu_is_usable
from arm_common.models import Track, TranscodeTask
from arm_common.schemas import TranscodeStatsView, TranscodeTaskView, TranscodeWorkerView

router = APIRouter(prefix="/api/transcodes", tags=["transcodes"])


def _transcode_log_path(task_id: str) -> Path:
    # The dispatcher names each task's container log by the last 12 chars of the
    # task id (ARM_SERVICE_NAME = arm-transcode-<id[-12:]>; see
    # transcode_dispatcher._spawn_container). LOG_DIR is read at call time so
    # tests can monkeypatch it.
    return LOG_DIR / f"arm-transcode-{task_id[-12:]}.log"


async def _require_task(db: AsyncSession, task_id: str) -> TranscodeTask:
    row = (await db.execute(select(TranscodeTask).where(col(TranscodeTask.id) == task_id))).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"unknown transcode_task_id: {task_id}")
    return row


@router.get("", response_model=list[TranscodeTaskView])
async def list_transcodes(
    status_filter: TranscodeTaskStatus | None = Query(default=None, alias="status"),
    session_application_id: str | None = Query(default=None),
    _: User = Depends(require_jwt),
    db: AsyncSession = Depends(get_session),
) -> list[TranscodeTaskView]:
    stmt = select(TranscodeTask).order_by(col(TranscodeTask.created_at).desc())
    if status_filter is not None:
        stmt = stmt.where(col(TranscodeTask.status) == status_filter)
    if session_application_id is not None:
        stmt = stmt.where(col(TranscodeTask.session_application_id) == session_application_id)
    tasks = list((await db.execute(stmt)).scalars().all())
    job_by_task = await _job_ids_by_task(db, tasks)

    def _view(t: TranscodeTask) -> TranscodeTaskView:
        tv = TranscodeTaskView.model_validate(t)
        tv.job_id = job_by_task.get(t.id)
        return tv

    return [_view(t) for t in tasks]


async def _job_ids_by_task(db: AsyncSession, tasks: list[TranscodeTask]) -> dict[str, str]:
    """Each task's job: its application's, else its source track's (a menu preview has no application). One
    single-table select per table (FakeSession-safe, no JOIN): the Transcoder page polls this."""
    app_ids = {t.session_application_id for t in tasks if t.session_application_id is not None}
    track_ids = {t.source_track_id for t in tasks if t.session_application_id is None}
    job_by_app = await _job_by_application(db, app_ids)
    job_by_track = await _job_by_track(db, track_ids)
    found = {
        t.id: job_by_app.get(t.session_application_id)
        if t.session_application_id is not None
        else job_by_track.get(t.source_track_id)
        for t in tasks
    }
    return {task_id: job_id for task_id, job_id in found.items() if job_id is not None}


async def _job_by_application(db: AsyncSession, ids: set[str]) -> dict[str, str]:
    if not ids:
        return {}
    rows = (await db.execute(select(SessionApplication).where(col(SessionApplication.id).in_(tuple(ids))))).scalars()
    return {row.id: row.job_id for row in rows.all()}


async def _job_by_track(db: AsyncSession, ids: set[str]) -> dict[str, str]:
    if not ids:
        return {}
    rows = (await db.execute(select(Track).where(col(Track.id).in_(tuple(ids))))).scalars()
    return {row.id: row.job_id for row in rows.all()}


@router.get("/stats", response_model=TranscodeStatsView)
async def transcode_stats(
    _: User = Depends(require_jwt),
    db: AsyncSession = Depends(get_session),
) -> TranscodeStatsView:
    tasks = list((await db.execute(select(TranscodeTask))).scalars().all())
    # Encodes and subtitle OCR tasks are counted apart: the Transcoder page's
    # totals and worker slots are about encodes.
    by_status: dict[str, int] = {}
    ocr_by_status: dict[str, int] = {}
    encodes = 0
    for t in tasks:
        key = t.status.value if hasattr(t.status, "value") else str(t.status)
        encode = rules_for(t.kind).encodes
        counts = by_status if encode else ocr_by_status
        counts[key] = counts.get(key, 0) + 1
        encodes += encode
    gpus = list((await db.execute(select(Gpu))).scalars().all())
    # Idle and usable by the dispatcher (enabled, probed, an encoder verified).
    gpus_available = len([g for g in gpus if g.status == GpuStatus.AVAILABLE and gpu_is_usable(g)])
    return TranscodeStatsView(
        tasks_by_status=by_status,
        total_tasks=encodes,
        subtitle_ocr_tasks_by_status=ocr_by_status,
        gpus_total=len(gpus),
        gpus_available=gpus_available,
        max_parallel=await max_parallel_transcodes(db),
        queued_encode_tasks=await count_queued_encode_tasks(db) if by_status.get("queued") else 0,
    )


@router.get("/workers", response_model=list[TranscodeWorkerView])
async def transcode_workers(
    _: User = Depends(require_jwt),
    db: AsyncSession = Depends(get_session),
) -> list[TranscodeWorkerView]:
    in_progress = list(
        (await db.execute(select(TranscodeTask).where(col(TranscodeTask.status) == TranscodeTaskStatus.IN_PROGRESS)))
        .scalars()
        .all()
    )
    gpus = list((await db.execute(select(Gpu))).scalars().all())
    gpu_by_task = {g.claimed_by_task_id: g.id for g in gpus if g.claimed_by_task_id is not None}
    return [
        TranscodeWorkerView(
            task_id=t.id,
            kind=t.kind,
            claimed_by=t.claimed_by,
            progress_pct=t.progress_pct,
            claim_heartbeat_at=t.claim_heartbeat_at,
            gpu_id=gpu_by_task.get(t.id),
            source_track_id=t.source_track_id,
            output_path=t.output_path,
        )
        for t in in_progress
    ]


@router.post("/{task_id}/retry", response_model=TranscodeTaskView)
async def retry_transcode(
    task_id: str,
    _: User = Depends(require_writer),
    db: AsyncSession = Depends(get_session),
) -> TranscodeTask:
    row = await _require_task(db, task_id)
    if row.status != TranscodeTaskStatus.FAILED:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"only FAILED tasks can be retried; task is {row.status.value}",
        )
    row.status = TranscodeTaskStatus.QUEUED
    row.progress_pct = 0
    row.last_error = None
    row.claimed_by = None
    row.claim_heartbeat_at = None
    row.started_at = None  # set again at the next claim; the UI's "Took" reads it
    # attempts intentionally preserved (audit trail); the dispatcher's QUEUED
    # spawn loop picks the task up on its next tick — no dispatcher change here.
    await db.commit()
    await db.refresh(row)
    return row


@router.get("/{task_id}/log.zip")
async def download_transcode_log_zip(
    task_id: str,
    _: User = Depends(require_jwt),
    db: AsyncSession = Depends(get_session),
) -> Response:
    await _require_task(db, task_id)
    path = _transcode_log_path(task_id)
    if not path.is_file():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"no transcoder log for task {task_id}")
    lines = file_log_slice(path)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(path.name, "".join(lines))
    body = buf.getvalue()
    return Response(
        content=body,
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="arm-transcode-{task_id[-12:]}.zip"',
            "Content-Length": str(len(body)),
        },
    )


@router.get("/{task_id}/log")
async def stream_transcode_log(
    task_id: str,
    limit: int | None = Query(default=None, ge=0),
    _: User = Depends(require_jwt),
    db: AsyncSession = Depends(get_session),
) -> StreamingResponse:
    await _require_task(db, task_id)
    path = _transcode_log_path(task_id)
    if not path.is_file():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"no transcoder log for task {task_id}")
    return StreamingResponse(file_log_lines(path, effective_cap(limit)), media_type="application/x-ndjson")


@router.delete("/{task_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_transcode(
    task_id: str,
    request: Request,
    _: User = Depends(require_writer),
    db: AsyncSession = Depends(get_session),
) -> None:
    row = (await db.execute(select(TranscodeTask).where(col(TranscodeTask.id) == task_id))).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"unknown transcode_task_id: {task_id}")

    if row.status == TranscodeTaskStatus.IN_PROGRESS:
        dispatcher = getattr(request.app.state, "transcode_dispatcher", None)
        if dispatcher is None:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="transcode dispatcher unavailable; cannot stop a running task",
            )
        # Non-blocking. cancel_running's tail deletes the row + emits
        # task.deleted; we return 204 right away so the UI updates fast.
        asyncio.create_task(dispatcher.cancel_running(task_id))
        return

    # QUEUED or terminal (DONE/FAILED): delete synchronously and emit.
    job_id = await task_job_id(db, row)
    track_id = row.source_track_id
    application_id = row.session_application_id

    # A QUEUED task may already hold a GPU (claimed at spawn, before the
    # transcoder's /claim); the FK only nulls the claim, so release it.
    await release_gpu_for_task(db, task_id)
    await db.delete(row)

    hub = getattr(request.app.state, "ws_hub", None)
    if hub is not None:
        await hub.emit(
            topic="transcode.events",
            event_type="task.deleted",
            payload={"task_id": task_id, "session_application_id": application_id},
            job_id=job_id,
            track_id=track_id,
            session=db,
        )
    await db.commit()
