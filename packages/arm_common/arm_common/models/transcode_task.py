from datetime import datetime

from sqlalchemy import Column, DateTime, Float, ForeignKey, Index, Integer, String, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field, SQLModel

from arm_common.models._columns import created_at_column, enum_column, updated_at_column
from arm_common.enums import TranscodeTaskKind, TranscodeTaskStatus
from arm_common.ulid import new_id


def _transcode_task_id() -> str:
    return new_id("txt")


class TranscodeTask(SQLModel, table=True):
    __tablename__ = "transcode_tasks"
    # Mirrors the migrations (0001_initial, 0050, 0055) so metadata-built schemas
    # (the e2e harness) carry the same indexes. The output_path index is the
    # race backstop for the collision check: only one live encode may own a
    # path. The menu_pack index allows one live pack build per menu track.
    __table_args__ = (
        Index("ix_transcode_tasks_status_heartbeat", "status", "claim_heartbeat_at"),
        Index(
            "uq_transcode_tasks_output_path_live",
            "output_path",
            unique=True,
            postgresql_where=text("status IN ('queued', 'in_progress', 'done') AND kind = 'encode'"),
            sqlite_where=text("status IN ('queued', 'in_progress', 'done') AND kind = 'encode'"),
        ),
        Index(
            "uq_transcode_tasks_live_menu_pack",
            "source_track_id",
            unique=True,
            postgresql_where=text("kind = 'menu_pack' AND status IN ('queued', 'in_progress')"),
            sqlite_where=text("kind = 'menu_pack' AND status IN ('queued', 'in_progress')"),
        ),
    )

    id: str = Field(default_factory=_transcode_task_id, primary_key=True)
    # Every kind but `menu_preview` has one (migration 0057, fork only): a
    # preview reads the disc menu before any session is chosen, and its job
    # is its source track's (`arm_backend.task_owner`).
    session_application_id: str | None = Field(
        default=None,
        sa_column=Column(
            String,
            ForeignKey("session_applications.id", ondelete="CASCADE"),
            nullable=True,
            index=True,
        ),
    )
    source_track_id: str = Field(sa_column=Column(String, ForeignKey("tracks.id", ondelete="CASCADE"), nullable=False))
    status: TranscodeTaskStatus = Field(
        sa_column=enum_column(
            TranscodeTaskStatus,
            "transcode_task_status",
            server_default=TranscodeTaskStatus.QUEUED.value,
        )
    )
    # `encode` (the default) or `subtitle_ocr`; see `TranscodeTaskKind`.
    kind: TranscodeTaskKind = Field(
        default=TranscodeTaskKind.ENCODE,
        sa_column=enum_column(
            TranscodeTaskKind,
            "transcode_task_kind",
            server_default=TranscodeTaskKind.ENCODE.value,
        ),
    )
    # A `subtitle_ocr` task's encode task: the one whose image subtitle
    # sidecars it reads. It shares that task's session application, source
    # track and `output_path` (the video), and is created only once that task
    # is done. SET NULL so a deleted encode row leaves the subtitle task, and
    # the `.srt` files it recorded, in place.
    parent_task_id: str | None = Field(
        default=None,
        sa_column=Column(
            String,
            ForeignKey("transcode_tasks.id", ondelete="SET NULL"),
            nullable=True,
            index=True,
        ),
    )
    claimed_by: str | None = Field(default=None)
    claim_heartbeat_at: datetime | None = Field(sa_column=Column(DateTime(timezone=True), nullable=True))
    # When the current attempt was claimed; unlike claim_heartbeat_at it is not
    # touched by heartbeats, so the UI measures encode time from it.
    started_at: datetime | None = Field(sa_column=Column(DateTime(timezone=True), nullable=True))
    attempts: int = Field(sa_column=Column(Integer, nullable=False, server_default="0"))
    output_path: str | None = Field(default=None)
    # Subtitle files written next to `output_path` (same media-root-relative
    # form), reported by the transcoder at /complete (a `subtitle_ocr` task:
    # the `.srt` files it wrote, also at /fail for those it finished). Job delete removes them
    # with the video; an overwrite re-apply hands them to the replacing task
    # (`replaced_sidecar_paths`).
    sidecar_paths: list[str] | None = Field(default=None, sa_column=Column(JSONB, nullable=True))
    # The sidecars of the task an overwrite re-apply replaced at this
    # `output_path`. They stay next to the old video until this task
    # completes (its video then replaces the old one), and are removed then
    # unless this task wrote the same file again.
    replaced_sidecar_paths: list[str] | None = Field(default=None, sa_column=Column(JSONB, nullable=True))
    progress_pct: int = Field(sa_column=Column(Integer, nullable=False, server_default="0"))
    # The latest heartbeat's encoder telemetry, so a client that polls (or a
    # card that mounts mid-encode) sees the same ETA and frame rate the live
    # transcode.progress.{task_id} event carries. Reset at claim; null until
    # the first heartbeat and for engines that do not report a value.
    current_pass: str | None = Field(default=None)
    eta_seconds: int | None = Field(default=None)
    fps: float | None = Field(sa_column=Column(Float, nullable=True))
    avg_fps: float | None = Field(sa_column=Column(Float, nullable=True))
    last_error: str | None = Field(default=None)
    created_at: datetime | None = Field(sa_column=created_at_column())
    updated_at: datetime | None = Field(sa_column=updated_at_column())
