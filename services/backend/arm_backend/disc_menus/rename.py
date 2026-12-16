"""Applying a name from the disc menu: the bonus layout by role, and renaming a finished encode (design v5, M4).

**Layout.** Jellyfin files a show's bonuses by folder: specials in `Season 00/` matched by `S00Enn`, the rest in
the show's extras folders by type, matched by file name. A movie's extras folders work the same way, beside the
movie's file; a movie has no specials. So a TV title with a bonus role and a name goes to

- `special`: `<show folder>/Season 00/<Show> - S00Enn - <name>.<ext>` (needs its season 0 number);
- `trailer`: `<show folder>/trailers/<name>.<ext>`;
- `other` (the creditless OP and ED): `<show folder>/other/<name>.<ext>`;
- `extra`: `<show folder>/extras/<name>.<ext>`,

and a movie title with a bonus role other than `special` to the same folders under the movie folder (plan
2026-12-10 C6), where the show (or movie) folder is the encode's folder, or its parent when that is a season folder (`Season NN`,
`Specials`) or a bonus folder (renaming again). `compute_outputs` uses the same layout (`bonus_output_path`) for a track that already has a bonus
role and a name, so a re-apply writes where a rename put the file.

**Rename.** Accepting a proposal moves the track's newest finished encode and every file that records it: its
sidecars (`.sup`, `.mks`, `.srt`) and the rows that name them (the encode's `output_path`, `sidecar_paths` and
`replaced_sidecar_paths`; each `subtitle_ocr` task of it). Files move first; a failed move puts the moved ones
back, and the rows change only once every file has moved. An encode still queued or running leaves the proposal
`accepted`, and its /complete applies it. The track takes the role and the name either way. A title renamed after
the accept (the title table, the Identity panel) keeps its new name: /complete brings the proposal up to the track
first (`follow_track`), and drops it when the title is no longer a named bonus.
"""

from __future__ import annotations

import logging
import os
import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, select

from arm_backend.disc_menus.proposals import main_feature
from arm_backend.path_sanitize import sanitize_path_component
from arm_common import (
    Job,
    MediaType,
    MenuProposal,
    MenuProposalStatus,
    Track,
    TrackRole,
    TranscodeTask,
    TranscodeTaskKind,
    TranscodeTaskStatus,
)

logger = logging.getLogger("arm_backend.disc_menus.rename")

BONUS_FOLDERS: dict[TrackRole, str] = {
    TrackRole.TRAILER: "trailers",
    TrackRole.OTHER: "other",
    TrackRole.EXTRA: "extras",
}
BONUS_ROLES = frozenset({TrackRole.SPECIAL, *BONUS_FOLDERS})
# A folder one level under the show: a season, or a bonus folder a rename made.
_SHOW_SUBFOLDER = re.compile(r"(?:Season \d+|Specials|trailers|other|extras)", re.I)
_LIVE = (TranscodeTaskStatus.QUEUED, TranscodeTaskStatus.IN_PROGRESS)


class RenameRefused(Exception):
    pass


def show_folder(output_path: str) -> PurePosixPath:
    folder = PurePosixPath(output_path).parent
    return folder.parent if _SHOW_SUBFOLDER.fullmatch(folder.name) else folder


def bonus_path(output_path: str, role: TrackRole, name: str, show: str, episode_number: int | None) -> str | None:
    """Where a bonus title's file goes, from where fan-out put it; None when the role has no bonus layout or a
    special has no season 0 number."""
    stem = sanitize_path_component(name)
    if role not in BONUS_ROLES or not stem:
        return None
    ext = PurePosixPath(output_path).suffix
    base = show_folder(output_path)
    if role == TrackRole.SPECIAL:
        if episode_number is None:
            return None
        show_part = sanitize_path_component(show)
        file = (
            f"{show_part} - S00E{episode_number:02d} - {stem}{ext}"
            if show_part
            else f"S00E{episode_number:02d} - {stem}{ext}"
        )
        return str(base / "Season 00" / file)
    return str(base / BONUS_FOLDERS[role] / f"{stem}{ext}")


def layout_roles(job: Job) -> frozenset[TrackRole]:
    """The bonus roles a job's titles are laid out by: every one on a TV job, the extras folders' on a movie job,
    none on any other."""
    if job.media_type == MediaType.TV:
        return BONUS_ROLES
    if job.media_type == MediaType.MOVIE:
        return frozenset(BONUS_FOLDERS)
    return frozenset()


def bonus_output_path(job: Job, track: Track, output_path: str) -> str:
    """`compute_outputs`' hook: a title that has a bonus role its job lays out (`layout_roles`) and a name goes in
    the bonus layout."""
    if track.role not in layout_roles(job) or not track.custom_filename:
        return output_path
    return (
        bonus_path(output_path, track.role, track.custom_filename, job.title or "", track.episode_number) or output_path
    )


def _moved(path: str, old_video: str, new_video: str) -> str:
    """A sidecar's new path: the same suffix after the video's stem, next to the new video."""
    old, new = PurePosixPath(old_video), PurePosixPath(new_video)
    name = PurePosixPath(path).name
    tail = name[len(old.stem) :] if name.startswith(old.stem + ".") else name
    return str(new.parent / f"{new.stem}{tail}")


@dataclass
class _Plan:
    encode: TranscodeTask
    ocr: list[TranscodeTask]
    new_video: str
    moves: list[tuple[Path, Path]]


async def _encodes(db: AsyncSession, track_id: str) -> list[TranscodeTask]:
    rows = (
        (
            await db.execute(
                select(TranscodeTask)
                .where(col(TranscodeTask.source_track_id) == track_id)
                .where(col(TranscodeTask.kind) == TranscodeTaskKind.ENCODE)
            )
        )
        .scalars()
        .all()
    )
    return sorted(rows, key=lambda t: t.id)


async def _plan(db: AsyncSession, media_root: Path, encode: TranscodeTask, new_video: str) -> _Plan:
    assert encode.output_path is not None
    old_video = encode.output_path
    ocr = (
        (
            await db.execute(
                select(TranscodeTask)
                .where(col(TranscodeTask.parent_task_id) == encode.id)
                .where(col(TranscodeTask.kind) == TranscodeTaskKind.SUBTITLE_OCR)
            )
        )
        .scalars()
        .all()
    )
    rel = [old_video, *(encode.sidecar_paths or []), *(p for t in ocr for p in (t.sidecar_paths or []))]
    moves: list[tuple[Path, Path]] = []
    for path in dict.fromkeys(rel):
        src = media_root / path
        dst = media_root / (new_video if path == old_video else _moved(path, old_video, new_video))
        if not src.exists():
            if path == old_video:
                raise RenameRefused(f"the encode isn't at {old_video} (moved out of ARM's media folder?)")
            continue
        if dst.exists():
            raise RenameRefused(f"{dst.relative_to(media_root)} already exists")
        moves.append((src, dst))
    return _Plan(encode, list(ocr), new_video, moves)


def _move_all(moves: list[tuple[Path, Path]]) -> None:
    done: list[tuple[Path, Path]] = []
    try:
        for src, dst in moves:
            dst.parent.mkdir(parents=True, exist_ok=True)
            os.rename(src, dst)
            done.append((src, dst))
    except OSError as e:
        for src, dst in reversed(done):
            try:
                os.rename(dst, src)
            except OSError:  # pragma: no cover - logged; the rows still name the old files
                logger.exception("could not move %s back to %s", dst, src)
        raise RenameRefused(f"could not move {src.name}: {e}") from None


def _prune(folder: Path, media_root: Path) -> None:
    while folder != media_root and media_root in folder.parents:
        try:
            folder.rmdir()
        except OSError:
            return
        folder = folder.parent


def name_track(track: Track, proposal: MenuProposal) -> None:
    """Give the track the proposal's role and name (and a special its season 0 number)."""
    track.role = proposal.role
    track.custom_filename = proposal.name
    if proposal.role == TrackRole.SPECIAL:
        track.season = 0
        track.episode_number = proposal.episode_number
        track.episode_number_end = None
    provenance = dict(track.identity_provenance or {})
    provenance["role"] = "disc_menu"
    track.identity_provenance = provenance


def bonus_name(proposal: MenuProposal) -> tuple[TrackRole, str]:
    """The bonus role and name a proposal gives its track. RenameRefused when it names no track as a bonus: no track,
    no bonus role or no name, or a special without its season 0 number."""
    if proposal.track_id is None:
        raise RenameRefused("the job has no track for this title")
    if proposal.role is None or proposal.role not in BONUS_ROLES or not proposal.name:
        raise RenameRefused("only a bonus title with a name can be renamed")
    if proposal.role == TrackRole.SPECIAL and proposal.episode_number is None:
        raise RenameRefused("a special needs its season 0 number (TMDB's)")
    return proposal.role, proposal.name


def check_fits_job(job: Job, tracks: Sequence[Track], track: Track, role: TrackRole) -> None:
    """Raise RenameRefused when a movie has no place for the title as this bonus: a movie has no specials, and its
    main feature (`main_feature`) is the movie, never a bonus."""
    if job.media_type != MediaType.MOVIE:
        return
    if role == TrackRole.SPECIAL:
        raise RenameRefused("a movie has no specials (Season 00): make it an extra")
    if main_feature(job, tracks) == track.id:
        raise RenameRefused("this title is the movie itself (its main feature), not a bonus")


def _record_moves(plan: _Plan, old_video: str) -> None:
    """Point the encode's rows and its OCR tasks' at the files `plan` moved."""
    encode, new_video = plan.encode, plan.new_video
    encode.output_path = new_video
    if encode.sidecar_paths:
        encode.sidecar_paths = [_moved(p, old_video, new_video) for p in encode.sidecar_paths]
    if encode.replaced_sidecar_paths:
        encode.replaced_sidecar_paths = [_moved(p, old_video, new_video) for p in encode.replaced_sidecar_paths]
    for task in plan.ocr:
        task.output_path = new_video
        if task.sidecar_paths:
            task.sidecar_paths = [_moved(p, old_video, new_video) for p in task.sidecar_paths]


async def _rename_encode(db: AsyncSession, media_root: Path, encode: TranscodeTask, new_video: str) -> None:
    """Move a finished encode and its sidecars to `new_video`, then its rows. Every check and every file move comes
    before any row changes: a refusal leaves the rows as they were."""
    assert encode.output_path is not None
    old_video = encode.output_path
    plan = await _plan(db, media_root, encode, new_video)
    _move_all(plan.moves)
    _record_moves(plan, old_video)
    _prune((media_root / old_video).parent, media_root)
    logger.info("renamed encode task_id=%s %s -> %s (%d files)", encode.id, old_video, new_video, len(plan.moves))


async def apply_proposal(db: AsyncSession, proposal: MenuProposal, media_root: Path) -> MenuProposal:
    """Give the track the proposal's role and name and rename its finished encode (or leave the rename for the
    encode's /complete). Flushes; the caller commits. Raises RenameRefused with the reason."""
    role, name = bonus_name(proposal)
    track = (await db.execute(select(Track).where(col(Track.id) == proposal.track_id))).scalar_one()
    job = (await db.execute(select(Job).where(col(Job.id) == track.job_id))).scalar_one()
    tracks = (await db.execute(select(Track).where(col(Track.job_id) == job.id))).scalars().all()
    check_fits_job(job, tracks, track, role)
    encodes = await _encodes(db, track.id)
    done = [t for t in encodes if t.status == TranscodeTaskStatus.DONE and t.output_path]
    if not encodes or any(t.status in _LIVE for t in encodes):
        # Not encoded yet (or a re-encode is running or queued): the track takes the name now, so fan-out lays the
        # encode out under it, and the rename, if one is still needed, waits for the encode's /complete.
        name_track(track, proposal)
        proposal.status, proposal.last_error = MenuProposalStatus.ACCEPTED, None
        await db.flush()
        return proposal
    if not done:
        raise RenameRefused("the title has no finished encode to rename")
    encode = done[-1]
    assert encode.output_path is not None
    new_video = bonus_path(encode.output_path, role, name, job.title or "", proposal.episode_number)
    assert new_video is not None
    if new_video != encode.output_path:
        await _rename_encode(db, media_root, encode, new_video)
    name_track(track, proposal)
    proposal.status, proposal.last_error = MenuProposalStatus.APPLIED, None
    proposal.applied_path = new_video
    await db.flush()
    return proposal


def renamed_since(track: Track, proposal: MenuProposal) -> bool:
    """True when the track's role, name or (a special's) season 0 number no longer match its accepted proposal.
    Accepting names the track (`name_track`), so a difference means the owner changed the title after accepting."""
    if track.role != proposal.role or track.custom_filename != proposal.name:
        return True
    return track.role == TrackRole.SPECIAL and track.episode_number != proposal.episode_number


def follow_track(track: Track, proposal: MenuProposal) -> bool:
    """Bring an accepted proposal up to the track's current name, so the owner's later rename wins over the older
    accept. False when the track is no longer a named bonus (a main feature, an episode, no type): the menu's name
    no longer applies, so the proposal is rejected and there is nothing to apply."""
    if not renamed_since(track, proposal):
        return True
    if track.role not in BONUS_ROLES or not track.custom_filename:
        proposal.status, proposal.last_error = MenuProposalStatus.REJECTED, None
        logger.info("pending rename dropped proposal_id=%s: the title is no longer a named bonus", proposal.id)
        return False
    proposal.role, proposal.name = track.role, track.custom_filename
    proposal.episode_number = track.episode_number if track.role == TrackRole.SPECIAL else None
    logger.info("pending rename proposal_id=%s takes the title's later name %r", proposal.id, proposal.name)
    return True


async def apply_pending(db: AsyncSession, encode: TranscodeTask, media_root: Path) -> int:
    """At an encode's /complete: apply the names accepted while it ran, each brought up to the track's current name
    first (`follow_track`). A refusal is kept on the proposal."""
    rows = (
        (
            await db.execute(
                select(MenuProposal)
                .where(col(MenuProposal.track_id) == encode.source_track_id)
                .where(col(MenuProposal.status) == MenuProposalStatus.ACCEPTED)
            )
        )
        .scalars()
        .all()
    )
    if not rows:
        return 0
    track = (await db.execute(select(Track).where(col(Track.id) == encode.source_track_id))).scalar_one()
    applied = 0
    for proposal in rows:
        if not follow_track(track, proposal):
            continue
        try:
            await apply_proposal(db, proposal, media_root)
            applied += proposal.status == MenuProposalStatus.APPLIED
        except RenameRefused as e:
            proposal.last_error = str(e)
            logger.warning("pending rename refused proposal_id=%s: %s", proposal.id, e)
    await db.flush()
    return applied
