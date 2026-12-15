"""Menu buttons that play a title with another audio track (fork only, plan 2026-12-10 C3). Playlists are built at
test time (`tests._disc_menu_builders`), cut down from Steins;Gate: The Movie: the movie title is `00029` (clip 33,
three audio streams) and "U.S. Commentary" plays `00015` (clip 33, the commentary stream 0x1102 alone)."""

from __future__ import annotations

import os
from pathlib import Path

os.environ.setdefault("DATABASE_URL", "postgresql://x:x@localhost/x")
os.environ.setdefault("ARM_SERVICE_TOKEN", "tok-service")

from arm_backend.disc_menus.audio_versions import (  # noqa: E402
    alternate_audio,
    audio_note,
    read_audio,
    read_audio_of,
    source_name,
)
from tests import _disc_menu_builders as b  # noqa: E402

_ENG, _JPN, _COMM = (0x1100, 0x83, "eng"), (0x1101, 0x83, "jpn"), (0x1102, 0x83, "eng")


def _menu_copy(tmp_path: Path, playlists: dict[str, bytes]) -> Path:
    folder = tmp_path / "BDMV" / "PLAYLIST"
    folder.mkdir(parents=True)
    for name, data in playlists.items():
        (folder / f"{name}.mpls").write_bytes(data)
    return tmp_path


def test_read_audio(tmp_path: Path) -> None:
    menu = _menu_copy(
        tmp_path,
        {
            "00029": b.mpls([("00033", 0, 100)], audio=(_ENG, _JPN, _COMM)),
            "00030": b.mpls([("00034", 0, 100)], audio=()),
            "00031": b"MPLS0200",  # cut short
            "00032": b"nope",
        },
    )
    assert read_audio(menu, "00029") == (0x1100, 0x1101, 0x1102)
    assert read_audio(menu, "00030") == ()
    assert read_audio(menu, "00031") is None
    assert read_audio(menu, "00032") is None
    assert read_audio(menu, "00099") is None
    assert read_audio_of(menu, {"00029", "00030", "00032", "00099"}) == {"00029": (0x1100, 0x1101, 0x1102), "00030": ()}


def test_source_name() -> None:
    assert source_name({"source_playlist": "00029.mpls"}) == "00029"
    assert source_name({"source_playlist": "00016.mpls(1)"}) is None
    assert source_name({"source_playlist": None}) is None
    assert source_name({}) is None


def test_alternate_audio() -> None:
    movie = {"index": 0, "segment_map": "33", "source_playlist": "00029.mpls"}
    audio_of = {"00029": (0x1100, 0x1101, 0x1102), "00015": (0x1102,), "00014": (), "00013": (1, 2, 3)}
    assert alternate_audio("00015", [33], movie, [33], audio_of) == (0x1102,)
    # Not another version: its own title, other clips, no clips.
    assert alternate_audio("00029", [33], movie, [33], audio_of) is None
    assert alternate_audio("00015", [33, 36], movie, [33], audio_of) is None
    assert alternate_audio("00015", [], movie, [], audio_of) is None
    # A title MakeMKV split, or one naming no playlist.
    assert alternate_audio("00015", [33], {**movie, "source_playlist": "00029.mpls(1)"}, [33], audio_of) is None
    # Audio that can't be read, no audio at all, or as much audio as the title's.
    assert alternate_audio("00012", [33], movie, [33], audio_of) is None
    assert alternate_audio("00015", [33], {**movie, "source_playlist": "00011.mpls"}, [33], audio_of) is None
    assert alternate_audio("00014", [33], movie, [33], audio_of) is None
    assert alternate_audio("00013", [33], movie, [33], audio_of) is None


def test_audio_note() -> None:
    assert audio_note(0, (0x1102,)) == "an audio track of title 0 (stream 0x1102)"
    assert audio_note(3, (0x1100, 0x1A02)) == "an audio track of title 3 (streams 0x1100, 0x1A02)"
