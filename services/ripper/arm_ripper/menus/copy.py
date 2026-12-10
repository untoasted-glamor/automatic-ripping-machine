"""Copy a disc's menu out of a backup or a file source into `<job raw>/menu/` (design v5, "What the ripper copies").

The copy is generous and unparsed: what it leaves out can't be got back without the disc once the backup is gone,
so it takes more than any one pack rule needs, and every parse happens later in the pack build, which can be redone.

Blu-ray, into `menu/BDMV/` in the disc's own layout:
- all of `BDMV/` except `STREAM/` and `JAR/` (index, movie objects, playlists, clip info, `AUXDATA/`, `META/`,
  `BDJO/` and their `BACKUP/` copies);
- every clip in `STREAM/` at or under `clip_cap` bytes (the menu clips and small backgrounds);
- for each bigger clip whose clip info lists an IG stream, only that clip's IG packets (with the PAT and PMT), as
  `STREAM/<clip>.ig.m2ts`, so a menu muxed into a title clip still comes along;
- every bigger clip that plays under a menu that isn't a pop-up, whole, up to `background_cap` bytes: the menu's
  background video (Princess Tutu's 298 MiB and Steins;Gate's 110 MiB loops). The copy finds them in what it has
  already taken: a playlist whose stream table lists an IG stream, read from the clip that carries it, plays its
  menu over its own play items. Pop-up menus are left out, so the feature they sit on isn't copied. A background
  that is lost, unreadable or over the cap is logged and left out; the menu then shows over black.

DVD, into `menu/VIDEO_TS/`: every `.IFO` and `.BUP`, `VIDEO_TS.VOB`, every `VTS_nn_0.VOB` (the menu VOBs), and the
title VOBs of any title set whose title cells show buttons (motion menus built as titles with highlights).

`listing.json` beside them records the source's whole file list with sizes, for rules that come later, and
`counts.json` the subtitle events of each clip or title set left out (PG events per PID of a Blu-ray clip,
subpicture units per stream of a DVD title set), so the pack build can still pair the disc's subtitle streams with
the encodes' `.sup` sidecars once the backup is gone. Counting reads those big files once (about 2.3 s per GiB).
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO

from arm_common.disc_menus import MenuParseError, dvd, hdmv, ig, pg, ts
from arm_common.path_containment import safe_join
from arm_ripper.menus import tree as disc_tree

logger = logging.getLogger(__name__)

CLIP_CAP = 100 * 2**20
BACKGROUND_CAP = 2 * 2**30
ALWAYS_ON, POPUP, UNKNOWN = "always_on", "popup", "unknown"  # an IG menu's model, as the background rule reads it
LISTING = "listing.json"
COUNTS = "counts.json"
_CHUNK = 4 * 2**20
_BD_SKIP = ("bdmv/stream/", "bdmv/jar/")
_DVD_ALWAYS = re.compile(r"^(?:.+\.(?:IFO|BUP)|VIDEO_TS\.VOB|VTS_\d\d_0\.VOB)$", re.IGNORECASE)
_DVD_TITLE_VOB = re.compile(r"^VTS_(\d\d)_([1-9])\.VOB$", re.IGNORECASE)
_VTS_IFO = re.compile(r"^VTS_(\d\d)_0\.IFO$", re.IGNORECASE)


@dataclass
class MenuCopy:
    """What one copy took."""

    disc: str | None = None  # "bd", "dvd", or None when the source has neither BDMV nor VIDEO_TS
    files: int = 0
    bytes: int = 0
    missing: list[str] = field(default_factory=list)  # files the copy needed that are lost or unreadable
    ig_filtered: list[str] = field(default_factory=list)  # big clips reduced to their IG packets
    title_sets: list[int] = field(default_factory=list)  # DVD title sets whose title VOBs came along
    backgrounds: list[str] = field(default_factory=list)  # big clips taken whole as a menu's background
    counts: dict[str, dict[str, dict[str, int]]] = field(default_factory=dict)  # counts.json

    @property
    def complete(self) -> bool:
        return self.disc is not None and not self.missing


def _write(t: disc_tree.DiscTree, src: str, dest: Path, rel: str, result: MenuCopy, lost: set[str]) -> None:
    if src.lower() in lost:
        result.missing.append(src)
        return
    n = _try_write(t, src, dest, rel)
    if n is None:
        result.missing.append(src)
        return
    result.files += 1
    result.bytes += n


def _try_write(t: disc_tree.DiscTree, src: str, dest: Path, rel: str) -> int | None:
    """Copy `src` to `dest/rel`; the bytes written, or None (logged) when it would land outside `dest` or can't be
    read."""
    try:
        target = safe_join(dest, rel)
    except ValueError:
        logger.warning("menu copy: %r would land outside the menu folder; skipped", src)
        return None
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        with t.open(src) as f, target.open("wb") as out:
            return _pump(f, out)
    except OSError as e:
        logger.warning("menu copy: %s unreadable: %s", src, e)
        target.unlink(missing_ok=True)
        return None


def _pump(f: IO[bytes], out: IO[bytes]) -> int:
    n = 0
    while chunk := f.read(_CHUNK):
        out.write(chunk)
        n += len(chunk)
    return n


def _copy_bd(t: disc_tree.DiscTree, dest: Path, cap: int, lost: set[str], result: MenuCopy, *, count: bool) -> None:
    files = t.files()
    stream = {k: v for k, v in files.items() if k.lower().startswith("bdmv/stream/")}
    for src in sorted(files):
        if not src.lower().startswith("bdmv/") or src.lower().startswith(_BD_SKIP):
            continue
        _write(t, src, dest, src, result, lost)
    clpi = disc_tree.listdir(t, "BDMV/CLIPINF")
    for src, size in sorted(stream.items()):
        name = src.rsplit("/", 1)[1]
        if not name.lower().endswith(".m2ts") or "/" in src[len("bdmv/stream/") :]:
            continue
        if size <= cap:
            _write(t, src, dest, src, result, lost)
            continue
        info = next((k for k in clpi if k.lower() == name[:5].lower() + ".clpi"), None)
        data = disc_tree.read(t, f"BDMV/CLIPINF/{info}") if info else None
        if data is None:
            continue
        try:
            ci = hdmv.parse_clip_info(data)
        except MenuParseError:
            continue
        ig_pids, pg_pids = ci.pids(hdmv.IG_CODING), ci.pids(hdmv.PG_CODING)
        if src.lower() in lost:
            if ig_pids:
                result.missing.append(src)
            continue
        if ig_pids:
            _filter_ig(t, src, dest, {0, *ci.pmt_pids, *ig_pids}, result)
        if pg_pids and count:
            counted = _count_pg(t, src, set(pg_pids))
            if counted is not None:
                result.counts.setdefault("bd", {})[name[:5]] = counted


def _filter_ig(t: disc_tree.DiscTree, src: str, dest: Path, pids: set[int], result: MenuCopy) -> None:
    target = safe_join(dest, src[: -len(".m2ts")] + ".ig.m2ts")
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        with t.open(src) as f, target.open("wb") as out:
            n = ts.filter_pids(f, out, pids)
    except OSError as e:
        logger.warning("menu copy: IG filter of %s failed: %s", src, e)
        target.unlink(missing_ok=True)
        result.missing.append(src)
        return
    result.files += 1
    result.bytes += n * ts.PACKET
    result.ig_filtered.append(src.rsplit("/", 1)[1][:5])


def _count_pg(t: disc_tree.DiscTree, src: str, pids: set[int]) -> dict[str, int] | None:
    """Shown PG events per PID of one clip (the PIDs as decimal strings), or None when it can't be read."""
    payloads: dict[int, list[bytes]] = {p: [] for p in pids}
    try:
        with t.open(src) as f:
            for pid, _pts, data in ts.pes_payloads(ts.packets(f), pids):
                payloads[pid].append(data)
    except OSError as e:
        logger.warning("menu copy: PG count of %s failed: %s", src, e)
        return None
    return {str(p): pg.count_payloads(v) for p, v in sorted(payloads.items())}


# ------------------------------------------------------------------------------------------ menu backgrounds


def _copied_files(dest: Path, folder: str, suffix: str) -> dict[str, Path]:
    """The files ending in `suffix` directly in the copy's `folder` (two levels, any case), by lower-case name."""
    d = next((p for p in dest.glob("*/*") if p.is_dir() and p.relative_to(dest).as_posix().lower() == folder), None)
    return {p.name.lower(): p for p in d.iterdir() if p.name.lower().endswith(suffix)} if d else {}


def _read_playlist(path: Path) -> hdmv.Playlist | None:
    try:
        return hdmv.parse_playlist(path.read_bytes())
    except (OSError, MenuParseError) as e:
        logger.info("menu copy: %s unreadable (%s); not checked for a menu background", path.name, e)
        return None


def _ig_clip(pl: hdmv.Playlist, e: hdmv.StreamEntry) -> str | None:
    """The clip that carries IG stream `e` of `pl`: its play item's clip, or a clip of one of its subpaths."""
    if e.ref == "item":
        return pl.items[0].clip  # streams come from a play item's stream table, so there is one
    sp = pl.subpaths[e.subpath] if e.subpath < len(pl.subpaths) else None
    return sp.clips[e.subclip] if sp and e.subclip < len(sp.clips) else None


def _ig_popups(f: Path, pid: int) -> list[bool]:
    """Whether each display set of IG `pid` in stream file `f` is a pop-up; empty when none can be read."""
    try:
        with f.open("rb") as fh:
            payloads = [data for _pid, _pts, data in ts.pes_payloads(ts.packets(fh), {pid})]
    except OSError as e:
        logger.info("menu copy: IG of %s unreadable: %s", f.name, e)
        return []
    return [ds.ics.popup for ds in ig.display_sets(payloads)]


def _menu_model(pl: hdmv.Playlist, e: hdmv.StreamEntry, streams: dict[str, Path]) -> str:
    """`ALWAYS_ON`, `POPUP` or `UNKNOWN` for IG stream `e` of `pl`, read from the copied stream files."""
    clip = _ig_clip(pl, e)
    f = (streams.get(f"{clip}.m2ts") or streams.get(f"{clip}.ig.m2ts")) if clip else None
    popups = _ig_popups(f, e.pid) if f else []
    if not popups:
        return UNKNOWN
    return POPUP if all(popups) else ALWAYS_ON


def _background_model(pl: hdmv.Playlist, streams: dict[str, Path]) -> str | None:
    """The model of the menu `pl` plays its items under; None when it carries no menu or only pop-ups."""
    models = {_menu_model(pl, e, streams) for e in pl.streams.get("ig", ())}
    if ALWAYS_ON in models:
        return ALWAYS_ON
    return UNKNOWN if UNKNOWN in models else None


def background_clips(dest: Path) -> dict[str, str]:
    """Each clip that plays under a menu that isn't a pop-up, in the Blu-ray menu copy at `dest`, with that menu's
    model: `ALWAYS_ON`, or `UNKNOWN` when its IG can't be read (lost, or no display set)."""
    streams = _copied_files(dest, "bdmv/stream", ".m2ts")
    out: dict[str, str] = {}
    for path in sorted(_copied_files(dest, "bdmv/playlist", ".mpls").values()):
        pl = _read_playlist(path)
        if pl is None or (model := _background_model(pl, streams)) is None:
            continue
        for it in pl.items:
            if out.get(it.clip) != ALWAYS_ON:
                out[it.clip] = model
    return out


def _source_streams(t: disc_tree.DiscTree) -> dict[str, tuple[str, int]]:
    """The source's `BDMV/STREAM/` files, by lower-case name: their own path and size."""
    prefix = "bdmv/stream/"
    return {
        k[len(prefix) :].lower(): (k, v)
        for k, v in t.files().items()
        if k.lower().startswith(prefix) and "/" not in k[len(prefix) :]
    }


def _left_out(src: str, size: int, cap: int, lost: set[str]) -> str | None:
    """Why a background clip can't be taken whole, or None when it can."""
    if src.lower() in lost:
        return "lost"
    return f"{size} bytes, over the {cap} cap" if size > cap else None


def _copy_backgrounds(t: disc_tree.DiscTree, dest: Path, cap: int, lost: set[str], result: MenuCopy) -> None:
    """Copy whole each clip that plays under a menu that isn't a pop-up and that the clip cap left out."""
    sources = _source_streams(t)
    copied = _copied_files(dest, "bdmv/stream", ".m2ts")
    for clip, model in sorted(background_clips(dest).items()):
        name = f"{clip}.m2ts".lower()
        if name not in sources or name in copied:
            continue
        src, size = sources[name]
        why = _left_out(src, size, cap, lost)
        if why:
            logger.warning("menu copy: background %s left out (%s); its menu shows over black", src, why)
            continue
        if model == UNKNOWN:
            logger.info("menu copy: %s plays under a menu whose kind can't be read; taking it as a background", src)
        n = _try_write(t, src, dest, src)
        if n is not None:
            logger.info("menu copy: took background %s whole (%d bytes)", src, n)
            result.files += 1
            result.bytes += n
            result.backgrounds.append(clip)


def _count_subpictures(t: disc_tree.DiscTree, vobs: list[tuple[str, int]]) -> dict[str, int] | None:
    def packs() -> Iterator[bytes]:
        for name, _size in vobs:
            with t.open(name) as f:
                while len(pk := f.read(dvd.SECTOR)) == dvd.SECTOR:
                    yield pk

    try:
        return {str(k): v for k, v in sorted(dvd.count_subpictures(packs()).items())}
    except OSError as e:
        logger.warning("menu copy: subpicture count of %s failed: %s", vobs[0][0] if vobs else "?", e)
        return None


def _read_sector(t: disc_tree.DiscTree, vobs: list[tuple[str, int]], sector: int) -> bytes | None:
    """Sector `sector` of a title set's title VOBs taken as one stream (VTS_nn_1.VOB, _2, ...)."""
    off = sector * dvd.SECTOR
    for name, size in vobs:
        if off < size:
            with t.open(name) as f:
                if f.seekable():
                    f.seek(off)
                else:  # a 7-Zip stream: read up to it
                    left = off
                    while left > 0 and (chunk := f.read(min(left, _CHUNK))):
                        left -= len(chunk)
                return f.read(dvd.SECTOR)
        off -= size
    return None


def title_buttons(t: disc_tree.DiscTree, vts_ifo: bytes, n: int, vobs: list[tuple[str, int]]) -> bool:
    """True when any title cell of title set `n` starts with a NAV pack that shows buttons."""
    for pgc in dvd.parse_vts(vts_ifo, n).title_pgcs:
        for cell in pgc.cells:
            pk = _read_sector(t, vobs, cell.first)
            if pk is not None and dvd.highlight_of(pk) is not None:
                return True
    return False


def _copy_dvd(t: disc_tree.DiscTree, dest: Path, lost: set[str], result: MenuCopy, *, count: bool) -> None:
    folder = disc_tree.listdir(t, "VIDEO_TS")
    prefix = next(k for k in t.files() if k.lower().startswith("video_ts/")).split("/", 1)[0]
    for name in sorted(folder):
        if _DVD_ALWAYS.match(name):
            _write(t, f"{prefix}/{name}", dest, f"{prefix}/{name}", result, lost)
    titles: dict[int, list[tuple[str, int]]] = {}
    for name, size in sorted(folder.items()):
        if m := _DVD_TITLE_VOB.match(name):
            titles.setdefault(int(m.group(1)), []).append((f"{prefix}/{name}", size))
    for name in sorted(folder):
        m = _VTS_IFO.match(name)
        if not m or int(m.group(1)) not in titles:
            continue
        n = int(m.group(1))
        vobs = titles[n]
        ifo = disc_tree.read(t, f"{prefix}/{name}")
        buttons = True
        try:
            buttons = ifo is not None and title_buttons(t, ifo, n, vobs)
        except (MenuParseError, OSError) as e:
            logger.info("menu copy: title set %d's title cells unreadable: %s; taking its title VOBs", n, e)
        if buttons:
            result.title_sets.append(n)
            for src, _size in vobs:
                _write(t, src, dest, src, result, lost)
        elif count and not any(src.lower() in lost for src, _ in vobs):
            counted = _count_subpictures(t, vobs)
            if counted:
                result.counts.setdefault("dvd", {})[str(n)] = counted


def copy_menu(
    t: disc_tree.DiscTree,
    dest: Path,
    *,
    clip_cap: int = CLIP_CAP,
    background_cap: int = BACKGROUND_CAP,
    lost: Iterable[str] = (),
    count: bool = True,
) -> MenuCopy:
    """Copy the menu of the disc in `t` into `dest` (made if missing). `lost` names files a damaged backup lost
    (relative paths, any case): the copy never reads them, and lists them in `missing` when it needed them.
    `count` False skips `counts.json` (no read of the big files). `clip_cap` and `background_cap` are the sizes up
    to which a Blu-ray clip is taken whole, any clip and a menu's background (see the module docstring)."""
    lost_set = {p.strip("/").lower() for p in lost}
    result = MenuCopy()
    files = t.files()
    dest.mkdir(parents=True, exist_ok=True)
    if disc_tree.find(t, "BDMV/index.bdmv") is not None:
        result.disc = "bd"
        _copy_bd(t, dest, clip_cap, lost_set, result, count=count)
        _copy_backgrounds(t, dest, background_cap, lost_set, result)
    elif disc_tree.find(t, "VIDEO_TS/VIDEO_TS.IFO") is not None:
        result.disc = "dvd"
        _copy_dvd(t, dest, lost_set, result, count=count)
    else:
        return result
    (dest / LISTING).write_text(json.dumps({"files": dict(sorted(files.items())), "lost": sorted(lost_set)}, indent=1))
    (dest / COUNTS).write_text(json.dumps(result.counts, indent=1, sort_keys=True))
    return result
