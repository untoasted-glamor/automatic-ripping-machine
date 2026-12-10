"""The jobs' raw rip folders under /raw, and their removal."""

import asyncio
import logging
import os
import shutil
from collections.abc import Callable, Collection
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

RAW_ROOT = Path("/raw")


async def wipe_raw_dir(job_id: str) -> None:
    """Remove /raw/<job_id>/ and everything in it, best-effort: an entry that
    cannot be removed is skipped and the rest still goes. Logs what happened:
    wiped, already absent, or a warning naming what could not be removed.
    Safe to call repeatedly. Runs in a thread so a large raw dir does not
    block the event loop.
    """
    target = RAW_ROOT / job_id
    failures: list[BaseException] = []

    def _skip(_function: Callable[..., Any], _path: str, exc: BaseException) -> None:
        failures.append(exc)

    await asyncio.to_thread(shutil.rmtree, target, onexc=_skip)
    _log_wipe(job_id, target, failures)


async def clear_raw_dir_keeping(job_id: str, keep: Collection[Path]) -> None:
    """Remove everything in /raw/<job_id>/ but the `keep` paths (files or folders) and the folders that hold them,
    best-effort like `wipe_raw_dir`, which it is when there is nothing to keep. A rip resumed after a crash uses it
    so the titles that already ripped keep their files."""
    if not keep:
        await wipe_raw_dir(job_id)
        return
    target = RAW_ROOT / job_id
    failures: list[BaseException] = []
    await asyncio.to_thread(_prune, target, frozenset(keep), failures)
    _log_wipe(job_id, target, failures, done=f"cleared raw dir, keeping {len(keep)} finished path(s),")


def _prune(folder: Path, keep: frozenset[Path], failures: list[BaseException]) -> None:
    """Remove each entry of `folder` but the kept paths, going into the folders that hold one. Errors are collected
    in `failures`, never raised."""
    try:
        entries = list(folder.iterdir())
    except OSError as exc:
        failures.append(exc)
        return
    for entry in entries:
        if entry in keep:
            continue
        if any(path.is_relative_to(entry) for path in keep):
            _prune(entry, keep, failures)
        else:
            _remove(entry, failures)


def _remove(entry: Path, failures: list[BaseException]) -> None:
    """Remove one file, link or whole folder; errors are collected in `failures`, never raised."""
    if entry.is_dir() and not entry.is_symlink():
        shutil.rmtree(entry, onexc=lambda _function, _path, exc: failures.append(exc))
        return
    try:
        entry.unlink()
    except OSError as exc:
        failures.append(exc)


def _log_wipe(job_id: str, target: Path, failures: list[BaseException], *, done: str = "wiped raw dir") -> None:
    """Log what a best-effort wipe did: `done`, already absent, or what could not be removed."""
    errors = [exc for exc in failures if not isinstance(exc, FileNotFoundError)]
    if errors:
        logger.warning(
            "raw-dir cleanup failed job_id=%s path=%s: %s (%d error(s))", job_id, target, errors[0], len(errors)
        )
    elif _was_absent(target, failures):
        logger.info("raw dir already absent job_id=%s path=%s", job_id, target)
    else:
        logger.info("%s job_id=%s path=%s", done, job_id, target)


def _was_absent(target: Path, failures: list[BaseException]) -> bool:
    """Whether the wipe found no folder at all: rmtree reports the missing root itself as a FileNotFoundError."""
    return any(
        isinstance(exc, FileNotFoundError) and exc.filename is not None and os.fspath(exc.filename) == os.fspath(target)
        for exc in failures
    )
