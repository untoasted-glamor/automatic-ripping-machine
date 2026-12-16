"""Names for a job's titles, read from its disc menu (design v5, "Naming the titles automatically from the menu").

A finished `menu_preview` task leaves `preview.json` (`arm_transcode.menus.preview`): every page the walk reached,
each button's label as read, and what it plays. `make_proposals` turns each labelled button that plays a title
into a `menu_proposals` row:

1. **Which track.** A Blu-ray playlist matches the scan title whose segment map (`TINFO 26`, the clip list) is the
   playlist's clip list, the one MakeMKV named after it first. A button that starts a playlist of several clips
   anywhere but a "Play All" (an episode button playing the play-all from its mark) matches the title of the one
   clip it starts in (ledger T46). A playlist no title covers whole, that MakeMKV split into titles of consecutive
   clips ("00016.mpls", "00016.mpls(1)", ...), links to every part: a row each, the name numbered by part (plan
   2026-12-10 C4); a play that starts partway links to the part it starts in. A DVD title matches the scan title with that title number (`TINFO 24`). No title
   in the scan: "not ripped". A title the job has no track for (one under the rip's minimum length) gets one,
   left out and kept whatever its length (`any_length`), so it can be ticked in the job's title table.
2. **Role and name from the label.** "Play All" is a play-all. A title identity numbered as an episode is checked,
   never renamed: the label's number confirms it or the mismatch is noted. A movie job's main feature (the title
   marked main, else the longest) is never renamed either: its button confirms it, whatever the label reads. Otherwise keywords pick the role
   (trailer, promo, PV, CM, teaser: `trailer`; opening, ending, OP, ED, creditless, textless: `other`; special,
   OVA, OAD: `special`; preview: `extra`), then a label that names an episode is a `special` (B2a), and anything
   else is an `extra`. The cleaned label is the name.
3. **One row per title.** Several buttons (pages, languages) for one title keep the best-read label. On a Blu-ray, a
   page whose buttons start one title at two or more points is a scene selection: its buttons for that title are
   chapter buttons, which name the title only when no other button plays it, and then only as `info`. A button that
   plays the title through another playlist with fewer audio streams (a commentary) never names it: it gets its own
   `info` row (`audio_versions`).

Rows for bonus titles are `proposed`, left-out ones included; episodes, play-alls, chapters and titles the scan
doesn't have are `info`. Re-running a preview replaces the `proposed` and `info` rows and leaves the owner's
decisions (`accepted`, `applied`, `rejected`) and their tracks.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import col, select

from arm_backend.disc_menus.audio_versions import AudioOf, alternate_audio, audio_note, read_audio_of, source_name
from arm_backend.track_selection import video_track
from arm_common import (
    Job,
    MediaType,
    MenuProposal,
    MenuProposalStatus,
    Track,
    TrackKind,
    TrackRole,
    TranscodeTask,
)
from arm_common.schemas.ripper import ScanTitle

logger = logging.getLogger("arm_backend.disc_menus.proposals")

PREVIEW_FILE = "preview.json"
TICKS = 45000

PLAY_ALL = re.compile(r"\bplay\s*all\b", re.I)
_KEYWORDS: list[tuple[TrackRole, re.Pattern[str]]] = [
    (TrackRole.TRAILER, re.compile(r"\b(?:trailers?|teasers?|PVs?|CMs?|commercials?|promos?|promotional)\b", re.I)),
    (TrackRole.OTHER, re.compile(r"\b(?:opening|ending|OP|ED|creditless|non-?credit|textless)\b", re.I)),
    (TrackRole.SPECIAL, re.compile(r"\b(?:specials?|OVA|OAD)\b", re.I)),
    (TrackRole.EXTRA, re.compile(r"\bpreviews?\b", re.I)),
]
_EPISODE_WORD = re.compile(r"\bepisode\b|\bep\.?\s*\d", re.I)
# The number a label leads with: "Episode 3", "Spook 8: ...", "03 - ...".
_LEAD_NUMBER = re.compile(r"^\W*(?:[A-Za-z]+\.?\s*)?(\d{1,3})\b")
# Marks a reader may take for text around a label: bullets, boxes, dashes.
_EDGE_JUNK = re.compile(r"^[\W_]+|[\s\-‐-―■-◿_|]+$")


@dataclass(frozen=True)
class Button:
    page: str
    button: int
    label: str
    score: float
    outcome: dict[str, Any]


def clean_label(label: str) -> str:
    text = re.sub(r"\s+", " ", label).strip()
    return _EDGE_JUNK.sub("", text).strip()


def role_of(label: str) -> TrackRole:
    """The bonus role a label names (a label on a title that isn't an episode)."""
    if PLAY_ALL.search(label):
        return TrackRole.PLAY_ALL
    for role, rx in _KEYWORDS:
        if rx.search(label):
            return role
    if _EPISODE_WORD.search(label):
        return TrackRole.SPECIAL
    return TrackRole.EXTRA


def lead_number(label: str) -> int | None:
    m = _LEAD_NUMBER.search(label)
    return int(m.group(1)) if m else None


def _clips(value: object) -> list[int]:
    if isinstance(value, str):
        return [int(x) for x in re.findall(r"\d+", value)]
    return []


def title_clips(title: dict[str, Any]) -> list[int]:
    """The clips a scan title plays (its segment map)."""
    return _clips(title.get("segment_map"))


def scan_titles(job: Job) -> list[dict[str, Any]]:
    scan = (job.metadata_json or {}).get("scan_result") or {}
    titles = scan.get("titles") if isinstance(scan, dict) else None
    return [t for t in titles if isinstance(t, dict)] if isinstance(titles, list) else []


def playlist_clips(playlists: dict[str, Any], name: str | None) -> list[int]:
    """The clips a Blu-ray playlist plays, in order ([] when the preview doesn't list it)."""
    pl = playlists.get(name or "")
    return [int(it["clip"]) for it in (pl.get("items") or [])] if pl else []


def clip_title(titles: list[dict[str, Any]], clip: int) -> int | None:
    """The scan title of one clip on its own, or None."""
    single = [t for t in titles if _clips(t.get("segment_map")) == [clip]]
    return int(single[0]["index"]) if single else None


def whole_title(titles: list[dict[str, Any]], name: str | None, clips: list[int]) -> int | None:
    """The scan title MakeMKV made of a whole playlist (the one named after it first, since MakeMKV merges
    identical playlists into one title), or None."""
    whole = [t for t in titles if clips and _clips(t.get("segment_map")) == clips]
    whole.sort(key=lambda t: t.get("source_playlist") != f"{name}.mpls")
    return int(whole[0]["index"]) if whole else None


def _item_at(items: list[dict[str, Any]], start: int) -> int | None:
    """Which of a playlist's items a play starting `start` ticks in lands on (None: past its end)."""
    at = 0
    for i, it in enumerate(items):
        at += (int(it["out"]) - int(it["in"])) * int(it.get("repeat") or 1)
        if start < at:
            return i
    return None


def jumped_into(preview: dict[str, Any]) -> frozenset[str]:
    """The playlists some button starts partway through (past its first clip): a play-all whose parts the menu
    plays one by one, like a play-all of episodes with a button per episode."""
    playlists = preview.get("playlists") or {}
    out: set[str] = set()
    for page in preview.get("pages", []):
        for b in page.get("buttons", []):
            o = b.get("outcome") or {}
            pl = playlists.get(o.get("playlist") or "") if o.get("kind") == "plays" else None
            if pl and (_item_at(pl.get("items") or [], int(o.get("start") or 0)) or 0) > 0:
                out.add(str(o["playlist"]))
    return frozenset(out)


def match_bd(
    playlists: dict[str, Any],
    titles: list[dict[str, Any]],
    outcome: dict[str, Any],
    label: str,
    jumped: frozenset[str] = frozenset(),
) -> int | None:
    """The scan title index a Blu-ray button's play starts on, or None. A playlist of several clips is one title
    (the title MakeMKV made of it) unless the menu jumps into it partway (`jumped`): then each of its buttons plays the
    clip it starts on, as an episode button does in a play-all of episodes. A "Play All" button plays the whole."""
    name = outcome.get("playlist")
    pl = playlists.get(name or "")
    if not pl:
        return None
    items = pl.get("items") or []
    whole = whole_title(titles, name, playlist_clips(playlists, name))
    if len(items) > 1 and not PLAY_ALL.search(label) and (name in jumped or whole is None):
        i = _item_at(items, int(outcome.get("start") or 0))
        single = clip_title(titles, int(items[i]["clip"])) if i is not None else None
        if single is not None:
            return single
    return whole


_MADE_FROM = re.compile(r"^(\d{5})\.mpls(?:\(\d+\))?$", re.I)


def made_from(title: dict[str, Any]) -> str | None:
    """The playlist MakeMKV made a scan title of, whole or one part of it split ("00016" for "00016.mpls(1)"), or
    None for a title of a clip alone ("00036.m2ts")."""
    m = _MADE_FROM.match(str(title.get("source_playlist") or ""))
    return m.group(1) if m else None


def _next_part(titles: list[dict[str, Any]], rest: list[int]) -> tuple[int, int] | None:
    """The title whose clips start `rest` (the longest run), and how many clips it takes. None when no title does."""
    fits = [t for t in titles if title_clips(t) and rest[: len(title_clips(t))] == title_clips(t)]
    if not fits:
        return None
    best = max(fits, key=lambda t: len(title_clips(t)))
    return int(best["index"]), len(title_clips(best))


def _cover(titles: list[dict[str, Any]], clips: list[int]) -> list[tuple[int, int]]:
    """Titles whose runs of `clips` cover them in order, as (title index, first item). [] when they don't."""
    parts: list[tuple[int, int]] = []
    pos = 0
    while pos < len(clips):
        found = _next_part(titles, clips[pos:])
        if found is None:
            return []
        parts.append((found[0], pos))
        pos += found[1]
    return parts


def split_parts(titles: list[dict[str, Any]], name: str | None, clips: list[int]) -> list[tuple[int, int]]:
    """The titles MakeMKV split a playlist into, in order, as (title index, first item): the titles made from one
    playlist (`made_from`: this one first, else a twin MakeMKV named them after) that together cover its clips. [] when
    no playlist's titles do, or when one title is the whole playlist. Titles of a clip alone are never parts: a movie
    playlist that plays the movie, then the credits, is the movie's title, not parts of the clips' titles."""
    if whole_title(titles, name, clips) is not None:
        return []
    sources = sorted({s for t in titles if (s := made_from(t)) is not None}, key=lambda s: (s != name, s))
    for source in sources:
        parts = _cover([t for t in titles if made_from(t) == source], clips)
        if len(parts) > 1:
            return parts
    return []


def parts_played(playlists: dict[str, Any], titles: list[dict[str, Any]], outcome: dict[str, Any]) -> list[int]:
    """The parts of a split playlist a Blu-ray button plays: all of them from the start, else the part the play
    starts in. [] when the playlist isn't split (or the play starts past its end)."""
    name = outcome.get("playlist")
    parts = split_parts(titles, name, playlist_clips(playlists, name))
    if not parts:
        return []
    i = _item_at((playlists.get(name or "") or {}).get("items") or [], int(outcome.get("start") or 0))
    if i is None:
        return []
    if i == 0:
        return [index for index, _ in parts]
    return [next(index for index, first in reversed(parts) if first <= i)]


def match_dvd(titles: list[dict[str, Any]], outcome: dict[str, Any]) -> int | None:
    for t in titles:
        if t.get("original_title_id") is not None and int(t["original_title_id"]) == int(outcome.get("title") or 0):
            return int(t["index"])
    return None


def plays_text(outcome: dict[str, Any]) -> str:
    if outcome.get("kind") == "plays_title":
        return f"title {outcome.get('title')}, chapter {outcome.get('chapter')}"
    text = f"{outcome.get('playlist')}.mpls"
    secs = int((outcome.get("start") or 0) / TICKS)
    if secs:
        text += f" from {secs // 60}:{secs % 60:02d}"
    return text


def buttons_of(preview: dict[str, Any]) -> list[Button]:
    out: list[Button] = []
    for page in preview.get("pages", []):
        for b in page.get("buttons", []):
            label = clean_label(str(b.get("label") or ""))
            outcome = b.get("outcome") or {}
            if label and outcome.get("kind") in ("plays", "plays_title"):
                out.append(Button(str(page["id"]), int(b["id"]), label, float(b.get("score") or 0.0), outcome))
    return out


@dataclass(frozen=True)
class Resolved:
    """A button and the title it plays. `title_key` groups the buttons of one title (a track, a scan title with no
    track, or a play the scan has no title for); `key` keeps a "Play All" button, and one that plays the title with
    other audio (`audio`, the PIDs it plays), apart from its title's other buttons."""

    button: Button
    track: Track | None
    index: int | None
    title_key: str
    audio: tuple[int, ...] = ()
    part: tuple[int, int] | None = None  # (part, parts) of a split playlist the button plays all of

    @property
    def key(self) -> str:
        if self.audio:
            return f"audio:{self.title_key}:{self.button.outcome.get('playlist')}"
        return f"play_all:{self.title_key}" if PLAY_ALL.search(self.button.label) else self.title_key

    @property
    def names_title(self) -> bool:
        """Whether the row this button makes can name its title (a play-all or audio row never does)."""
        return not self.audio and not PLAY_ALL.search(self.button.label)

    @property
    def ref(self) -> tuple[str, int]:
        return self.button.page, self.button.button


def _title_key(b: Button, track: Track | None, index: int | None) -> str:
    if track is not None:
        return track.id
    if index is not None:
        return f"title:{index}"
    return f"plays:{plays_text(b.outcome)}"


def resolve(
    b: Button,
    scan: list[dict[str, Any]],
    playlists: dict[str, Any],
    jumped: frozenset[str],
    titles_by_ref: dict[str, Track],
) -> Resolved:
    """The title (and the job's track for it) a button plays."""
    if b.outcome.get("kind") == "plays_title":
        index = match_dvd(scan, b.outcome)
    else:
        index = match_bd(playlists, scan, b.outcome, b.label, jumped)
    track = titles_by_ref.get(str(index)) if index is not None else None
    return Resolved(b, track, index, _title_key(b, track, index))


def resolve_all(
    b: Button,
    scan: list[dict[str, Any]],
    playlists: dict[str, Any],
    jumped: frozenset[str],
    titles_by_ref: dict[str, Track],
) -> list[Resolved]:
    """What a button plays: one title, or each part of a playlist MakeMKV split (`parts_played`). The parts come
    before the title of the clip a play starts in, unless the menu jumps into the playlist (a play-all of episodes,
    `match_bd`) and that title exists."""
    one = resolve(b, scan, playlists, jumped, titles_by_ref)
    if b.outcome.get("kind") != "plays" or (one.index is not None and b.outcome.get("playlist") in jumped):
        return [one]
    parts = parts_played(playlists, scan, b.outcome)
    out: list[Resolved] = []
    for k, index in enumerate(parts, start=1):
        track = titles_by_ref.get(str(index))
        part = (k, len(parts)) if len(parts) > 1 else None
        out.append(Resolved(b, track, index, _title_key(b, track, index), part=part))
    return out or [one]


def playlist_names(resolved: list[Resolved], scan: list[dict[str, Any]]) -> set[str]:
    """The playlists whose audio decides an audio version: those Blu-ray buttons play and those titles came from."""
    played = {str(r.button.outcome.get("playlist")) for r in resolved if r.button.outcome.get("kind") == "plays"}
    return played | {name for name in map(source_name, scan) if name is not None}


def with_audio_versions(
    resolved: list[Resolved], scan: list[dict[str, Any]], playlists: dict[str, Any], audio_of: AudioOf
) -> list[Resolved]:
    """`resolved`, each button that plays its title with other audio marked with the PIDs it plays."""
    by_index = {t.get("index"): t for t in scan}
    out: list[Resolved] = []
    for r in resolved:
        title = by_index.get(r.index) if r.button.outcome.get("kind") == "plays" else None
        name = str(r.button.outcome.get("playlist"))
        pids = (
            alternate_audio(name, playlist_clips(playlists, name), title, title_clips(title), audio_of)
            if title
            else None
        )
        out.append(replace(r, audio=pids) if pids else r)
    return out


def scene_buttons(resolved: list[Resolved]) -> frozenset[tuple[str, int]]:
    """The Blu-ray chapter buttons, as (page, button): those of a page whose buttons start one title at two or more
    different points, as a scene selection's thumbnails do."""
    starts: dict[tuple[str, str], set[int]] = {}
    for r in resolved:
        if r.button.outcome.get("kind") == "plays":
            starts.setdefault((r.button.page, r.key), set()).add(int(r.button.outcome.get("start") or 0))
    return frozenset(r.ref for r in resolved if len(starts.get((r.button.page, r.key), set())) > 1)


def dvd_chapters(resolved: list[Resolved]) -> dict[str, set[int]]:
    """The chapters DVD buttons start each title at, on any page, by title key."""
    chapters: dict[str, set[int]] = {}
    for r in resolved:
        if r.button.outcome.get("kind") == "plays_title":
            chapters.setdefault(r.title_key, set()).add(int(r.button.outcome.get("chapter") or 0))
    return chapters


def best_buttons(resolved: list[Resolved], scenes: frozenset[tuple[str, int]]) -> dict[str, Resolved]:
    """The button that names each title: a button that isn't a scene selection's over one that is, then the
    best-read label (the first on a tie)."""
    best: dict[str, Resolved] = {}
    for r in resolved:
        prior = best.get(r.key)
        if prior is None or (r.ref not in scenes, r.button.score) > (prior.ref not in scenes, prior.button.score):
            best[r.key] = r
    return best


def _not_ripped(job: Job, index: int | None) -> str:
    """Why the job has no track for a title a button plays."""
    if index is None:
        return "not ripped (the disc scan has no title for it)"
    scan = (job.metadata_json or {}).get("scan_result") or {}
    floor = scan.get("min_length_seconds") if isinstance(scan, dict) else None
    title = next((t for t in scan_titles(job) if t.get("index") == index), {})
    duration = title.get("duration_seconds")
    if isinstance(floor, int) and isinstance(duration, int) and duration < floor:
        return f"not ripped: {duration} s, under the rip's {floor} s minimum"
    return "not ripped"


def _info_row(job: Job, task: TranscodeTask | None, b: Button, track: Track | None, index: int | None) -> MenuProposal:
    """An `info` row for a button, with no role or name yet."""
    return MenuProposal(
        job_id=job.id,
        track_id=track.id if track is not None else None,
        scan_title=index,
        task_id=task.id if task is not None else None,
        page=b.page,
        button=b.button,
        label=b.label,
        score=b.score,
        plays=plays_text(b.outcome),
        status=MenuProposalStatus.INFO,
    )


def _audio_row(job: Job, task: TranscodeTask | None, r: Resolved) -> MenuProposal:
    """The `info` row of a button that plays its title with other audio."""
    row = _info_row(job, task, r.button, r.track, r.index)
    row.note = audio_note(r.index, r.audio)
    return row


def episode_note(label: str, have: int | None) -> str:
    """What an episode button's label says about the episode number the identity gave its title."""
    n = lead_number(label)
    if n is None or have is None:
        return "an episode button"
    if n == have:
        return f"confirms episode {have}"
    return f"identity has episode {have}, the menu says {n}"


def main_feature(job: Job, tracks: Sequence[Track]) -> str | None:
    """A movie job's main feature, the title no menu button renames: the title the identity marked main, else the
    longest title (a play-all aside). None for any other job."""
    if job.media_type != MediaType.MOVIE:
        return None
    videos = [t for t in tracks if t.kind == TrackKind.VIDEO_TITLE and t.role != TrackRole.PLAY_ALL]
    marked = [t for t in videos if t.role == TrackRole.MAIN]
    if marked:
        return marked[0].id
    timed = [t for t in videos if t.expected_duration_seconds]
    return max(timed, key=lambda t: t.expected_duration_seconds or 0).id if timed else None


def bonus_role(job: Job, label: str) -> TrackRole:
    """The role a bonus button's label names, for its job: a movie has no specials, so one is an extra there."""
    role = role_of(label)
    return TrackRole.EXTRA if role == TrackRole.SPECIAL and job.media_type == MediaType.MOVIE else role


def _proposal(
    job: Job,
    task: TranscodeTask | None,
    b: Button,
    track: Track | None,
    index: int | None,
    chapter_of: bool,
    main: bool = False,
) -> MenuProposal:
    """The row of a title's naming button. `main`: the title is the movie job's main feature."""
    row = _info_row(job, task, b, track, index)
    if PLAY_ALL.search(b.label):
        row.role, row.note = TrackRole.PLAY_ALL, "plays the episodes back to back"
        return row
    if track is not None and track.role == TrackRole.EPISODE:
        row.role, row.note = TrackRole.EPISODE, episode_note(b.label, track.episode_number)
        return row
    if main:
        row.role, row.note = TrackRole.MAIN, "confirms the main feature"
        return row
    row.role, row.name = bonus_role(job, b.label), b.label
    if track is None:
        row.note = _not_ripped(job, index)
    elif chapter_of:
        row.note = "a chapter of this title"
    else:
        row.status = MenuProposalStatus.PROPOSED
        if track.excluded:
            row.note = "left out of the rip"
    return row


def _menu_title_track(job: Job, index: int) -> Track:
    """A left-out track for a title a button plays that the job has none for, kept whatever its length when ticked.
    `index` is a scan title's (match_bd and match_dvd return no other)."""
    title = next(t for t in scan_titles(job) if t.get("index") == index)
    duration, size = title.get("duration_seconds"), title.get("size_bytes")
    track = video_track(
        job.id,
        ScanTitle(
            index=index,
            duration_seconds=duration if isinstance(duration, int) else None,
            size_bytes=size if isinstance(size, int) else None,
        ),
    )
    track.excluded = True
    track.any_length = True
    return track


def _menu_copy(task: TranscodeTask | None) -> Path | None:
    """The menu copy a preview task read: its output folder's parent (`<job raw>/menu/preview/`)."""
    return Path(task.output_path).parent if task is not None and task.output_path else None


def _with_part(row: MenuProposal, part: tuple[int, int] | None) -> MenuProposal:
    """A row for one part of a split playlist: the part's number on its name, and which part it plays."""
    if part is not None:
        row.plays = f"{row.plays}, part {part[0]} of {part[1]}"
        row.name = f"{row.name} {part[0]}" if row.name else row.name
    return row


async def _row(
    db: AsyncSession, job: Job, task: TranscodeTask | None, r: Resolved, chapter_of: bool, main_id: str | None
) -> MenuProposal:
    """The row a title's naming button makes. A title the job has no track for gets one, unless the button only
    plays a chapter of it, or doesn't name it. `main_id`: the movie job's main feature (`main_feature`)."""
    if r.audio:
        return _audio_row(job, task, r)
    track = r.track
    if track is None and r.index is not None and not chapter_of and r.names_title:
        track = _menu_title_track(job, r.index)
        db.add(track)
        await db.flush()
    main = track is not None and track.id == main_id
    return _with_part(_proposal(job, task, r.button, track, r.index, chapter_of, main), r.part)


async def make_proposals(
    db: AsyncSession, job: Job, preview: dict[str, Any], task: TranscodeTask | None = None
) -> list[MenuProposal]:
    """Replace the job's undecided proposals with those `preview` gives. Flushes; the caller commits."""
    tracks = (await db.execute(select(Track).where(col(Track.job_id) == job.id))).scalars().all()
    titles_by_ref = {t.source_ref: t for t in tracks if t.kind == TrackKind.VIDEO_TITLE}
    scan = scan_titles(job)
    playlists = preview.get("playlists") or {}
    jumped = jumped_into(preview)
    existing = (await db.execute(select(MenuProposal).where(col(MenuProposal.job_id) == job.id))).scalars().all()
    undecided = (MenuProposalStatus.PROPOSED, MenuProposalStatus.INFO)
    decided_tracks = {p.track_id for p in existing if p.track_id is not None and p.status not in undecided}
    for old in existing:
        if old.status in undecided:
            await db.delete(old)

    resolved = [r for b in buttons_of(preview) for r in resolve_all(b, scan, playlists, jumped, titles_by_ref)]
    menu_dir = _menu_copy(task)
    if menu_dir is not None:
        audio_of = read_audio_of(menu_dir, playlist_names(resolved, scan))
        resolved = with_audio_versions(resolved, scan, playlists, audio_of)
    scenes = scene_buttons(resolved)
    chapters = dvd_chapters(resolved)
    main_id = main_feature(job, tracks)
    rows: list[MenuProposal] = []
    for r in best_buttons(resolved, scenes).values():
        if r.names_title and r.track is not None and r.track.id in decided_tracks:
            continue
        chapter_of = len(chapters.get(r.key, set())) > 1 or r.ref in scenes
        row = await _row(db, job, task, r, chapter_of, main_id)
        db.add(row)
        rows.append(row)
    await db.flush()
    logger.info(
        "menu proposals job_id=%s rows=%d proposed=%d",
        job.id,
        len(rows),
        sum(1 for r in rows if r.status == MenuProposalStatus.PROPOSED),
    )
    return rows


def read_preview(preview_dir: Path) -> dict[str, Any] | None:
    try:
        data = json.loads((preview_dir / PREVIEW_FILE).read_text())
    except (OSError, ValueError) as e:
        logger.warning("menu preview unreadable dir=%s: %s", preview_dir, e)
        return None
    return data if isinstance(data, dict) else None
