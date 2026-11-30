"""Implementation of the ls command for both local and cloud files.

This module provides functionality similar to GNU ls command but with added
support for cloud storage files through cloudpathlib.
"""

from __future__ import annotations

import asyncio
import os
import sys
import stat
import time
from datetime import datetime
from typing import List, Optional, Tuple
from argparse import Namespace

try:  # Unix-only; absent on Windows, where uid/gid names are not meaningful
    import pwd
    import grp
except ImportError:  # pragma: no cover - platform dependent
    pwd = None
    grp = None

from panpath import PanPath, CloudPath
from panpath.exceptions import NoStatError

from ._common import to_timestamp
from ..utils import PACKAGE


def _get_user_group(st_uid: int, st_gid: int) -> tuple[str, str]:
    """Get user and group names from uid and gid."""
    # For cloud files, these might be None
    if st_uid is None:
        user = "<unknown>"
    elif pwd is None:
        user = str(st_uid)
    else:
        try:
            user = pwd.getpwuid(st_uid).pw_name
        except (KeyError, AttributeError):
            user = str(st_uid)

    if st_gid is None:
        group = "<unknown>"
    elif grp is None:
        group = str(st_gid)
    else:
        try:
            group = grp.getgrgid(st_gid).gr_name
        except (KeyError, AttributeError):
            group = str(st_gid)

    return user, group


def _format_size(size: int, human_readable: bool = False, si: bool = False) -> str:
    """Format file size in human readable format."""
    if not human_readable:
        return str(size)

    base = 1000 if si else 1024
    units = ["", "K", "M", "G", "T", "P", "E", "Z", "Y"]

    for unit in units:
        if size < base:
            if unit and size < 10:
                return f"{size:.1f}{unit}"
            return f"{int(size)}{unit}"
        size /= base

    return f"{int(size)}{units[-1]}"


def _format_mode(mode: Optional[int]) -> str:
    """Convert mode bits to string representation."""
    # For cloud files, infer directory status from path
    if mode is None:
        return "----------"

    perms = "-"
    if stat.S_ISDIR(mode):
        perms = "d"
    elif stat.S_ISLNK(mode):
        perms = "l"

    for who in ("USR", "GRP", "OTH"):
        for what in ("R", "W", "X"):
            if mode & getattr(stat, f"S_I{what}{who}"):
                perms += {"R": "r", "W": "w", "X": "x"}[what]
            else:
                perms += "-"

    return perms


def _format_time(mtime: datetime) -> str:
    """Format modification time."""
    try:
        age = time.time() - mtime.timestamp()
    except (OSError, OverflowError, ValueError):
        # Naive epoch datetimes cannot be converted on some Windows timezones.
        return mtime.strftime("%b %d  %Y")

    if age > 60 * 60 * 24 * 180:  # Older than 6 months
        return mtime.strftime("%b %d  %Y")
    return mtime.strftime("%b %d %H:%M")


def _safe_fromtimestamp(ts: float) -> datetime:
    """Convert POSIX seconds to datetime, falling back for out-of-range values."""
    try:
        return datetime.fromtimestamp(ts)
    except (OSError, OverflowError, ValueError):
        return datetime(1970, 1, 1)


async def _safe_stat(path: PanPath) -> Optional[os.stat_result]:
    """Fetch async stat gracefully on markerless directories."""
    try:
        return await path.a_stat()
    except (OSError, NoStatError):
        return None


async def _format_entry_long(
    path: PanPath,
    human_readable: bool,
    si: bool,
    is_dir: Optional[bool] = None,
    st: Optional[os.stat_result] = None,
) -> str:
    """Format a single entry in long listing format."""
    try:
        if is_dir is None:
            is_dir = await path.a_is_dir()
        if st is None and (not is_dir or not isinstance(path, CloudPath)):
            st = await path.a_stat()

        mode_str = "-" * 10
        nlink = 1
        user = "<unknown>"
        group = "<unknown>"
        size = 0
        # datetime.fromtimestamp(0) raises OSError on some Windows timezones
        # and for out-of-range values; a fixed epoch is safe and equivalent.
        fallback_mtime = datetime(1970, 1, 1)

        if st is not None:
            size = getattr(st, "st_size", 0) or 0
            ts = to_timestamp(getattr(st, "st_mtime", None))
            mtime = _safe_fromtimestamp(ts) if ts is not None else fallback_mtime
        else:
            mtime = fallback_mtime

        if isinstance(path, CloudPath):
            if is_dir:
                mode_str = "d" + "-" * 9
        elif st is not None:
            try:
                mode = getattr(st, "st_mode", None)
                if mode is not None:
                    mode_str = _format_mode(mode)
                    user, group = _get_user_group(
                        getattr(st, "st_uid", None),
                        getattr(st, "st_gid", None),
                    )
            except AttributeError:
                pass

        size_str = _format_size(size, human_readable, si)
        time_str = _format_time(mtime)
        display_name = path.name + "/" if is_dir else path.name

        return (
            f"{mode_str} {nlink:3d} {user:8} {group:8} "
            f"{size_str:>8} {time_str} {display_name}"
        )

    except (OSError, NoStatError) as e:
        print(f"{PACKAGE} ls: cannot access '{path}': {str(e)}", file=sys.stderr)
        return ""


async def _gather_entries(
    path: PanPath,
    need_stat: bool,
    all_flag: bool,
    almost_all: bool,
) -> List[Tuple[PanPath, bool, Optional[os.stat_result]]]:
    """Collect entries with (entry, is_dir, stat_result) using minimal RPCs."""
    items: List[Tuple[PanPath, bool, Optional[os.stat_result]]] = []
    if isinstance(path, CloudPath):
        details_fn = getattr(path.async_client, "list_dir_details", None)
        if details_fn is not None:
            raw_details = await details_fn(str(path))
            for entry_str, is_dir, st in raw_details:
                entry = PanPath(entry_str)
                name = entry.name
                if not all_flag and not almost_all and name.startswith("."):
                    continue
                if name in (".", "..") and almost_all:
                    continue
                items.append((entry, is_dir, st))

            if need_stat:
                missing_idx = [
                    idx
                    for idx, (entry, is_dir, st) in enumerate(items)
                    if st is None and not is_dir
                ]
                if missing_idx:
                    sem = asyncio.Semaphore(16)

                    async def _fetch_st(
                        idx: int,
                    ) -> Tuple[int, Optional[os.stat_result]]:
                        async with sem:
                            return idx, await _safe_stat(items[idx][0])

                    for idx, st in await asyncio.gather(
                        *[_fetch_st(i) for i in missing_idx]
                    ):
                        entry, is_dir, _ = items[idx]
                        items[idx] = (entry, is_dir, st)
            return items

    raw_entries: List[PanPath] = []
    async for entry in path.a_iterdir():
        name = entry.name
        if not all_flag and not almost_all and name.startswith("."):
            continue
        if name in (".", "..") and almost_all:
            continue
        raw_entries.append(entry)

    sem = asyncio.Semaphore(16)

    async def _probe(entry: PanPath) -> Tuple[PanPath, bool, Optional[os.stat_result]]:
        async with sem:
            is_dir = await entry.a_is_dir()
            st = (
                await _safe_stat(entry)
                if need_stat and (not isinstance(entry, CloudPath) or not is_dir)
                else None
            )
            return entry, is_dir, st

    return list(await asyncio.gather(*[_probe(e) for e in raw_entries]))


async def _list_entries(
    path: PanPath,
    all: bool = False,
    almost_all: bool = False,
    long: bool = False,
    human_readable: bool = False,
    si: bool = False,
    reverse: bool = False,
    size_sort: bool = False,
    time_sort: bool = False,
    one_per_line: bool = False,
) -> Tuple[List[str], List[PanPath]]:
    """List directory entries and return (formatted_lines, subdirs)."""
    try:
        exists = await path.a_exists()
        is_dir = await path.a_is_dir()
        if not exists and not (isinstance(path, CloudPath) and is_dir):
            print(
                f"{PACKAGE} ls: cannot access '{path}': No such file or directory",
                file=sys.stderr,
            )
            sys.exit(1)

        if not is_dir and await path.a_is_file():
            if long:
                return [await _format_entry_long(path, human_readable, si)], []
            return [path.name], []

        need_stat = bool(long or size_sort or time_sort)
        entry_items = await _gather_entries(path, need_stat, all, almost_all)

        if size_sort:
            entry_items.sort(
                key=lambda item: (getattr(item[2], "st_size", 0) or 0)
                if item[2] is not None
                else 0,
                reverse=not reverse,
            )
        elif time_sort:
            entry_items.sort(
                key=lambda item: (
                    to_timestamp(getattr(item[2], "st_mtime", None)) or 0.0
                )
                if item[2] is not None
                else 0.0,
                reverse=not reverse,
            )
        else:
            entry_items.sort(key=lambda item: item[0].name, reverse=reverse)

        entries: List[str] = []
        subdirs: List[PanPath] = []
        for entry, entry_is_dir, st in entry_items:
            if entry_is_dir and not entry.name.startswith("."):
                subdirs.append(entry)
            if long:
                formatted = await _format_entry_long(
                    entry,
                    human_readable,
                    si,
                    is_dir=entry_is_dir,
                    st=st,
                )
                if formatted:
                    entries.append(formatted)
            else:
                entries.append(entry.name + "/" if entry_is_dir else entry.name)

        return entries, subdirs

    except (OSError, NoStatError) as e:
        print(f"{PACKAGE} ls: cannot access '{path}': {str(e)}", file=sys.stderr)
        sys.exit(1)
        return [], []


async def run(args: Namespace) -> None:
    """Execute the ls command with given arguments."""
    paths = [PanPath(".")] if not args.file else [PanPath(f) for f in args.file]

    for i, path in enumerate(paths):
        if len(paths) > 1:
            if i > 0:
                print()
            print(f"{path}:")

        try:
            path = PanPath(path)
            entries, subdirs = await _list_entries(
                path,
                all=args.all,
                almost_all=args.almost_all,
                long=args.l,
                human_readable=args.human_readable,
                si=args.si,
                reverse=args.reverse or False,
                size_sort=args.S,
                time_sort=args.t,
                one_per_line=args.one,
            )
            is_dir = await path.a_is_dir()
            if args.recursive and is_dir:
                print(f"{path}:")

            if args.one:
                for entry in entries:
                    print(entry)
            else:
                print("\n".join(entries))

            if args.recursive and is_dir:
                for entry in subdirs:
                    print()
                    recurse_args = Namespace(**vars(args))
                    recurse_args.file = [str(entry)]
                    await run(recurse_args)

        except (OSError, NoStatError) as e:
            print(f"{PACKAGE} ls: cannot access '{path}': {str(e)}", file=sys.stderr)
            sys.exit(1)
