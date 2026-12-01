"""Shared helpers for cloudsh file and directory commands."""

from __future__ import annotations

from datetime import datetime
import sys
from typing import TYPE_CHECKING, List, Optional, Tuple

from panpath import CloudPath, PanPath

from ..utils import PACKAGE

if TYPE_CHECKING:
    from argx import Namespace


async def path_exists(path: PanPath) -> bool:
    """Return True if path exists or is a markerless cloud directory."""
    if isinstance(path, CloudPath):
        exists, _ = await path_info(path)
        return exists
    return await path.a_exists()


async def path_info(path: PanPath) -> Tuple[bool, bool]:
    """Return ``(exists, is_dir)`` for ``path`` with as few cloud probes as possible.

    panpath backends can answer both questions from one capped prefix listing
    through ``a_path_info``; use it when available. Older panpath releases lack
    it, so the fallback below probes ``is_dir`` first and treats a markerless
    cloud directory as existing.
    """
    probe = getattr(path, "a_path_info", None)
    if probe is not None:
        return await probe()
    if isinstance(path, CloudPath):
        is_dir = await path.a_is_dir()
        if is_dir:
            return True, True
        return await path.a_exists(), False
    exists = await path.a_exists()
    return exists, exists and await path.a_is_dir()


def to_timestamp(value: object) -> Optional[float]:
    """Normalize float/int or datetime stat timestamps to POSIX seconds."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.timestamp()
    if isinstance(value, (int, float)):
        return float(value)
    return None


def resolve_sources_and_dest(
    args: Namespace,
    command: str,
    *,
    strip_sources: bool = False,
) -> Tuple[List[str], str]:
    """Resolve SOURCE(s) and destination honoring optional DEST with -t."""

    def _norm(items: List[str]) -> List[str]:
        if strip_sources:
            return [item.rstrip("/") for item in items]
        return list(items)

    if args.target_directory:
        return _norm(args.SOURCE), args.target_directory.rstrip("/")
    if getattr(args, "DEST", None) is not None:
        return _norm(args.SOURCE), args.DEST.rstrip("/")
    if len(args.SOURCE) < 2:
        operand = args.SOURCE[0] if args.SOURCE else ""
        msg = (
            f"{PACKAGE} {command}: missing destination file operand "
            f"after '{operand}'"
            if operand
            else f"{PACKAGE} {command}: missing file operand"
        )
        print(msg, file=sys.stderr)
        sys.exit(1)
    return _norm(args.SOURCE[:-1]), args.SOURCE[-1].rstrip("/")
