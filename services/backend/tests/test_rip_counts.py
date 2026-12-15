"""A job's rip counts cover the whole job: every title ever ticked or ripped, not only the last pass (bug bash
item 8, 2026-12-14). A title never ticked and never ripped is skipped; the disc menu is in no count."""

from __future__ import annotations

import os

os.environ.setdefault("DATABASE_URL", "postgresql://x:x@localhost/x")
os.environ.setdefault("ARM_SERVICE_TOKEN", "tok-service")

import pytest  # noqa: E402

from arm_backend.rip_counts import RipCounts, count_rip, counted_titles, counts_toward_rip  # noqa: E402
from arm_common import TrackStatus  # noqa: E402
from arm_common.models import Track  # noqa: E402
from tests.test_choose_titles import _menu, _title  # noqa: E402

_Q, _D, _F = TrackStatus.QUEUED, TrackStatus.DONE, TrackStatus.FAILED


def _t(index: int, status: TrackStatus, *, excluded: bool = False, attempts: int = 0) -> Track:
    track = _title(index, status=status, excluded=excluded)
    track.attempts = attempts
    return track


@pytest.mark.parametrize(
    ("status", "excluded", "attempts", "counts"),
    [
        (_Q, False, 0, True),
        (_Q, True, 1, True),
        (_F, True, 0, True),
        (_D, True, 0, True),
        (_Q, True, 0, False),
    ],
    ids=["ticked-now", "started-then-unticked", "failed-then-unticked", "ripped-then-unticked", "never-ticked"],
)
def test_counts_toward_rip(status: TrackStatus, excluded: bool, attempts: int, counts: bool) -> None:
    assert counts_toward_rip(_t(1, status, excluded=excluded, attempts=attempts)) is counts


def test_counted_titles_leave_out_the_menu_and_never_ticked_titles() -> None:
    kept, ripped_unticked = _t(0, _Q), _t(1, _D, excluded=True)
    tracks = [_menu(), kept, ripped_unticked, _t(2, _Q, excluded=True)]
    assert counted_titles(tracks) == [kept, ripped_unticked]


def test_count_rip_covers_the_whole_job() -> None:
    """Five ripped (two of them unticked now), one failed before it was unticked, one queued, one never ticked."""
    tracks = [
        *(_t(i, _D) for i in range(3)),
        _t(3, _D, excluded=True, attempts=1),
        _t(4, _D, excluded=True),
        _t(5, _F, excluded=True, attempts=1),
        _t(6, _Q),
        _t(7, _Q, excluded=True),
        _menu(),
    ]
    assert count_rip(tracks) == RipCounts(done=5, failed=1, total=7, skipped=1)


def test_count_rip_of_no_tracks() -> None:
    assert count_rip([]) == RipCounts(done=0, failed=0, total=0, skipped=0)


def test_as_event_payload() -> None:
    assert RipCounts(done=5, failed=1, total=7, skipped=1).as_event_payload() == {
        "tracks_done": 5,
        "tracks_failed": 1,
        "tracks_total": 7,
        "tracks_skipped": 1,
    }
