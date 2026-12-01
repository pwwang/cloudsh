"""Tests for the shared pager line buffer."""

import tracemalloc
from io import BytesIO

import pytest

from cloudsh.commands._pager_buffer import build_line_buffer


class AsyncBytesIO:
    """Minimal async file handle over an in-memory byte string."""

    def __init__(self, data: bytes):
        self._data = data
        self._pos = 0

    async def read(self, n: int = -1) -> bytes:
        if n is None or n < 0:
            chunk = self._data[self._pos :]
        else:
            chunk = self._data[self._pos : self._pos + n]
        self._pos += len(chunk)
        return chunk


def reference_lines(content: bytes, squeeze: bool = False) -> list:
    """Line list exactly as the pre-buffer pagers built it."""
    if not content:
        return []
    parts = content.split(b"\n")
    lines = [part + b"\n" for part in parts[:-1]]
    if not content.endswith(b"\n"):
        lines.append(parts[-1])
    if squeeze:
        squeezed = []
        prev_empty = False
        for line in lines:
            is_empty = line.strip() == b""
            if is_empty and prev_empty:
                continue
            squeezed.append(line)
            prev_empty = is_empty
        lines = squeezed
    return lines


def buffer_lines(buf) -> list:
    return [buf[i] for i in range(len(buf))]


CONTENT_CASES = {
    "trailing_newline": b"alpha\nbeta\ngamma\n",
    "no_trailing_newline": b"alpha\nbeta\ngamma",
    "empty": b"",
    "single_blank_line": b"\n",
    "crlf": b"alpha\r\nbeta\r\n\r\n",
    "long_line": b"x" * 40 + b"\n" + b"y" * 40,
}

SQUEEZE_CASES = {
    "blank_runs": b"a\n\n\n\nb\n\n\nc\n",
    "leading_blanks": b"\n\na\n",
    "all_blank": b"\n\n\n",
    "spaces_and_tabs": b"a\n  \n\t\n\nb\n",
    "unterminated_blank_tail": b"a\n\n\n",
    "crlf": b"a\r\n\r\n\r\nb\r\n",
}


@pytest.mark.parametrize("name", sorted(CONTENT_CASES))
async def test_line_splitting_matches_reference(name):
    data = CONTENT_CASES[name]
    buf = await build_line_buffer(AsyncBytesIO(data))
    try:
        assert buffer_lines(buf) == reference_lines(data)
    finally:
        buf.close()


@pytest.mark.parametrize("chunk_size", [1, 16, 1024])
@pytest.mark.parametrize("name", sorted(CONTENT_CASES))
async def test_chunked_reads_match_reference(name, chunk_size):
    data = CONTENT_CASES[name]
    buf = await build_line_buffer(AsyncBytesIO(data), chunk_size=chunk_size)
    try:
        assert buffer_lines(buf) == reference_lines(data)
    finally:
        buf.close()


@pytest.mark.parametrize("chunk_size", [16, 1024])
@pytest.mark.parametrize("name", sorted(SQUEEZE_CASES))
async def test_squeeze_matches_reference(name, chunk_size):
    data = SQUEEZE_CASES[name]
    buf = await build_line_buffer(
        AsyncBytesIO(data), chunk_size=chunk_size, squeeze=True
    )
    try:
        assert buffer_lines(buf) == reference_lines(data, squeeze=True)
    finally:
        buf.close()


async def test_sync_handle_supported():
    """more may pass a plain (non-async) file object."""
    data = b"one\ntwo\nthree"
    buf = await build_line_buffer(BytesIO(data), chunk_size=3)
    try:
        assert buffer_lines(buf) == reference_lines(data)
    finally:
        buf.close()


async def test_context_manager_and_repeated_close():
    buf = await build_line_buffer(AsyncBytesIO(b"a\nb\n"))
    with buf as entered:
        assert entered is buf
        assert len(buf) == 2
    buf.close()  # repeated close must be safe


def _write_64mb_file(path) -> None:
    line = b"x" * 1023 + b"\n"
    block = line * 1024  # 1 MiB
    try:
        with open(path, "wb") as fh:
            for _ in range(64):
                fh.write(block)
    except OSError as exc:  # pragma: no cover - platform dependent
        pytest.skip(f"cannot create 64 MB temp file: {exc}")


async def test_memory_peak_stays_bounded(tmp_path):
    path = tmp_path / "big.log"
    _write_64mb_file(path)
    size = path.stat().st_size

    tracemalloc.start()
    try:
        with open(path, "rb") as fh:
            buf = await build_line_buffer(fh)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    try:
        assert len(buf) == size // 1024
        assert buf[0] == b"x" * 1023 + b"\n"
        assert buf[len(buf) - 1] == b"x" * 1023 + b"\n"
        assert peak < 24 * 1024 * 1024
    finally:
        buf.close()
