"""Phase 6 wire schemas: session/preset CRUD + apply + collision detection.

Read views (`SessionView`, `RipPresetView`, `TranscodePresetView`) project the
SQLModel rows for the UI; create/update requests are deliberately split so
server-managed fields (`is_builtin`, `created_by_user_id`, timestamps) can't
be smuggled in.
"""

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from arm_common.enums import (
    AudioFormat,
    AudioSelection,
    ContainerFormat,
    IdentificationMode,
    MediaType,
    OutputMode,
    SessionApplicationStatus,
    SubtitleOutput,
    SubtitleSelection,
    TrackSelection,
    TranscodeTaskKind,
    TranscodeTaskStatus,
    TranscodeTool,
)
from arm_common.languages import normalize_language_list


class TrackFilters(BaseModel):
    """Declarative custom-track-selection rules persisted as `rip_presets.track_filters_json`.

    All conditions ANDed. `title_indices` (when set) restricts the candidate
    pool first; duration filters and `title_indices_exclude` apply after.
    """

    min_duration_seconds: int | None = Field(default=None, ge=0)
    max_duration_seconds: int | None = Field(default=None, ge=0)
    title_indices: list[int] | None = None
    title_indices_exclude: list[int] | None = None


# --- RipPreset ---------------------------------------------------------------


class RipPresetView(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    media_type: MediaType
    is_builtin: bool
    track_selection: TrackSelection
    identification_mode: IdentificationMode
    output_mode: OutputMode
    track_filters_json: dict[str, Any] | None
    created_by_user_id: str | None
    created_at: datetime | None
    updated_at: datetime | None


class RipPresetCreateRequest(BaseModel):
    name: str = Field(min_length=1)
    media_type: MediaType
    track_selection: TrackSelection
    identification_mode: IdentificationMode
    output_mode: OutputMode
    track_filters_json: dict[str, Any] | None = None


class RipPresetUpdateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1)
    track_selection: TrackSelection | None = None
    identification_mode: IdentificationMode | None = None
    output_mode: OutputMode | None = None
    track_filters_json: dict[str, Any] | None = None


# --- TranscodePreset ---------------------------------------------------------


class TranscodePresetView(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    media_type: MediaType
    is_builtin: bool
    tool: TranscodeTool
    preset_ref: str | None
    preset_json: dict[str, Any] | None
    container: ContainerFormat
    encoder: str
    extra_args: str | None
    # Defaults match the DB server defaults, so a transcoder reading a
    # register payload from an older Backend keeps the engine's own choice.
    audio_selection: AudioSelection = AudioSelection.PRESET
    audio_languages: list[str] = Field(default_factory=list)
    subtitle_selection: SubtitleSelection = SubtitleSelection.PRESET
    subtitle_languages: list[str] = Field(default_factory=list)
    subtitle_output: SubtitleOutput = SubtitleOutput.EMBEDDED
    audio_format: AudioFormat = AudioFormat.PRESET
    created_by_user_id: str | None
    created_at: datetime | None
    updated_at: datetime | None


def check_track_selection(
    audio_selection: AudioSelection,
    audio_languages: list[str],
    subtitle_selection: SubtitleSelection,
    subtitle_languages: list[str],
) -> None:
    """Raise ValueError when a `languages` selection has an empty list.

    Shared by the create request and the PATCH handler, which checks the row
    as it will be after the patch."""
    if audio_selection == AudioSelection.LANGUAGES and not audio_languages:
        raise ValueError("audio_selection 'languages' needs at least one audio language")
    if subtitle_selection == SubtitleSelection.LANGUAGES and not subtitle_languages:
        raise ValueError("subtitle_selection 'languages' needs at least one subtitle language")


class TrackSelectionSettings(BaseModel):
    """Which audio and subtitle tracks a transcode keeps and where the
    subtitles go: the track fields of a transcode preset, and the shape of a
    job's own override (`jobs.track_selection`), which wins over the preset.

    The defaults keep every audio language (one track each: its best track
    as AAC with up to 5.1 channels) and write every subtitle as a separate file. `audio_format`
    applies only when `audio_selection` is not `preset`."""

    audio_selection: AudioSelection = AudioSelection.ALL
    audio_languages: list[str] = Field(default_factory=list)
    subtitle_selection: SubtitleSelection = SubtitleSelection.ALL
    subtitle_languages: list[str] = Field(default_factory=list)
    subtitle_output: SubtitleOutput = SubtitleOutput.SEPARATE
    audio_format: AudioFormat = AudioFormat.AAC_BEST

    @field_validator("audio_languages", "subtitle_languages")
    @classmethod
    def _languages(cls, value: list[str]) -> list[str]:
        return normalize_language_list(value)

    @model_validator(mode="after")
    def _selection(self) -> "TrackSelectionSettings":
        check_track_selection(
            self.audio_selection, self.audio_languages, self.subtitle_selection, self.subtitle_languages
        )
        return self


TRACK_SELECTION_FIELDS: tuple[str, ...] = tuple(TrackSelectionSettings.model_fields)


class TranscodePresetCreateRequest(TrackSelectionSettings):
    name: str = Field(min_length=1)
    media_type: MediaType
    tool: TranscodeTool
    preset_ref: str | None = None
    preset_json: dict[str, Any] | None = None
    container: ContainerFormat
    encoder: str = Field(default="preset", min_length=1)
    extra_args: str | None = None


class TranscodePresetUpdateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1)
    tool: TranscodeTool | None = None
    preset_ref: str | None = None
    preset_json: dict[str, Any] | None = None
    container: ContainerFormat | None = None
    encoder: str | None = Field(default=None, min_length=1)
    extra_args: str | None = None
    audio_selection: AudioSelection | None = None
    audio_languages: list[str] | None = None
    subtitle_selection: SubtitleSelection | None = None
    subtitle_languages: list[str] | None = None
    subtitle_output: SubtitleOutput | None = None
    audio_format: AudioFormat | None = None

    @field_validator("audio_languages", "subtitle_languages")
    @classmethod
    def _languages(cls, value: list[str] | None) -> list[str] | None:
        return None if value is None else normalize_language_list(value)


# --- Session -----------------------------------------------------------------


class SessionView(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    media_type: MediaType
    is_builtin: bool
    rip_preset_id: str
    transcode_preset_id: str | None
    output_path_template: str
    overrides_json: dict[str, Any] | None
    created_by_user_id: str | None
    created_at: datetime | None
    updated_at: datetime | None


class SessionCreateRequest(BaseModel):
    name: str = Field(min_length=1)
    media_type: MediaType
    rip_preset_id: str
    transcode_preset_id: str | None = None
    output_path_template: str = Field(min_length=1)
    overrides_json: dict[str, Any] | None = None


class SessionUpdateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=1)
    rip_preset_id: str | None = None
    transcode_preset_id: str | None = None
    output_path_template: str | None = Field(default=None, min_length=1)
    overrides_json: dict[str, Any] | None = None


class SessionCloneRequest(BaseModel):
    name: str = Field(min_length=1)


# --- SessionApplication / TranscodeTask --------------------------------------


class SessionApplicationView(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    session_id: str
    job_id: str
    status: SessionApplicationStatus
    overrides_json: dict[str, Any] | None
    overwrite: bool
    created_by_user_id: str | None
    created_at: datetime | None
    completed_at: datetime | None


class TranscodeTaskView(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    # None for a `menu_preview` task (fork only): it runs before any session is chosen.
    session_application_id: str | None = None
    # The task's job (its application's, else its source track's); populated by
    # GET /api/transcodes so the transcode card can link to the job detail.
    # None at other build sites (the card list is the only consumer).
    job_id: str | None = None
    source_track_id: str
    status: TranscodeTaskStatus
    # `encode`, or `subtitle_ocr` (text subtitles read from the image
    # subtitles its parent encode task wrote; `output_path` is that video).
    kind: TranscodeTaskKind = TranscodeTaskKind.ENCODE
    parent_task_id: str | None = None
    output_path: str | None
    # Subtitle files written next to the video (media-root-relative).
    sidecar_paths: list[str] | None = None
    progress_pct: int
    attempts: int
    claimed_by: str | None
    claim_heartbeat_at: datetime | None
    # When the current attempt was claimed (null while queued, and on rows
    # claimed before it existed). Encode time runs from here, not created_at.
    started_at: datetime | None = None
    # Encoder telemetry from the latest heartbeat (null before the first one,
    # and for engines that do not report the value).
    current_pass: str | None = None
    eta_seconds: int | None = None
    fps: float | None = None
    avg_fps: float | None = None
    last_error: str | None
    created_at: datetime | None
    updated_at: datetime | None


# --- Apply -------------------------------------------------------------------


class ApplySessionRequest(BaseModel):
    session_id: str
    overwrite: bool = False
    # The job's own track selection (jobs.track_selection), saved before the
    # fan-out. Sent: set it (null clears it, so the preset decides). Left out:
    # the job keeps what it has.
    track_selection: TrackSelectionSettings | None = None
    # The job's text subtitles choice (jobs.subtitle_ocr), saved the same
    # way: sent sets it (null takes the Settings default), left out keeps it.
    subtitle_ocr: bool | None = None


class CollisionInfo(BaseModel):
    output_path: str
    existing_task_id: str | None
    on_filesystem: bool
    # Why the path was flagged: an existing live task in the DB, an existing
    # file on disk under MEDIA_ROOT, or two tracks in the same apply request
    # resolving to the same path (template missing `{track}` for a multi-track rip).
    reason: Literal["existing_task", "on_disk", "duplicate_in_request"]
    # The job that owns the colliding task (via task -> session_application ->
    # job_id), populated only for reason="existing_task". Lets the UI say
    # "this path is claimed by job <X>" instead of a bare path string.
    existing_job_id: str | None = None


class ApplySessionResponse(BaseModel):
    session_application: SessionApplicationView
    tasks: list[TranscodeTaskView]
    collisions: list[CollisionInfo]
    idempotent: bool


# --- Template preview --------------------------------------------------------


class TemplatePreviewRequest(BaseModel):
    template: str = Field(min_length=1)
    media_type: MediaType
    has_transcode_preset: bool = True


class TemplatePreviewResponse(BaseModel):
    expansion: str
    # The same synthetic expansion with every optional ({token?}) token empty;
    # None when the template has no optional tokens.
    expansion_without_optional: str | None = None
