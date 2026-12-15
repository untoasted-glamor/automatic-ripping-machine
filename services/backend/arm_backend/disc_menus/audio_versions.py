"""Menu buttons that play a title with another audio track (plan 2026-12-10 C3).

A Blu-ray often plays its commentary through a second playlist of the movie's clips that lists only the commentary
stream (Steins;Gate: The Movie: "U.S. Commentary" plays `00015.mpls`, clip `00033` with audio 0x1102 alone, while the
movie title is `00029.mpls`, the same clip with three audio streams). MakeMKV makes one title of the two, so the
button resolves to the movie, but it is a version of the movie's audio, not a name for it. Such a button never names
its title: it gets an `info` row naming the stream it plays.

The stream tables come from the menu copy's `BDMV/PLAYLIST/` files (the preview lists only the playlists buttons
play, and without their streams).
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from arm_common.disc_menus.hdmv import parse_playlist

logger = logging.getLogger("arm_backend.disc_menus.audio_versions")

AudioOf = dict[str, tuple[int, ...]]
"""Each playlist's audio stream PIDs, by playlist name ("00015")."""


def read_audio(menu_dir: Path, name: str) -> tuple[int, ...] | None:
    """The audio stream PIDs a playlist of the menu copy lists, or None when it can't be read."""
    path = menu_dir / "BDMV" / "PLAYLIST" / f"{name}.mpls"
    try:
        playlist = parse_playlist(path.read_bytes())
    except (OSError, ValueError, IndexError) as e:
        logger.info("menu playlist unreadable path=%s: %s", path, e)
        return None
    return tuple(e.pid for e in playlist.streams.get("audio", ()))


def source_name(title: dict[str, Any]) -> str | None:
    """The playlist a scan title was made from ("00029" for "00029.mpls"), or None for one MakeMKV split
    ("00016.mpls(1)") or that names none."""
    source = str(title.get("source_playlist") or "")
    return source.removesuffix(".mpls") if source.endswith(".mpls") else None


def read_audio_of(menu_dir: Path, names: set[str]) -> AudioOf:
    """The audio PIDs of each named playlist the menu copy has."""
    out: AudioOf = {}
    for name in sorted(names):
        pids = read_audio(menu_dir, name)
        if pids is not None:
            out[name] = pids
    return out


def alternate_audio(
    playlist: str, clips: list[int], title: dict[str, Any], title_clips: list[int], audio_of: AudioOf
) -> tuple[int, ...] | None:
    """The audio PIDs a button's playlist plays when it is another audio version of `title`: another playlist of
    the same clips as the title's source, listing fewer audio streams. None otherwise."""
    source = source_name(title)
    if source is None or source == playlist or not clips or clips != title_clips:
        return None
    mine, theirs = audio_of.get(playlist), audio_of.get(source)
    if not mine or theirs is None or len(mine) >= len(theirs):
        return None
    return mine


def audio_note(index: int | None, pids: tuple[int, ...]) -> str:
    streams = ", ".join(f"0x{p:04X}" for p in pids)
    noun = "stream" if len(pids) == 1 else "streams"
    return f"an audio track of title {index} ({noun} {streams})"
