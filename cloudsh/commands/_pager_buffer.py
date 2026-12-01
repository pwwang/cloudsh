"""Bounded-memory line buffering shared by the less and more pagers.

The pagers need random access to every line (search, jumps, status), but
materialising a whole object as a ``list`` of bytes costs the object's size in
RAM.  :class:`LineBuffer` instead spools the bytes to a
``SpooledTemporaryFile`` (kept in memory up to 8 MiB, then on disk) and stores
only one byte offset per line, so memory stays near one read chunk plus the
offset table regardless of the object size.
"""

from __future__ import annotations

import inspect
import tempfile
from array import array
from typing import Any, Callable, Optional

_SPOOL_MAX_SIZE = 8 * 1024 * 1024
_DEFAULT_CHUNK_SIZE = 1024 * 1024


class LineBuffer:
    """Random-access, line-oriented view over buffered bytes."""

    def __init__(self) -> None:
        self._spool = tempfile.SpooledTemporaryFile(
            max_size=_SPOOL_MAX_SIZE, mode="w+b"
        )
        self._offsets = array("Q")

    def __len__(self) -> int:
        return len(self._offsets)

    def __getitem__(self, index: int) -> bytes:
        """Return line ``index`` including its trailing newline, if any."""
        offset = self._offsets[index]
        self._spool.seek(offset)
        return self._spool.readline()

    def close(self) -> None:
        """Close (and delete) the underlying spool. Safe to call twice."""
        spool = getattr(self, "_spool", None)
        if spool is not None:
            self._spool = None
            spool.close()

    def __enter__(self) -> "LineBuffer":
        return self

    def __exit__(self, *exc_info: Any) -> None:
        self.close()

    def __del__(self) -> None:
        try:
            self.close()
        except Exception:
            pass


def _is_blank(piece: bytes) -> bool:
    return not piece.strip()


async def build_line_buffer(
    fh: Any,
    *,
    chunk_size: int = _DEFAULT_CHUNK_SIZE,
    squeeze: bool = False,
    transform: Optional[Callable[[bytes], bytes]] = None,
) -> LineBuffer:
    """Stream ``fh`` into a :class:`LineBuffer`.

    Args:
        fh: Sync or async file handle opened in binary mode.
        chunk_size: Number of bytes requested per read.
        squeeze: Collapse runs of blank lines (a blank line whose previously
            emitted line was also blank is dropped).
        transform: Optional per-line bytes transform applied before the
            squeeze rule and before the line is stored.

    Returns:
        The populated buffer.  Peak Python memory is about one chunk plus the
        offset table, independent of the object size.
    """
    buf = LineBuffer()
    spool = buf._spool
    offsets = buf._offsets

    write_pos = 0
    line_start = 0
    line_blank = True
    prev_blank = False
    pending = bytearray() if transform is not None else None

    def finish_line(is_blank: bool) -> None:
        nonlocal line_start, write_pos, prev_blank
        if squeeze and prev_blank and is_blank:
            # Drop the line just written; nothing after it is in the spool yet.
            spool.seek(line_start)
            spool.truncate(line_start)
            write_pos = line_start
            return
        offsets.append(line_start)
        prev_blank = is_blank
        line_start = write_pos

    try:
        while True:
            chunk = fh.read(chunk_size)
            if inspect.isawaitable(chunk):
                chunk = await chunk
            if not chunk:
                break

            start = 0
            while start < len(chunk):
                newline = chunk.find(b"\n", start)
                if newline < 0:
                    piece = chunk[start:]
                    if pending is None:
                        spool.write(piece)
                        write_pos += len(piece)
                        line_blank = line_blank and _is_blank(piece)
                    else:
                        pending += piece
                    break

                piece = chunk[start : newline + 1]
                if pending is None:
                    spool.write(piece)
                    write_pos += len(piece)
                    line_blank = line_blank and _is_blank(piece)
                else:
                    pending += piece
                    line = transform(bytes(pending))
                    pending.clear()
                    spool.write(line)
                    write_pos += len(line)
                    line_blank = _is_blank(line)
                finish_line(line_blank)
                line_blank = True
                start = newline + 1

        if pending is not None:
            if pending:
                line = transform(bytes(pending))
                spool.write(line)
                write_pos += len(line)
                finish_line(_is_blank(line))
        elif write_pos > line_start:
            # Final line without a trailing newline.
            finish_line(line_blank)
    except BaseException:
        # Ctrl-C or a backend error mid-read: drop the spool before re-raising.
        buf.close()
        raise

    return buf
