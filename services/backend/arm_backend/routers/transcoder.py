"""Transcoder ↔ Backend REST endpoints (Phase 7).

Five endpoints per `03-protocol.md § Transcode container ↔ Backend`:
- `POST /register` — bootstrap; transcoder receives the task, session, preset,
  source track, and the `raw_input_path` it should read from.
- `POST /tasks/{task_id}/claim` — atomic CAS to `in_progress`. First claim
  on a session_application also flips the application to RUNNING and emits
  `session.started`.
- `PATCH /tasks/{task_id}/heartbeat` — `claim_heartbeat_at` + `progress_pct`,
  plus the encoder telemetry (`current_pass`, `eta_seconds`, `fps`,
  `avg_fps`) so polling clients see the same numbers as the live event.
  The transcoder also publishes `transcode.progress.{task_id}` over WS at
  ~1 Hz; the REST heartbeat is the durable surface the stale-claim sweep
  reads.
- `PATCH /tasks/{task_id}/complete` — `done`. Aggregator runs.
- `PATCH /tasks/{task_id}/fail` — `failed` + `last_error`. Aggregator runs.

A `subtitle_ocr` task (`arm_backend.subtitle_ocr_tasks`) uses the same five
endpoints. Its register returns the image subtitle sidecars to read instead
of a raw input and a preset; its /complete and /fail record the `.srt` files
it wrote; and the aggregator ignores it, so it never changes the session
application's status. An encode's /complete queues its OCR task when the
job's text subtitles choice is on (`subtitle_ocr_tasks.queue_after_encode`).
"""

import logging
from pathlib import Path
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, select

from arm_backend.auth import require_service_token
from arm_backend.db import get_session
from arm_backend.job_track_selection import effective_preset_view
from arm_backend.log_context import job_log_context
from arm_backend.sidecars import accepted_sidecars, drop_replaced_sidecars
from arm_backend.disc_menus.hooks import after_task_complete
from arm_backend.disc_menus.packs import menu_pack_inputs
from arm_backend.disc_menus.preview_tasks import menu_preview_inputs
from arm_backend.subtitle_ocr_tasks import queue_after_encode, subtitle_ocr_inputs
from arm_backend.task_kinds import rules_for
from arm_backend.task_owner import job_id_of, task_application, task_job_id


from arm_backend.gpu_claim import release_gpu_for_task
from arm_backend.routers._deps import get_hub
from arm_backend.transcode_apply import settle_session_application
from arm_backend.ws import WSHub
from arm_common import (
    Job,
    Session,
    SessionApplication,
    SessionApplicationStatus,
    TranscodePreset,
    TranscodeTask,
    TranscodeTaskKind,
    TranscodeTaskStatus,
    bind_log_context,
)
from arm_common.models import Track
from arm_common.schemas import (
    ClaimTaskResponse,
    CompleteTaskRequest,
    FailTaskRequest,
    HeartbeatRequest,
    RegisterTranscoderRequest,
    RegisterTranscoderResponse,
    SessionView,
    TrackView,
    TranscodePresetView,
    TranscodeTaskView,
)

logger = logging.getLogger("arm_backend.routers.transcoder")

router = APIRouter(
    prefix="/api/transcoder",
    tags=["transcoder"],
    dependencies=[Depends(require_service_token), Depends(job_log_context)],
)


async def _load_task(db: AsyncSession, task_id: str) -> TranscodeTask:
    row = (await db.execute(select(TranscodeTask).where(col(TranscodeTask.id) == task_id))).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"unknown transcode_task_id: {task_id}")
    return row


async def _bind_task_job(db: AsyncSession, task: TranscodeTask) -> None:
    """Tag the rest of the request's log lines with the task's job."""
    bind_log_context(job_id=await task_job_id(db, task))


def _accepted_sidecars(task: TranscodeTask, output_path: str, reported: list[str]) -> list[str] | None:
    """The reported sidecars to record: next to the video, and for a
    subtitle OCR task only the `.srt` files (never the `.sup` it read, which
    is its encode task's)."""
    kept = accepted_sidecars(output_path, reported)
    suffix = rules_for(task.kind).sidecar_suffix
    if suffix is not None:
        kept = [p for p in kept if p.lower().endswith(suffix)]
    return kept or None


def _require_owner(task: TranscodeTask, hostname: str | None) -> None:
    if not hostname:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="missing X-ARM-Hostname header")
    if task.claimed_by != hostname:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"task is not claimed by {hostname} (claimed_by={task.claimed_by})",
        )


@router.post("/register", response_model=RegisterTranscoderResponse)
async def register(
    req: RegisterTranscoderRequest,
    db: AsyncSession = Depends(get_session),
) -> RegisterTranscoderResponse:
    task = await _load_task(db, req.task_id)
    if task.status not in (TranscodeTaskStatus.QUEUED, TranscodeTaskStatus.IN_PROGRESS):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"task is in terminal status={task.status.value}",
        )
    if (
        task.claimed_by is not None
        and task.claimed_by != req.hostname
        and task.status == TranscodeTaskStatus.IN_PROGRESS
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"task is claimed by a different host: {task.claimed_by}",
        )

    application = await task_application(db, task)
    sess = await _session_of(db, application)
    track = (await db.execute(select(Track).where(col(Track.id) == task.source_track_id))).scalar_one()
    if not rules_for(task.kind).encodes:
        return await _side_task_registration(db, task, sess, track)
    if application is None or sess is None:
        # Only a menu preview is written without one (migration 0057).
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail=f"{task.kind.value} task has no session application"
        )
    return await _encode_registration(db, task, application, sess, track)


async def _side_task_registration(
    db: AsyncSession, task: TranscodeTask, sess: Session | None, track: Track
) -> RegisterTranscoderResponse:
    """The bootstrap bundle of a task that doesn't encode: subtitle OCR, a menu preview or a menu pack."""
    session_view = SessionView.model_validate(sess) if sess is not None else None
    if task.kind == TranscodeTaskKind.SUBTITLE_OCR:
        # Reads its encode's subtitle sidecars under the media root; the raw
        # rip and the preset don't matter to it.
        inputs, reason = await subtitle_ocr_inputs(db, task)
        if reason is not None:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=f"subtitle OCR task cannot run: {reason}")
        return RegisterTranscoderResponse(
            task=TranscodeTaskView.model_validate(task),
            session=session_view,
            transcode_preset=None,
            source_track=TrackView.model_validate(track),
            raw_input_path=None,
            media_root=request_media_root(),
            input_sidecar_paths=inputs,
        )

    if task.kind == TranscodeTaskKind.MENU_PREVIEW:
        # Reads the job's copied disc menu and writes its preview beside it.
        menu_dir, reason = await menu_preview_inputs(db, task)
        if reason is not None:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=f"menu preview cannot run: {reason}")
        return RegisterTranscoderResponse(
            task=TranscodeTaskView.model_validate(task),
            session=session_view,
            transcode_preset=None,
            source_track=TrackView.model_validate(track),
            raw_input_path=str(menu_dir),
            media_root=request_media_root(),
        )

    if task.kind == TranscodeTaskKind.MENU_PACK:
        # Reads the job's copied disc menu and its encodes, and writes the pack into the show folder.
        pack_menu, plan, reason = await menu_pack_inputs(db, task)
        if reason is not None:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=f"menu pack cannot be built: {reason}")
        return RegisterTranscoderResponse(
            task=TranscodeTaskView.model_validate(task),
            session=session_view,
            transcode_preset=None,
            source_track=TrackView.model_validate(track),
            raw_input_path=str(pack_menu),
            media_root=request_media_root(),
            menu_pack=plan,
        )

    # Every kind that doesn't encode is handled above; a new one must never be handed an encode's inputs.
    raise HTTPException(  # pragma: no cover
        status_code=status.HTTP_409_CONFLICT, detail=f"no transcoder inputs for task kind {task.kind.value}"
    )


async def _session_of(db: AsyncSession, application: SessionApplication | None) -> Session | None:
    """The session the task's application applies, or None for a task with no application."""
    if application is None:
        return None
    return (await db.execute(select(Session).where(col(Session.id) == application.session_id))).scalar_one()


async def _encode_registration(
    db: AsyncSession, task: TranscodeTask, application: SessionApplication, sess: Session, track: Track
) -> RegisterTranscoderResponse:
    """An encode's bootstrap bundle: its ripped file, the session's preset and the job's track selection."""
    if not track.output_path:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"source track {track.id} has no output_path on disk; rip not yet complete",
        )
    transcode_preset: TranscodePreset | None = None
    if sess.transcode_preset_id is not None:
        transcode_preset = (
            await db.execute(select(TranscodePreset).where(col(TranscodePreset.id) == sess.transcode_preset_id))
        ).scalar_one_or_none()
    media_root = request_media_root()
    preset_view = TranscodePresetView.model_validate(transcode_preset) if transcode_preset is not None else None
    # The job's own track selection, when set, wins over the preset's.
    job = (await db.execute(select(Job).where(col(Job.id) == application.job_id))).scalar_one_or_none()
    if job is not None:
        preset_view = effective_preset_view(preset_view, job)
    return RegisterTranscoderResponse(
        task=TranscodeTaskView.model_validate(task),
        session=SessionView.model_validate(sess),
        transcode_preset=preset_view,
        source_track=TrackView.model_validate(track),
        raw_input_path=track.output_path,
        media_root=media_root,
    )


def request_media_root() -> str:
    # Imported lazily so test settings don't have to be hot-loaded just to import the router.
    from arm_backend.config import settings

    return settings.MEDIA_ROOT


async def _start_application(db: AsyncSession, hub: WSHub, application: SessionApplication | None) -> None:
    """A task's first claim starts its queued application (`session.started`). A task with none starts nothing."""
    if application is None or application.status != SessionApplicationStatus.QUEUED:
        return
    application.status = SessionApplicationStatus.RUNNING
    await db.flush()
    await hub.emit(
        topic="transcode.events",
        event_type="session.started",
        payload={
            "session_application_id": application.id,
            "session_id": application.session_id,
            "job_id": application.job_id,
        },
        job_id=application.job_id,
        session=db,
    )


@router.post("/tasks/{task_id}/claim", response_model=ClaimTaskResponse)
async def claim(
    task_id: str,
    request: Request,
    db: AsyncSession = Depends(get_session),
    x_arm_hostname: str | None = Header(default=None),
    hub: WSHub = Depends(get_hub),
) -> ClaimTaskResponse:
    if not x_arm_hostname:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="missing X-ARM-Hostname header")

    task = await _load_task(db, task_id)
    await _bind_task_job(db, task)
    if task.status == TranscodeTaskStatus.IN_PROGRESS and task.claimed_by == x_arm_hostname:
        # Idempotent re-claim by the same host — return the row unchanged.
        return ClaimTaskResponse(task=TranscodeTaskView.model_validate(task))
    if task.status != TranscodeTaskStatus.QUEUED:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"task is in status={task.status.value}, not queued",
        )

    # The dispatcher's `FOR UPDATE SKIP LOCKED` spawn loop guarantees one
    # container per row, so the race window here is small. The natural-key
    # idempotency check above (same hostname + IN_PROGRESS) absorbs the
    # case where the transcoder restarts and re-claims its own task.
    now = datetime.now(UTC)
    task.status = TranscodeTaskStatus.IN_PROGRESS
    task.claimed_by = x_arm_hostname
    task.claim_heartbeat_at = now
    task.started_at = now
    task.attempts = (task.attempts or 0) + 1
    task.progress_pct = 0
    task.current_pass = None
    task.eta_seconds = None
    task.fps = None
    task.avg_fps = None
    await db.flush()

    application = await task_application(db, task)
    await _start_application(db, hub, application)

    await hub.emit(
        topic="transcode.events",
        event_type="task.started",
        payload={
            "task_id": task.id,
            "session_application_id": task.session_application_id,
            "claimed_by": task.claimed_by,
            "attempts": task.attempts,
        },
        job_id=await job_id_of(db, task, application),
        track_id=task.source_track_id,
        session=db,
    )
    await db.commit()
    await db.refresh(task)
    logger.info("transcode claim task_id=%s host=%s attempts=%d", task.id, task.claimed_by, task.attempts)
    return ClaimTaskResponse(task=TranscodeTaskView.model_validate(task))


@router.patch("/tasks/{task_id}/heartbeat", response_model=TranscodeTaskView)
async def heartbeat(
    task_id: str,
    req: HeartbeatRequest,
    db: AsyncSession = Depends(get_session),
    x_arm_hostname: str | None = Header(default=None),
) -> TranscodeTask:
    task = await _load_task(db, task_id)
    _require_owner(task, x_arm_hostname)
    if task.status != TranscodeTaskStatus.IN_PROGRESS:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"task is in status={task.status.value}, not in_progress",
        )
    task.claim_heartbeat_at = datetime.now(UTC)
    task.progress_pct = req.progress_pct
    task.current_pass = req.current_pass
    task.eta_seconds = req.eta_seconds
    task.fps = req.fps
    task.avg_fps = req.avg_fps
    await db.commit()
    await db.refresh(task)
    return task


@router.patch("/tasks/{task_id}/complete", response_model=TranscodeTaskView)
async def complete(
    task_id: str,
    req: CompleteTaskRequest,
    db: AsyncSession = Depends(get_session),
    x_arm_hostname: str | None = Header(default=None),
    hub: WSHub = Depends(get_hub),
) -> TranscodeTask:
    task = await _load_task(db, task_id)
    _require_owner(task, x_arm_hostname)
    await _bind_task_job(db, task)
    if task.status != TranscodeTaskStatus.IN_PROGRESS:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"task is in status={task.status.value}, not in_progress",
        )
    task.status = TranscodeTaskStatus.DONE
    task.progress_pct = 100
    task.output_path = req.output_path
    task.sidecar_paths = _accepted_sidecars(task, req.output_path, req.sidecar_paths)
    if task.replaced_sidecar_paths:
        # The new video has replaced the old one: its subtitle files go now.
        drop_replaced_sidecars(Path(request_media_root()), task.replaced_sidecar_paths, task.sidecar_paths)
        task.replaced_sidecar_paths = None
    task.last_error = None
    await release_gpu_for_task(db, task.id)
    await db.flush()

    application = await task_application(db, task)
    job_id = await job_id_of(db, task, application)
    # Its application or its source track: both are cascading FKs, so one is always there.
    assert job_id is not None

    await hub.emit(
        topic="transcode.events",
        event_type="task.completed",
        payload={
            "task_id": task.id,
            "kind": task.kind.value,
            "session_application_id": task.session_application_id,
            "output_path": task.output_path,
            "sidecar_paths": task.sidecar_paths or [],
            "size_bytes": req.size_bytes,
            "duration_seconds": req.duration_seconds,
            "sha256": req.sha256,
        },
        job_id=job_id,
        track_id=task.source_track_id,
        session=db,
    )

    # Text subtitles from the image subtitles it just wrote, when the job's
    # choice is on. Only now: the `.sup` files exist from this point.
    await queue_after_encode(db, task, job_id, hub)
    # A menu preview's names for the job's titles; an encode may apply a
    # name accepted while it ran.
    await after_task_complete(db, task, job_id, hub)

    await settle_session_application(db, hub, application)
    await db.commit()
    await db.refresh(task)
    logger.info("transcode complete task_id=%s output=%s", task.id, task.output_path)
    return task


@router.patch("/tasks/{task_id}/fail", response_model=TranscodeTaskView)
async def fail(
    task_id: str,
    req: FailTaskRequest,
    db: AsyncSession = Depends(get_session),
    x_arm_hostname: str | None = Header(default=None),
    hub: WSHub = Depends(get_hub),
) -> TranscodeTask:
    task = await _load_task(db, task_id)
    _require_owner(task, x_arm_hostname)
    await _bind_task_job(db, task)
    if task.status != TranscodeTaskStatus.IN_PROGRESS:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"task is in status={task.status.value}, not in_progress",
        )
    task.status = TranscodeTaskStatus.FAILED
    task.last_error = req.last_error
    if req.sidecar_paths and task.output_path:
        # Files it finished and left in place (a subtitle OCR task's `.srt`).
        task.sidecar_paths = _accepted_sidecars(task, task.output_path, req.sidecar_paths)
    await release_gpu_for_task(db, task.id)
    await db.flush()

    application = await task_application(db, task)
    job_id = await job_id_of(db, task, application)

    await hub.emit(
        topic="transcode.events",
        event_type="task.failed",
        payload={
            "task_id": task.id,
            "kind": task.kind.value,
            "session_application_id": task.session_application_id,
            "last_error": task.last_error,
        },
        job_id=job_id,
        track_id=task.source_track_id,
        session=db,
    )

    await settle_session_application(db, hub, application)
    await db.commit()
    await db.refresh(task)
    logger.warning("transcode fail task_id=%s last_error=%s", task.id, task.last_error)
    return task
