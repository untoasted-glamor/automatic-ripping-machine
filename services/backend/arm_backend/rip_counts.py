"""How many of a job's titles ripped, for the messages, notifications and progress line (fork only).

The counts cover the whole job, not only the last pass: a title counts once it was ever ticked (the rule that keeps
the disc backup, `backup_hold.was_ever_ticked`) or has its file, whatever is ticked now. A retry with one title
ticked on a disc with five ripped then reads "5 of 6", not "0 of 1". A title never ticked and never ripped is
skipped, not missing.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from arm_backend.backup_hold import was_ever_ticked
from arm_common import TrackStatus
from arm_common.models import Track
from arm_common.tracks import titles


@dataclass(frozen=True)
class RipCounts:
    """A job's title counts: `done` and `failed` of `total` counted titles, plus the `skipped` ones."""

    done: int
    failed: int
    total: int
    skipped: int

    def as_event_payload(self) -> dict[str, int]:
        """The `tracks_*` fields of a `rip.*` event."""
        return {
            "tracks_done": self.done,
            "tracks_failed": self.failed,
            "tracks_total": self.total,
            "tracks_skipped": self.skipped,
        }


def counts_toward_rip(track: Track) -> bool:
    """True when the title is part of the job's rip: ever ticked, or ripped."""
    return was_ever_ticked(track) or track.status == TrackStatus.DONE


def counted_titles(tracks: Iterable[Track]) -> list[Track]:
    """The job's titles that count toward its rip, in their order."""
    return [t for t in titles(tracks) if counts_toward_rip(t)]


def count_rip(tracks: Iterable[Track]) -> RipCounts:
    """Count one job's `tracks` (the disc menu is left out)."""
    all_titles = titles(tracks)
    counted = [t for t in all_titles if counts_toward_rip(t)]
    return RipCounts(
        done=sum(1 for t in counted if t.status == TrackStatus.DONE),
        failed=sum(1 for t in counted if t.status == TrackStatus.FAILED),
        total=len(counted),
        skipped=len(all_titles) - len(counted),
    )
