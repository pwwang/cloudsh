"""Implementation of GNU mv command for both local and cloud files."""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING
from panpath import CloudPath, LocalPath, PanPath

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


async def _move_path(
    src: PanPath, dst: PanPath, args: Namespace, dst_exists: bool | None = None
) -> None:
    """Move a single file or directory."""
    update_how = getattr(args, "update", "all")
    if update_how not in ["all", "older", "none"]:
        print(
            f"{PACKAGE} mv: invalid update option '{update_how}', "
            "must be 'all', 'older', or 'none'",
            file=sys.stderr,
        )
        sys.exit(1)

    if update_how == "none":
        return

    async def _mv(s: PanPath, d: PanPath) -> None:
        if await d.a_is_dir():
            d = d / s.name

        if isinstance(s, LocalPath) and not isinstance(d, LocalPath):
            if await s.a_is_dir():
                await d.a_mkdir(parents=True, exist_ok=True)
                async for item in s.a_iterdir():
                    dest_item = d / item.name
                    await _mv(item, dest_item)
                await s.a_rmtree()
            else:
                await d.a_write_bytes(await s.a_read_bytes())
                await s.a_unlink()
        elif (
            isinstance(s, CloudPath)
            and isinstance(d, CloudPath)
            and not CloudPath._is_cross_storage_op(str(s), str(d))
            and await s.a_is_dir()
        ):
            # panpath's a_rename walks a cloud directory one object at a time.
            # On panpath >= 0.4.14 copytree and rmtree paginate listings and
            # delete with bounded concurrency, and rewriteTo copies server-side.
            # The fallback keeps older panpath versions working.
            try:
                await s.a_copytree(d)
                await s.a_rmtree()
            except (NotImplementedError, AttributeError):
                # Older panpath lacks copytree/rmtree on this backend.
                await s.a_rename(d)
        else:
            await s.a_rename(d)

        if args.verbose:
            print(f"renamed '{s}' -> '{d}'")

    try:
        exists = dst_exists if dst_exists is not None else await path_exists(dst)
        if update_how == "all" or not exists:
            await _mv(src, dst)
        else:
            src_mtime = to_timestamp((await src.a_stat()).st_mtime) or 0.0
            dst_mtime = to_timestamp((await dst.a_stat()).st_mtime) or 0.0
            if src_mtime > dst_mtime:
                await _mv(src, dst)

    except Exception as e:
        print(
            f"{PACKAGE} mv: cannot move '{src}' to '{dst}': {str(e)}", file=sys.stderr
        )
        sys.exit(1)


async def run(args: Namespace) -> None:
    """Execute the mv command."""
    if args.u:
        args.update = "older"

    args.update = args.update or "all"
    sources, destination = resolve_sources_and_dest(args, "mv", strip_sources=True)
    dst_path = PanPath(destination)

    dst_exists, dst_is_dir = await path_info(dst_path)
    if args.target_directory and not dst_exists:
        await dst_path.a_mkdir(parents=True)
        dst_exists, dst_is_dir = True, True
    if len(sources) > 1 and not (args.target_directory or dst_is_dir):
        print(
            f"{PACKAGE} mv: target '{destination}' is not a directory", file=sys.stderr
        )
        sys.exit(1)

    for src in sources:
        src_path = PanPath(src)
        if not await path_exists(src_path):
            print(
                f"{PACKAGE} mv: cannot stat '{src}': No such file or directory",
                file=sys.stderr,
            )
            sys.exit(1)

        if dst_is_dir and not args.no_target_directory:
            dst = dst_path / src_path.name
            dst_exists = None
        else:
            dst = dst_path

        dst_present = (
            dst_exists if dst_exists is not None else await path_exists(dst)
        )
        if dst_present and not args.force:
            if args.no_clobber or (
                args.interactive and not _prompt_overwrite(str(dst))
            ):
                print(f"{PACKAGE} mv: not replacing '{dst}'", file=sys.stderr)
                continue

        await _move_path(src_path, dst, args, dst_exists=dst_exists)
