"""Implementation of GNU cp command for both local and cloud files."""

from __future__ import annotations

import asyncio
import os
import shutil
import sys
from typing import TYPE_CHECKING
from panpath import PanPath, CloudPath
from panpath.exceptions import NoStatError

from ._common import path_exists, path_info, resolve_sources_and_dest, to_timestamp
from ..utils import PACKAGE

if TYPE_CHECKING:
    from argx import Namespace


def _prompt_overwrite(path: str) -> bool:
    """Ask user whether to overwrite an existing file."""
    while True:
        response = input(f"overwrite '{path}'? ").lower()
        if response in ["y", "yes"]:
            return True
        if response in ["n", "no"]:
            return False


async def _preserve_attrs(src: PanPath, dst: PanPath) -> None:
    """Best-effort attribute preservation for -p/--preserve."""
    if isinstance(dst, CloudPath):
        return
    if not isinstance(src, CloudPath):
        shutil.copystat(str(src), str(dst))
        return
    try:
        st = await src.a_stat()
    except (OSError, NoStatError):
        return
    atime = to_timestamp(getattr(st, "st_atime", None))
    mtime = to_timestamp(getattr(st, "st_mtime", None))
    if mtime is not None:
        os.utime(str(dst), (atime if atime is not None else mtime, mtime))


async def _copy_path(
    src: PanPath,
    dst: PanPath,
    args: Namespace,
    sem: asyncio.Semaphore | None = None,
) -> None:
    """Copy a single file or directory."""
    try:
        if not await path_exists(dst.parent):
            print(
                f"{PACKAGE} cp: cannot create '{dst}': No such file or directory",
                file=sys.stderr,
            )
            sys.exit(1)

        # Probe dst and src once each: the old code asked a_is_dir(dst),
        # path_exists(dst), a_is_dir(dst) again, and a_is_dir(src) twice.
        dst_exists, dst_is_dir = await path_info(dst)
        if dst_is_dir:
            dst = dst / src.name
            dst_exists, dst_is_dir = await path_info(dst)
        src_is_dir = await src.a_is_dir()

        if dst_exists:
            if args.no_clobber and not args.force:
                return
            if not args.force and args.interactive and not _prompt_overwrite(str(dst)):
                return

            if dst_is_dir and not src_is_dir:
                print(
                    f"{PACKAGE} cp: cannot overwrite directory '{dst}' "
                    "with non-directory",
                    file=sys.stderr,
                )
                sys.exit(1)

        if src_is_dir:
            if not args.recursive:
                print(
                    f"{PACKAGE} cp: -r not specified; omitting directory '{src}'",
                    file=sys.stderr,
                )
                sys.exit(1)

            same_cloud = (
                isinstance(src, CloudPath)
                and isinstance(dst, CloudPath)
                and not CloudPath._is_cross_storage_op(str(src), str(dst))
            )
            if (
                same_cloud
                and not args.interactive
                and not args.no_clobber
                and not args.verbose
                and not args.preserve
            ):
                try:
                    await src.a_copytree(dst)
                    return
                except FileNotFoundError:
                    # Older panpath versions lack markerless copytree support
                    pass

            await dst.a_mkdir(parents=True, exist_ok=True)
            if args.verbose:
                print(f"created directory '{dst}'")

            items = [item async for item in src.a_iterdir()]
            if args.interactive:
                for item in items:
                    await _copy_path(item, dst / item.name, args)
            else:
                limiter = sem or asyncio.Semaphore(16)

                async def _worker(item: PanPath) -> None:
                    async with limiter:
                        await _copy_path(item, dst / item.name, args, limiter)

                await asyncio.gather(*[_worker(item) for item in items])
        else:
            if args.verbose:
                print(f"'{src}' -> '{dst}'")

            await src.a_copy(dst)
            if args.preserve:
                await _preserve_attrs(src, dst)

    except (OSError, IOError, NoStatError) as e:
        print(
            f"{PACKAGE} cp: cannot copy '{src}' to '{dst}': {str(e)}", file=sys.stderr
        )
        sys.exit(1)


async def run(args: Namespace) -> None:
    """Execute the cp command."""
    sources, dest_str = resolve_sources_and_dest(args, "cp")
    destination = PanPath(dest_str)

    # One metadata probe instead of path_exists() + a_is_dir().
    dest_exists, dest_is_dir = await path_info(destination)
    if args.target_directory and not dest_exists:
        await destination.a_mkdir(parents=True)
        dest_exists, dest_is_dir = True, True
    if len(sources) > 1 and not (args.target_directory or dest_is_dir):
        print(
            f"{PACKAGE} cp: target must be a directory when copying multiple files",
            file=sys.stderr,
        )
        sys.exit(1)

    if args.parents and not dest_is_dir:
        print(
            f"{PACKAGE} cp: with --parents, destination must be a directory",
            file=sys.stderr,
        )
        sys.exit(1)

    for src in sources:
        src_path = PanPath(src.rstrip("/"))
        if (
            isinstance(src_path, CloudPath)
            and isinstance(destination, CloudPath)
            and args.parents
        ):
            print(
                f"{PACKAGE} cp: cannot preserve directory structure when copying "
                "between cloud paths",
                file=sys.stderr,
            )
            sys.exit(1)

        if (
            not args.target_directory
            and len(sources) == 1
            and not args.no_target_directory
        ):
            if dest_is_dir:
                if args.parents:
                    dst_path = destination / str(src_path).lstrip("/")
                else:
                    dst_path = destination / src_path.name
            else:
                dst_path = destination
        else:
            if args.parents:
                dst_path = destination / str(src_path).lstrip("/")
            else:
                dst_path = destination / src_path.name

        await _copy_path(src_path, dst_path, args)
