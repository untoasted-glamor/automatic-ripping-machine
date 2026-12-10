"""Which session application and which job a transcode task belongs to.

Every task kind but `menu_preview` has a session application, and its job is
the application's. A menu preview (fork only, migration 0057) is written
without one, so a disc's menu is read before any session is chosen; its job
is its source track's (the job's `disc_menu` track).
"""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, select

from arm_common import SessionApplication, Track, TranscodeTask


async def task_application(db: AsyncSession, task: TranscodeTask) -> SessionApplication | None:
    """The task's session application, or None (a menu preview, or a row since deleted)."""
    if task.session_application_id is None:
        return None
    return (
        await db.execute(select(SessionApplication).where(col(SessionApplication.id) == task.session_application_id))
    ).scalar_one_or_none()


async def job_id_of(db: AsyncSession, task: TranscodeTask, application: SessionApplication | None) -> str | None:
    """The task's job: `application`'s (the task's own, already loaded), else its source track's."""
    if application is not None:
        return application.job_id
    track = (await db.execute(select(Track).where(col(Track.id) == task.source_track_id))).scalar_one_or_none()
    return track.job_id if track is not None else None


async def task_job_id(db: AsyncSession, task: TranscodeTask) -> str | None:
    """The task's job, for a log line or an event."""
    return await job_id_of(db, task, await task_application(db, task))
