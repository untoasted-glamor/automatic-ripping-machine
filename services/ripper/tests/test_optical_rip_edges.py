"""The edge paths of the DVD/BD rip (`optical_rip`): nothing kept, no stored scan, a title the scan doesn't list,
every title too short, a backup MakeMKV says failed its hash check, and a source or remux that breaks. The main paths
are in `test_rip_dispatcher.py` and `test_disc_menu_rip.py`."""

from __future__ import annotations

import dataclasses
from typing import Any

import pytest

import arm_ripper.menus.extract as menu_extract
import arm_ripper.rip.optical_rip as optical_rip_module
from arm_common.enums import TrackStatus
from arm_ripper.rip.optical_rip import NO_SCAN_TO_REMUX_BY, SELECTION_BACKUP_DIRNAME, _MenuRun
from arm_ripper.scan.makemkv import ScanError

from tests.test_disc_menu_rip import _DONE, _fake_extract, _Sink
from tests.test_rip_dispatcher import (  # noqa: F401 - _plenty_of_space is an autouse fixture
    _GB,
    _bd_job,
    _exclude,
    _install_sources,
    _plenty_of_space,
    _results,
    _rip_start_tracks,
    _rip_tracks,
    _scan,
    _set_free_space,
    _track,
)


def _every_title_left_out(tracks: list[Any]) -> list[Any]:
    return _exclude(tracks, *(t.index for t in tracks))


async def test_a_menu_is_finished_once() -> None:
    sink = _Sink()
    run = _MenuRun(sink)

    await run.finish(_DONE)
    await run.finish(menu_extract.failed("a second outcome"))

    assert sink.events == ["start", "finish"] and sink.outcome == _DONE


async def test_a_rip_with_every_title_left_out_reads_nothing(monkeypatch, tmp_path):
    fake, scan = await _bd_job(monkeypatch, tmp_path)
    tracks = _every_title_left_out(_rip_start_tracks(scan))

    reports, started = await _rip_tracks(tracks, tmp_path / "job", scan_titles=scan.titles)

    assert started == [] and all(r == [] for r in reports.values())
    assert fake.invocations == []


async def test_a_remux_with_no_stored_scan_fails_the_menu_and_leaves_settled_titles_alone(monkeypatch, tmp_path):
    fake, scan = await _bd_job(monkeypatch, tmp_path)
    tracks = _rip_start_tracks(scan)
    settled = tracks[0].id
    sink = _Sink()

    reports, started = await _rip_tracks(tracks, tmp_path / "job", drive_free=True, skip_track_ids={settled}, menu=sink)

    assert reports[settled] == [] and settled not in started
    assert sink.outcome == menu_extract.failed(NO_SCAN_TO_REMUX_BY)
    assert fake.invocations == []


async def test_a_parked_rip_with_nothing_kept_and_no_room_rips_nothing(monkeypatch, tmp_path):
    fake, scan = await _bd_job(monkeypatch, tmp_path)
    _set_free_space(monkeypatch, 1 * _GB)
    tracks = _every_title_left_out(_rip_start_tracks(scan))

    reports, started = await _rip_tracks(tracks, tmp_path / "job", scan_titles=scan.titles, park_after_backup=True)

    assert started == [] and all(r == [] for r in reports.values())
    assert fake.drive_reads == []


async def test_a_parked_rip_with_nothing_kept_still_backs_the_disc_up(monkeypatch, tmp_path):
    fake, scan = await _bd_job(monkeypatch, tmp_path)
    tracks = _every_title_left_out(_rip_start_tracks(scan))
    out = tmp_path / "job"

    reports, started = await _rip_tracks(tracks, out, scan_titles=scan.titles, park_after_backup=True)

    assert started == [] and all(r == [] for r in reports.values())
    assert [inv.command for inv in fake.drive_reads] == ["backup"]
    assert (out / SELECTION_BACKUP_DIRNAME / ".complete").is_file()


async def test_a_parked_rip_with_no_scan_and_nothing_kept_reads_nothing(monkeypatch, tmp_path):
    fake, scan = await _bd_job(monkeypatch, tmp_path)
    tracks = _every_title_left_out(_rip_start_tracks(scan))

    reports, started = await _rip_tracks(tracks, tmp_path / "job", park_after_backup=True)

    assert started == [] and all(r == [] for r in reports.values())
    assert fake.invocations == []


async def test_an_image_with_no_scan_and_only_its_menu_kept_copies_the_menu(monkeypatch, tmp_path):
    fake, iso = _install_sources(monkeypatch, tmp_path, "dvd-iso")
    scan = await _scan(monkeypatch, iso)
    fake.invocations.clear()
    calls = _fake_extract(monkeypatch, fake)
    sink = _Sink()
    tracks = _every_title_left_out(_rip_start_tracks(scan))

    reports, started = await _rip_tracks(tracks, tmp_path / "job", disc_type=scan.disc_type, device=iso, menu=sink)

    assert started == [] and all(r == [] for r in reports.values())
    assert len(calls) == 1 and sink.outcome == _DONE


async def test_a_kept_title_the_scan_doesnt_list_fails(monkeypatch, tmp_path):
    fake, scan = await _bd_job(monkeypatch, tmp_path)
    tracks = [*_exclude(_rip_start_tracks(scan), 7), _track(99)]

    reports, _ = await _rip_tracks(tracks, tmp_path / "job", scan_titles=scan.titles)

    results = _results(reports)
    assert results["trk_99"].error == "title 99 is not in the disc scan"
    assert all(r.ok for track_id, r in results.items() if track_id != "trk_99")


async def test_kept_titles_all_below_the_minimum_fail_with_no_backup(monkeypatch, tmp_path):
    fake, scan = await _bd_job(monkeypatch, tmp_path)
    tracks = _rip_start_tracks(scan)

    reports, _ = await _rip_tracks(
        tracks, tmp_path / "job", scan_titles=scan.titles, backup_full_selections=True, min_length_seconds=10**6
    )

    results = _results(reports)
    assert len(results) == len(tracks)
    assert all("below minlength" in (r.error or "") for r in results.values())
    assert fake.invocations == []


async def test_a_backup_that_failed_its_hash_check_fails_the_menu(monkeypatch, tmp_path):
    fake, scan = await _bd_job(monkeypatch, tmp_path)
    real_backup = optical_rip_module.rip_backup

    async def hash_failing(*args: Any, **kwargs: Any) -> Any:
        return dataclasses.replace(await real_backup(*args, **kwargs), hash_failures=1)

    monkeypatch.setattr(optical_rip_module, "rip_backup", hash_failing)
    calls = _fake_extract(monkeypatch, fake)
    sink = _Sink()
    out = tmp_path / "job"

    await _rip_tracks(_exclude(_rip_start_tracks(scan), 7), out, scan_titles=scan.titles, menu=sink)

    assert calls == []
    assert sink.outcome.status == TrackStatus.FAILED
    assert "1 files failed its hash check" in (sink.outcome.error or "")
    assert not (out / SELECTION_BACKUP_DIRNAME).exists()


async def test_a_backup_whose_titles_cant_be_listed_fails_them(monkeypatch, tmp_path):
    fake, scan = await _bd_job(monkeypatch, tmp_path)

    async def unlistable(*_args: Any, **_kwargs: Any) -> Any:
        raise ScanError("no titles")

    monkeypatch.setattr(optical_rip_module, "list_source_titles", unlistable)
    tracks = _exclude(_rip_start_tracks(scan), 7)

    reports, _ = await _rip_tracks(tracks, tmp_path / "job", scan_titles=scan.titles)

    results = _results(reports)
    assert len(results) == len(tracks) - 1
    assert all(r.error == "could not list the titles of the backup: no titles" for r in results.values())


async def test_a_remux_that_breaks_clears_its_scratch_and_raises(monkeypatch, tmp_path):
    fake, scan = await _bd_job(monkeypatch, tmp_path)

    async def broken(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("PATCH gave up")

    monkeypatch.setattr(optical_rip_module, "remux_title", broken)
    out = tmp_path / "job"

    with pytest.raises(RuntimeError, match="PATCH gave up"):
        await _rip_tracks(_exclude(_rip_start_tracks(scan), 7), out, scan_titles=scan.titles)

    assert not (out / optical_rip_module.REMUX_DIRNAME).exists()
