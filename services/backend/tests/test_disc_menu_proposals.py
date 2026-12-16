"""Names proposed from a disc menu (fork only, disc menus M2): which track a button plays, the role and name its
label gives, one row per title, and a re-run that keeps the owner's decisions. The Blu-ray case is cut down from
Hanako BD D2 (ledger T47): episode buttons play the play-all from its marks, the bonus buttons play their own
playlists, and three bonuses weren't ripped.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

os.environ.setdefault("DATABASE_URL", "postgresql://x:x@localhost/x")
os.environ.setdefault("ARM_SERVICE_TOKEN", "tok-service")

import pytest  # noqa: E402

from arm_backend.disc_menus.proposals import (  # noqa: E402
    clean_label,
    jumped_into,
    lead_number,
    main_feature,
    make_proposals,
    match_bd,
    match_dvd,
    parts_played,
    plays_text,
    read_preview,
    resolve,
    role_of,
    split_parts,
    with_audio_versions,
)
from arm_common import (  # noqa: E402
    DiscType,
    Job,
    MediaType,
    MenuProposal,
    MenuProposalStatus,
    Track,
    TrackKind,
    TrackRole,
    TrackStatus,
    TranscodeTask,
)
from tests import _disc_menu_builders as builders  # noqa: E402
from tests._fakes import FakeSession  # noqa: E402

JOB = "job_01JZXR7K3M5Q8N4VWA00000001"
T = 45000


@pytest.mark.parametrize(
    ("label", "role"),
    [
        ("Play All", TrackRole.PLAY_ALL),
        ("Promo Videos", TrackRole.TRAILER),
        ("Trailers", TrackRole.TRAILER),
        ("Japanese PV", TrackRole.TRAILER),
        ("TV CM", TrackRole.TRAILER),
        ("Textless Opening Song ver. 1", TrackRole.OTHER),
        ("Creditless ED", TrackRole.OTHER),
        ("OVA", TrackRole.SPECIAL),
        ("Episode 3", TrackRole.SPECIAL),
        ("Next Episode Preview", TrackRole.EXTRA),
        ("FunimationCon 2020: Toilet-bound Hanako-kun Panel", TrackRole.EXTRA),
    ],
)
def test_role_of(label: str, role: TrackRole) -> None:
    assert role_of(label) == role


def test_label_helpers() -> None:
    assert clean_label("  ■ Dolby TrueHD:  English 5.1 ") == "Dolby TrueHD: English 5.1"
    assert clean_label("Close —") == "Close"
    assert lead_number("Spook 8: Mitsuba") == 8
    assert lead_number("Episode 12") == 12
    assert lead_number("03 - The Title") == 3
    assert lead_number("Spook 1l: The Hell of Mirrors Part 2") is None
    assert lead_number("Promo Videos") is None


_PLAYLISTS = {
    "00008": {
        "items": [{"clip": "00014", "in": 0, "out": 1446 * T}, {"clip": "00015", "in": 0, "out": 1447 * T}],
        "marks": [],
    },
    "00022": {"items": [{"clip": "00027", "in": 0, "out": 2618 * T}], "marks": []},
    "00023": {"items": [{"clip": "00028", "in": 0, "out": 100 * T}, {"clip": "00058", "in": 0, "out": 35 * T}],
              "marks": []},
    "00024": {"items": [{"clip": "00029", "in": 0, "out": 92 * T}], "marks": []},
}  # fmt: skip
_TITLES = [
    {"index": 0, "segment_map": "14", "source_playlist": "00009.mpls"},
    {"index": 1, "segment_map": "15", "source_playlist": "00010.mpls"},
    {"index": 5, "segment_map": "14,15", "source_playlist": "00008.mpls"},
    {"index": 7, "segment_map": "27", "source_playlist": "00022.mpls"},
    {"index": 8, "segment_map": "28,58", "source_playlist": "00023.mpls"},
    {"index": 19, "segment_map": "29", "source_playlist": "00024.mpls"},
]


def _plays(playlist: str, start: int = 0) -> dict[str, Any]:
    return {"kind": "plays", "playlist": playlist, "start": start, "mark": None}


def test_match_bd() -> None:
    jumped = frozenset({"00008"})
    assert match_bd(_PLAYLISTS, _TITLES, _plays("00008"), "Play All", jumped) == 5
    # The menu jumps into the play-all of episodes: each episode button plays the clip it starts in.
    assert match_bd(_PLAYLISTS, _TITLES, _plays("00008"), "Spook 8", jumped) == 0
    assert match_bd(_PLAYLISTS, _TITLES, _plays("00008", 1446 * T + 10), "Spook 9", jumped) == 1
    # Not jumped into: the playlist is one program (an extra in parts), its whole title.
    assert match_bd(_PLAYLISTS, _TITLES, _plays("00008"), "Outtakes") == 5
    # A multi-clip bonus with no single-clip title: the whole playlist.
    assert match_bd(_PLAYLISTS, _TITLES, _plays("00023"), "Promo Videos", frozenset({"00023"})) == 8
    assert match_bd(_PLAYLISTS, _TITLES, _plays("00022"), "Panel") == 7
    assert match_bd(_PLAYLISTS, _TITLES, _plays("00099"), "x") is None
    assert match_bd(_PLAYLISTS, [], _plays("00022"), "x") is None
    # No title of the whole playlist: the clip the play starts in.
    assert match_bd(_PLAYLISTS, [t for t in _TITLES if t["index"] != 5], _plays("00008"), "x") == 0
    # Past the playlist's end: no clip, the whole playlist.
    assert match_bd(_PLAYLISTS, _TITLES, _plays("00008", 99999 * T), "x", jumped) == 5


def test_jumped_into() -> None:
    preview = _preview(
        ("1", _button("1", 1, "Spook 8", _plays("00008"))),
        ("1", _button("1", 2, "Spook 9", _plays("00008", 1446 * T + 10))),
        ("1", _button("1", 3, "Promo", _plays("00023", 50 * T))),  # partway into its first clip only
        ("2", _button("2", 4, "Gone", _plays("00099", 99 * T))),
        ("2", {"id": 5, "outcome": {"kind": "menu", "at": "m p1"}}),
    )
    assert jumped_into(preview) == {"00008"}


def test_match_bd_prefers_the_title_named_after_the_playlist() -> None:
    titles = [
        {"index": 3, "segment_map": "27", "source_playlist": "00030.mpls"},
        {"index": 7, "segment_map": "27", "source_playlist": "00022.mpls"},
    ]
    assert match_bd(_PLAYLISTS, titles, _plays("00022"), "x") == 7


def test_match_dvd_and_plays_text() -> None:
    titles = [{"index": 0, "original_title_id": 1}, {"index": 1, "original_title_id": 2}, {"index": 2}]
    o = {"kind": "plays_title", "title": 2, "chapter": 1}
    assert match_dvd(titles, o) == 1
    assert match_dvd(titles, {**o, "title": 9}) is None
    assert plays_text(o) == "title 2, chapter 1"
    assert plays_text(_plays("00008", 1446 * T)) == "00008.mpls from 24:06"
    assert plays_text(_plays("00022")) == "00022.mpls"


def test_read_preview(tmp_path: Path) -> None:
    assert read_preview(tmp_path) is None
    (tmp_path / "preview.json").write_text("{bad")
    assert read_preview(tmp_path) is None
    (tmp_path / "preview.json").write_text("[1]")
    assert read_preview(tmp_path) is None
    (tmp_path / "preview.json").write_text('{"pages": []}')
    assert read_preview(tmp_path) == {"pages": []}


def _track(index: int, **kw: Any) -> Track:
    fields: dict[str, Any] = dict(
        id=f"trk_{index}", job_id=JOB, kind=TrackKind.VIDEO_TITLE, index=index, source_ref=str(index),
        status=TrackStatus.DONE, attempts=0,
    )  # fmt: skip
    fields.update(kw)
    return Track(**fields)


def _button(page: str, bid: int, label: str, outcome: dict[str, Any], score: float = 0.99) -> dict[str, Any]:
    return {"id": bid, "box": [0, 0, 1, 1], "visible": True, "label": label, "score": score, "outcome": outcome}


def _preview(*buttons: tuple[str, dict[str, Any]]) -> dict[str, Any]:
    pages: dict[str, list[dict[str, Any]]] = {}
    for page, b in buttons:
        pages.setdefault(page, []).append(b)
    return {
        "schema": "menu-preview-1",
        "disc": "bd",
        "pages": [{"id": p, "at": f"m p{p}", "buttons": bs} for p, bs in pages.items()],
        "playlists": _PLAYLISTS,
    }


def _db(*tracks: Track) -> tuple[FakeSession, Job]:
    db = FakeSession()
    job = Job(id=JOB, disc_type=DiscType.BLURAY, title="Show", metadata_json={"scan_result": {"titles": _TITLES}})
    db.rows["jobs"] = [job]
    db.rows["tracks"] = list(tracks) or [
        _track(0, role=TrackRole.EPISODE, episode_number=8),
        _track(1, role=TrackRole.EPISODE, episode_number=9),
        _track(5, role=TrackRole.PLAY_ALL, excluded=True),
        _track(7, role=TrackRole.EXTRA),
        _track(8, role=TrackRole.EXTRA),
    ]
    return db, job


_D2 = _preview(
    ("1", _button("1", 10, "Play All", _plays("00008"))),
    ("2", _button("2", 9, "Spook 8: Mitsuba", _plays("00008"))),
    ("2", _button("2", 10, "Spook 7: Wrong", _plays("00008", 1446 * T))),
    ("2", _button("2", 11, "Episodes", {"kind": "menu", "at": "m p2"})),
    ("3", _button("3", 11, "FunimationCon 2020: Panel", _plays("00022"), 0.5)),
    ("3", _button("3", 12, "Promo Videos", _plays("00023"))),
    ("3", _button("3", 13, "Textless Opening Song ver. 1", _plays("00024"))),
    ("4", _button("4", 11, "FunimationCon 2020: Toilet-bound Hanako-kun Panel", _plays("00022"), 0.99)),
    ("4", _button("4", 2, "", _plays("00022"))),
)


async def test_make_proposals_on_a_blu_ray() -> None:
    db, job = _db()
    rows = await make_proposals(db, job, _D2)  # type: ignore[arg-type]
    # The opening the job had no track for gets one, left out and kept whatever its length once ticked.
    [op] = [t for t in db.rows["tracks"] if t.index == 19]
    assert (op.kind, op.source_ref, op.status, op.excluded, op.any_length, op.role) == (
        TrackKind.VIDEO_TITLE, "19", TrackStatus.QUEUED, True, True, None
    )  # fmt: skip
    got = {(r.track_id, r.plays): (r.status.value, r.role, r.name, r.note) for r in rows}
    assert got == {
        ("trk_5", "00008.mpls"): ("info", TrackRole.PLAY_ALL, None, "plays the episodes back to back"),
        ("trk_0", "00008.mpls"): ("info", TrackRole.EPISODE, None, "confirms episode 8"),
        ("trk_1", "00008.mpls from 24:06"): ("info", TrackRole.EPISODE, None, "identity has episode 9, the menu says 7"),
        ("trk_7", "00022.mpls"): (
            "proposed", TrackRole.EXTRA, "FunimationCon 2020: Toilet-bound Hanako-kun Panel", None
        ),
        ("trk_8", "00023.mpls"): ("proposed", TrackRole.TRAILER, "Promo Videos", None),
        (op.id, "00024.mpls"): ("proposed", TrackRole.OTHER, "Textless Opening Song ver. 1", "left out of the rip"),
    }  # fmt: skip
    # The better-read label wins, from its own page.
    panel = next(r for r in rows if r.track_id == "trk_7")
    assert (panel.page, panel.button, panel.score) == ("4", 11, 0.99)
    # Every row keeps the scan title it plays, a title with no track too.
    assert {r.plays: r.scan_title for r in rows if r.role != TrackRole.EPISODE} == {
        "00008.mpls": 5, "00022.mpls": 7, "00023.mpls": 8, "00024.mpls": 19
    }  # fmt: skip


async def test_a_title_under_the_minimum_says_so() -> None:
    db, job = _db()
    titles = [dict(t, duration_seconds=92 if t["index"] == 19 else 1400, size_bytes=5) for t in _TITLES]
    job.metadata_json = {"scan_result": {"titles": titles, "min_length_seconds": 120}}
    await make_proposals(db, job, _D2)  # type: ignore[arg-type]
    [op] = [t for t in db.rows["tracks"] if t.index == 19]
    assert (op.expected_duration_seconds, op.expected_size_bytes) == (92, 5)


async def test_a_rerun_makes_no_second_track() -> None:
    db, job = _db()
    await make_proposals(db, job, _D2)  # type: ignore[arg-type]
    rows = await make_proposals(db, job, _D2)  # type: ignore[arg-type]
    assert len([t for t in db.rows["tracks"] if t.index == 19]) == 1
    assert len([r for r in rows if r.scan_title == 19]) == 1


async def test_a_play_all_or_chapters_with_no_track_get_none() -> None:
    db, job = _db(_track(0))
    preview = _preview(
        ("1", _button("1", 1, "Play All", _plays("00024"))),
        ("1", _button("1", 2, "Panel", _plays("00022"))),
    )
    rows = await make_proposals(db, job, preview)  # type: ignore[arg-type]
    assert [t.index for t in db.rows["tracks"]] == [0, 7]
    assert {r.scan_title: r.status for r in rows} == {19: MenuProposalStatus.INFO, 7: MenuProposalStatus.PROPOSED}
    job.metadata_json = {
        "scan_result": {
            "titles": [{"index": 3, "original_title_id": 4, "duration_seconds": 50}],
            "min_length_seconds": 120,
        }
    }
    dvd = {
        "disc": "dvd",
        "pages": [{"id": "1", "buttons": [
            _button("1", 1, "Scene one", {"kind": "plays_title", "title": 4, "chapter": 1}),
            _button("1", 2, "Scene two", {"kind": "plays_title", "title": 4, "chapter": 2}),
        ]}],
    }  # fmt: skip
    [row] = await make_proposals(db, job, dvd)  # type: ignore[arg-type]
    assert (row.track_id, row.note) == (None, "not ripped: 50 s, under the rip's 120 s minimum")
    job.metadata_json = {"scan_result": {"titles": [{"index": 3, "original_title_id": 4}]}}
    [row] = await make_proposals(db, job, dvd)  # type: ignore[arg-type]
    assert (row.track_id, row.note) == (None, "not ripped")
    assert [t.index for t in db.rows["tracks"]] == [0, 7]


async def test_a_rerun_replaces_undecided_rows_and_keeps_decisions() -> None:
    db, job = _db()
    first = await make_proposals(db, job, _D2)  # type: ignore[arg-type]
    promo = next(r for r in first if r.track_id == "trk_8")
    promo.status = MenuProposalStatus.APPLIED
    rows = await make_proposals(db, job, _D2)  # type: ignore[arg-type]
    assert promo in db.rows["menu_proposals"]
    assert not any(r.track_id == "trk_8" for r in rows)
    assert len([r for r in db.rows["menu_proposals"] if isinstance(r, MenuProposal)]) == len(first)


async def test_excluded_bonus_and_an_episode_with_no_number() -> None:
    db, job = _db(_track(0, role=TrackRole.EPISODE), _track(7, excluded=True))
    preview = _preview(
        ("1", _button("1", 1, "Spook 8", _plays("00008"))),
        ("1", _button("1", 3, "Spook 9", _plays("00008", 1446 * T + 10))),
        ("1", _button("1", 2, "Panel", _plays("00022"))),
    )
    rows = {r.track_id: r for r in await make_proposals(db, job, preview)}  # type: ignore[arg-type]
    assert rows["trk_0"].note == "an episode button"
    assert (rows["trk_7"].status, rows["trk_7"].note) == (MenuProposalStatus.PROPOSED, "left out of the rip")


async def test_a_special_waits_for_its_season_0_number() -> None:
    db, job = _db(_track(7))
    rows = await make_proposals(db, job, _preview(("1", _button("1", 1, "Episode 1", _plays("00022")))))  # type: ignore[arg-type]
    assert (rows[0].role, rows[0].episode_number, rows[0].status) == (TrackRole.SPECIAL, None, "proposed")


async def test_dvd_buttons_for_chapters_of_one_title_are_info() -> None:
    db, job = _db(_track(0), _track(1))
    job.metadata_json = {"scan_result": {"titles": [{"index": 0, "original_title_id": 1},
                                                    {"index": 1, "original_title_id": 2}]}}  # fmt: skip
    preview = {
        "disc": "dvd",
        "pages": [{"id": "1", "buttons": [
            _button("1", 1, "Extra one", {"kind": "plays_title", "title": 1, "chapter": 1}),
            _button("1", 2, "Extra two", {"kind": "plays_title", "title": 1, "chapter": 3}),
            _button("1", 3, "Interview", {"kind": "plays_title", "title": 2, "chapter": 1}),
        ]}],
    }  # fmt: skip
    rows = {r.track_id: r for r in await make_proposals(db, job, preview)}  # type: ignore[arg-type]
    assert rows["trk_0"].note == "a chapter of this title"
    assert (rows["trk_1"].name, rows["trk_1"].status) == ("Interview", MenuProposalStatus.PROPOSED)


async def test_no_scan_means_nothing_is_ripped() -> None:
    db, job = _db(_track(7))
    job.metadata_json = {"scan_result": {"titles": "bad"}}
    rows = await make_proposals(db, job, _preview(("1", _button("1", 1, "Panel", _plays("00022")))))  # type: ignore[arg-type]
    assert (rows[0].note, rows[0].scan_title) == ("not ripped (the disc scan has no title for it)", None)
    job.metadata_json = {"scan_result": "bad"}
    rows = await make_proposals(db, job, _preview(("1", _button("1", 1, "Panel", _plays("00022")))))  # type: ignore[arg-type]
    assert rows[0].note == "not ripped (the disc scan has no title for it)"


# Cut down from Steins;Gate: The Movie (plan 2026-12-10 C2): "Play Movie" plays 00001 (the movie clip, then the
# credits and two short clips), and the scene selection's thumbnails play 00001 from its marks. The movie title is
# 00029 (clip 33 alone); MakeMKV made a title of each of 00001's other clips alone.
_SG_PLAYLISTS = {
    "00001": {"items": [{"clip": "00033", "in": 0, "out": 5400 * T}, {"clip": "00036", "in": 0, "out": 94 * T},
                        {"clip": "00001", "in": 0, "out": 10 * T}, {"clip": "00034", "in": 0, "out": T}],
              "marks": []},
    "00015": {"items": [{"clip": "00033", "in": 0, "out": 5400 * T}], "marks": []},
    "00016": {"items": [{"clip": "00019", "in": 0, "out": 120 * T}], "marks": []},
}  # fmt: skip
_SG_TITLES = [
    {"index": 0, "segment_map": "33", "source_playlist": "00029.mpls"},
    {"index": 1, "segment_map": "19", "source_playlist": "00016.mpls"},
    {"index": 10, "segment_map": "1", "source_playlist": "00001.m2ts"},
    {"index": 19, "segment_map": "34", "source_playlist": "00034.m2ts"},
    {"index": 20, "segment_map": "36", "source_playlist": "00036.m2ts"},
]


def _sg(*buttons: tuple[str, dict[str, Any]]) -> dict[str, Any]:
    return {**_preview(*buttons), "playlists": _SG_PLAYLISTS}


async def test_scene_selection_buttons_never_name_the_movie() -> None:
    db, job = _db(_track(0))
    job.metadata_json = {"scan_result": {"titles": _SG_TITLES}}
    preview = _sg(
        ("1", _button("1", 10, "Play Movie", _plays("00001"), 0.545)),
        ("3", _button("3", 25, "一", _plays("00001"), 0.852)),
        ("3", _button("3", 26, "中", _plays("00001", 430 * T), 0.174)),
        ("3", _button("3", 28, "K", _plays("00001", 1317 * T), 0.162)),
        # Scene buttons for a title nothing else plays, and with no track: info, and no track is made for it.
        ("5", _button("5", 1, "Trailer A", _plays("00016"), 0.9)),
        ("5", _button("5", 2, "Trailer B", _plays("00016", 60 * T), 0.9)),
    )
    rows = await make_proposals(db, job, preview)  # type: ignore[arg-type]
    got = {r.scan_title: (r.page, r.button, r.label, r.status, r.note) for r in rows}
    assert got == {
        0: ("1", 10, "Play Movie", MenuProposalStatus.PROPOSED, None),
        1: ("5", 1, "Trailer A", MenuProposalStatus.INFO, "not ripped"),
    }
    assert [t.index for t in db.rows["tracks"]] == [0]


async def test_only_scene_buttons_play_a_title_and_a_repeat_start_is_no_scene() -> None:
    db, job = _db(_track(0), _track(1))
    job.metadata_json = {"scan_result": {"titles": _SG_TITLES}}
    preview = _sg(
        ("3", _button("3", 25, "Scene 1", _plays("00001"), 0.9)),
        ("3", _button("3", 26, "Scene 2", _plays("00001", 430 * T), 0.95)),
        # Two buttons (two languages) on one page starting a title at the same point aren't a scene selection.
        ("4", _button("4", 1, "Trailer", _plays("00016"), 0.5)),
        ("4", _button("4", 2, "Bande-annonce", _plays("00016"), 0.6)),
    )
    rows = {r.track_id: r for r in await make_proposals(db, job, preview)}  # type: ignore[arg-type]
    assert (rows["trk_0"].label, rows["trk_0"].status, rows["trk_0"].note) == (
        "Scene 2", MenuProposalStatus.INFO, "a chapter of this title"
    )  # fmt: skip
    assert (rows["trk_1"].label, rows["trk_1"].status) == ("Bande-annonce", MenuProposalStatus.PROPOSED)


def _menu_task(tmp_path: Path) -> TranscodeTask:
    """A preview task over a menu copy whose movie playlist 00029 has three audio streams, the commentary playlist
    00015 the commentary stream alone, and "Play Movie"'s 00001 two."""
    folder = tmp_path / "menu" / "BDMV" / "PLAYLIST"
    folder.mkdir(parents=True)
    eng, jpn, comm = (0x1100, 0x83, "eng"), (0x1101, 0x83, "jpn"), (0x1102, 0x83, "eng")
    (folder / "00029.mpls").write_bytes(builders.mpls([("00033", 0, 100)], audio=(eng, jpn, comm)))
    (folder / "00015.mpls").write_bytes(builders.mpls([("00033", 0, 100)], audio=(comm,)))
    (folder / "00001.mpls").write_bytes(builders.mpls([("00033", 0, 100), ("00036", 0, 10)], audio=(eng, jpn)))
    return TranscodeTask(
        id="txt_p", session_application_id="sap_x", source_track_id="trk_m", output_path=str(tmp_path / "menu/preview")
    )


async def test_a_commentary_button_names_no_title(tmp_path: Path) -> None:
    db, job = _db(_track(0), _track(1, expected_duration_seconds=197))
    job.metadata_json = {"scan_result": {"titles": _SG_TITLES}}
    preview = _sg(
        ("1", _button("1", 10, "Play Movie", _plays("00001"), 0.545)),
        ("4", _button("4", 11, "U.S. Commentary", _plays("00015"), 0.778)),
    )
    task = _menu_task(tmp_path)
    rows = await make_proposals(db, job, preview, task)  # type: ignore[arg-type]
    got = {r.label: (r.status, r.track_id, r.scan_title, r.role, r.name, r.note) for r in rows}
    assert got == {
        "Play Movie": (MenuProposalStatus.PROPOSED, "trk_0", 0, TrackRole.EXTRA, "Play Movie", None),
        "U.S. Commentary": (
            MenuProposalStatus.INFO, "trk_0", 0, None, None, "an audio track of title 0 (stream 0x1102)"
        ),
    }  # fmt: skip
    # Once the title's name is decided, the commentary's row still says what it plays.
    next(r for r in rows if r.label == "Play Movie").status = MenuProposalStatus.REJECTED
    [row] = await make_proposals(db, job, preview, task)  # type: ignore[arg-type]
    assert row.label == "U.S. Commentary"
    # Without the menu copy's playlists, the commentary is just another button for the title, whose name is decided.
    assert await make_proposals(db, job, preview) == []  # type: ignore[arg-type]


async def test_a_commentary_of_a_title_with_no_track_makes_none(tmp_path: Path) -> None:
    db, job = _db(_track(1))
    job.metadata_json = {"scan_result": {"titles": _SG_TITLES}}
    preview = _sg(("4", _button("4", 11, "U.S. Commentary", _plays("00015"))))
    [row] = await make_proposals(db, job, preview, _menu_task(tmp_path))  # type: ignore[arg-type]
    assert (row.track_id, row.scan_title, row.note) == (None, 0, "an audio track of title 0 (stream 0x1102)")
    assert [t.index for t in db.rows["tracks"]] == [1]


def test_with_audio_versions_leaves_other_buttons_alone() -> None:
    from arm_backend.disc_menus.proposals import Button

    scan = _SG_TITLES + [{"index": 4, "original_title_id": 2}]
    dvd = resolve(Button("1", 1, "Interview", 0.9, {"kind": "plays_title", "title": 2}), scan, {}, frozenset(), {})
    lost = resolve(Button("1", 2, "Gone", 0.9, _plays("00099")), scan, _SG_PLAYLISTS, frozenset(), {})
    movie = resolve(Button("1", 3, "Commentary", 0.9, _plays("00015")), scan, _SG_PLAYLISTS, frozenset(), {})
    out = with_audio_versions([dvd, lost, movie], scan, _SG_PLAYLISTS, {"00015": (0x1102,), "00029": (1, 2, 0x1102)})
    assert [r.audio for r in out] == [(), (), (0x1102,)]
    assert [r.names_title for r in out] == [True, True, False]
    assert out[2].key == "audio:title:0:00015"


async def test_a_movie_s_main_feature_is_confirmed_not_named(tmp_path: Path) -> None:
    db, job = _db(_track(0, expected_duration_seconds=5402), _track(1, expected_duration_seconds=197))
    job.media_type = MediaType.MOVIE
    job.metadata_json = {"scan_result": {"titles": _SG_TITLES}}
    preview = _sg(
        ("1", _button("1", 10, "Play Mouie", _plays("00001"), 0.545)),
        ("3", _button("3", 25, "一", _plays("00001"), 0.852)),
        ("3", _button("3", 26, "中", _plays("00001", 430 * T), 0.174)),
        ("4", _button("4", 11, "U.S. Commentary", _plays("00015"), 0.778)),
        ("4", _button("4", 12, "Trailer", _plays("00016"), 0.42)),
    )
    rows = await make_proposals(db, job, preview, _menu_task(tmp_path))  # type: ignore[arg-type]
    got = {r.label: (r.status, r.track_id, r.role, r.name, r.note) for r in rows}
    assert got == {
        "Play Mouie": (MenuProposalStatus.INFO, "trk_0", TrackRole.MAIN, None, "confirms the main feature"),
        "U.S. Commentary": (
            MenuProposalStatus.INFO, "trk_0", None, None, "an audio track of title 0 (stream 0x1102)"
        ),
        "Trailer": (MenuProposalStatus.PROPOSED, "trk_1", TrackRole.TRAILER, "Trailer", None),
    }  # fmt: skip


def test_main_feature() -> None:
    job = Job(id=JOB, disc_type=DiscType.BLURAY, title="Film", media_type=MediaType.MOVIE)
    movie = _track(0, expected_duration_seconds=5402)
    trailer = _track(1, expected_duration_seconds=197)
    play_all = _track(2, expected_duration_seconds=9000, role=TrackRole.PLAY_ALL)
    menu = Track(id="trk_m", job_id=JOB, kind=TrackKind.DISC_MENU, index=9, status=TrackStatus.DONE, attempts=0)
    assert main_feature(job, [trailer, movie, play_all, menu]) == "trk_0"
    # The title the identity marked main, whatever its length.
    assert main_feature(job, [movie, _track(1, expected_duration_seconds=197, role=TrackRole.MAIN)]) == "trk_1"
    # No length known, or not a movie.
    assert main_feature(job, [_track(0), menu]) is None
    job.media_type = MediaType.TV
    assert main_feature(job, [movie]) is None


# Steins;Gate's trailers (plan 2026-12-10 C4): one playlist of six clips that MakeMKV split into three titles, the
# last under the rip's minimum.
_TRAILERS = {
    "00016": {"items": [{"clip": f"000{c}", "in": 0, "out": 60 * T} for c in range(19, 25)], "marks": []},
}
_SPLIT = [
    {"index": 1, "segment_map": "19,20", "source_playlist": "00016.mpls", "duration_seconds": 120},
    {"index": 2, "segment_map": "21,22,23", "source_playlist": "00016.mpls(1)", "duration_seconds": 180},
    {"index": 3, "segment_map": "24", "source_playlist": "00016.mpls(2)", "duration_seconds": 60},
    {"index": 9, "segment_map": "19", "source_playlist": "00019.m2ts"},
]


def test_split_parts() -> None:
    clips = list(range(19, 25))
    # The longest run, over a title of a clip alone.
    assert split_parts(_SPLIT, "00016", clips) == [(1, 0), (2, 2), (3, 5)]
    # One playlist's titles, never mixed with another's run.
    twin = {"index": 8, "segment_map": "21,22,23", "source_playlist": "00030.mpls"}
    assert split_parts([twin, *_SPLIT], "00099", clips) == [(1, 0), (2, 2), (3, 5)]
    # Of two playlists' titles that cover it, this playlist's, else the first.
    twins = [
        {**t, "index": int(t["index"]) + 10, "source_playlist": str(t["source_playlist"]).replace("00016", "00030")}
        for t in _SPLIT[:3]
    ]
    assert split_parts([*twins, *_SPLIT], "00030", clips) == [(11, 0), (12, 2), (13, 5)]
    assert split_parts([*twins, *_SPLIT], "00099", clips) == [(1, 0), (2, 2), (3, 5)]
    # A gap: not split into titles. One title of it whole: not split.
    assert split_parts(_SPLIT[:2], "00016", clips) == []
    whole = {"index": 4, "segment_map": "19,20,21,22,23,24", "source_playlist": "00031.mpls"}
    assert split_parts([whole, *_SPLIT], "00016", clips) == []
    assert split_parts(_SPLIT, "00016", [19, 20]) == []
    assert split_parts(_SPLIT, "00016", []) == []
    # Titles of a clip alone are no parts: Steins;Gate's "Play Movie" playlist is the movie's title, then clips
    # MakeMKV made titles of alone.
    assert split_parts(_SG_TITLES, "00001", [33, 36, 1, 34]) == []


def test_parts_played() -> None:
    assert parts_played(_TRAILERS, _SPLIT, _plays("00016")) == [1, 2, 3]
    # Partway: the part the play starts in.
    assert parts_played(_TRAILERS, _SPLIT, _plays("00016", 3 * 60 * T + 5)) == [2]
    assert parts_played(_TRAILERS, _SPLIT, _plays("00016", 5 * 60 * T)) == [3]
    assert parts_played(_TRAILERS, _SPLIT, _plays("00016", 99 * 60 * T)) == []
    assert parts_played(_TRAILERS, _SPLIT[:2], _plays("00016")) == []
    assert parts_played(_TRAILERS, _SPLIT, _plays("00099")) == []


async def test_a_split_playlist_links_to_all_its_parts() -> None:
    db, job = _db(_track(1), _track(2))
    job.metadata_json = {"scan_result": {"titles": _SPLIT, "min_length_seconds": 120}}
    preview = {
        **_preview(
            ("4", _button("4", 12, "Trailers", _plays("00016"), 0.42)),
            ("5", _button("5", 2, "Play All", _plays("00016"))),
        ),
        "playlists": _TRAILERS,
    }
    rows = await make_proposals(db, job, preview)  # type: ignore[arg-type]
    # The part under the minimum gets a left-out track, kept whatever its length once ticked.
    [short] = [t for t in db.rows["tracks"] if t.index == 3]
    assert (short.excluded, short.any_length) == (True, True)
    got = {(r.scan_title, r.label): (r.status, r.role, r.name, r.plays, r.note) for r in rows}
    assert got == {
        (1, "Trailers"): (MenuProposalStatus.PROPOSED, TrackRole.TRAILER, "Trailers 1", "00016.mpls, part 1 of 3", None),
        (2, "Trailers"): (MenuProposalStatus.PROPOSED, TrackRole.TRAILER, "Trailers 2", "00016.mpls, part 2 of 3", None),
        (3, "Trailers"): (
            MenuProposalStatus.PROPOSED, TrackRole.TRAILER, "Trailers 3", "00016.mpls, part 3 of 3", "left out of the rip"
        ),
        # A play-all's parts get no name, and no part number on it.
        (1, "Play All"): (
            MenuProposalStatus.INFO, TrackRole.PLAY_ALL, None, "00016.mpls, part 1 of 3",
            "plays the episodes back to back",
        ),
        (2, "Play All"): (
            MenuProposalStatus.INFO, TrackRole.PLAY_ALL, None, "00016.mpls, part 2 of 3",
            "plays the episodes back to back",
        ),
        (3, "Play All"): (
            MenuProposalStatus.INFO, TrackRole.PLAY_ALL, None, "00016.mpls, part 3 of 3",
            "plays the episodes back to back",
        ),
    }  # fmt: skip


async def test_a_menu_that_jumps_into_a_split_playlist() -> None:
    db, job = _db(_track(1), _track(2), _track(3), _track(9))
    job.metadata_json = {"scan_result": {"titles": _SPLIT}}
    preview = {
        **_preview(
            ("5", _button("5", 1, "Trailer 1", _plays("00016"))),
            ("5", _button("5", 2, "Trailer 5", _plays("00016", 4 * 60 * T))),
        ),
        "playlists": _TRAILERS,
    }
    rows = {r.label: (r.scan_title, r.name, r.plays) for r in await make_proposals(db, job, preview)}  # type: ignore[arg-type]
    # The title of the clip it starts in when there is one; else the part it starts in, unnumbered.
    assert rows == {"Trailer 1": (9, "Trailer 1", "00016.mpls"), "Trailer 5": (2, "Trailer 5", "00016.mpls from 4:00")}


async def test_a_movie_s_special_is_proposed_as_an_extra() -> None:
    db, job = _db(_track(7))
    job.media_type = MediaType.MOVIE
    [row] = await make_proposals(db, job, _preview(("1", _button("1", 1, "OVA: Missing Link", _plays("00022")))))  # type: ignore[arg-type]
    assert (row.role, row.name, row.status) == (TrackRole.EXTRA, "OVA: Missing Link", MenuProposalStatus.PROPOSED)
