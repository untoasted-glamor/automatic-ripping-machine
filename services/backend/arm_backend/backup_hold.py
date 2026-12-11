"""Whether a job's disc backup stays after its rip (fork only; owner's rule 2026-12-10).

A disc backed up whole (`/raw/<job_id>/.backup/`) is kept until every title ever ticked has ripped, whatever is
ticked now, so Rip remaining titles needs no disc. The backend decides at rip-complete, for every job; the ripper
deletes only a damaged backup itself (a retry reads the disc again) and logs what the backend left.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Sequence

from arm_backend.raw_backup import delete_backup
from arm_common import Job, TrackStatus
from arm_common.models import Track

logger = logging.getLogger("arm_backend.backup_hold")

# A track in one of these needs nothing from the backup: it has its file, or it can't be ripped (a skipped menu).
_FINISHED = frozenset({TrackStatus.DONE, TrackStatus.SKIPPED})


def was_ever_ticked(track: Track) -> bool:
    """Ticked now, or ticked for an earlier pass: the ripper started it (`attempts`) or it failed."""
    return not track.excluded or track.attempts > 0 or track.status == TrackStatus.FAILED


def backup_holders(tracks: Sequence[Track]) -> list[Track]:
    """The tracks (titles and the disc menu) that keep the backup: ever ticked, and not ripped yet."""
    return [t for t in tracks if t.status not in _FINISHED and was_ever_ticked(t)]


async def settle_backup(job: Job, tracks: Sequence[Track]) -> None:
    """At rip-complete: keep the job's backup while `backup_holders` names a track, else delete it."""
    holders = backup_holders(tracks)
    if holders:
        logger.info(
            "keeping the disc backup of job_id=%s: tracks %s haven't ripped yet",
            job.id,
            sorted(t.index for t in holders),
        )
        return
    try:
        # A Blu-ray backup is tens of GB: off the event loop.
        await asyncio.to_thread(delete_backup, job.id)
    except OSError as exc:
        logger.warning("could not delete the disc backup of job_id=%s: %s", job.id, exc)
