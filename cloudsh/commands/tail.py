"""Implementation of the tail command for both local and cloud files.

This module provides functionality similar to GNU tail command but with added
support for cloud storage files through panpath.

Key features:
- Supports both local and cloud files
- Implements tail -f (follow) mode
- Handles multiple files with proper headers
- Supports byte and line counting modes
- Compatible with GNU tail options
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import sys
import threading
import subprocess
from queue import Queue, Empty as QueueEmpty
from pathlib import Path
from typing import TYPE_CHECKING
from panpath import PanPath, CloudPath, LocalPath
from panpath.exceptions import NoStatError

from ..utils import PACKAGE, parse_number

if TYPE_CHECKING:  # pragma: no cover
    from typing import BinaryIO, Optional
    from argparse import Namespace


def _print_header(filename: str) -> None:
    """Print a header with the filename in GNU tail format.

    This function ensures headers are printed in the same format as GNU tail:
    - First header is printed without a newline prefix
    - Subsequent headers are prefixed with a newline
    - Format: "==> filename <=="

    Args:
        filename: Name of the file to display in the header
    """
    if not hasattr(_print_header, "printed"):
        sys.stdout.write(f"==> {filename} <==\n")
        _print_header.printed = True
    else:
        sys.stdout.write(f"\n==> {filename} <==\n")


def _check_args(args: Namespace) -> Namespace:
    """Check and adjust arguments to ensure compatibility with GNU tail.

    Performs the following validations and adjustments:
    - Handles -F option (implies -f and --retry)
    - Validates byte/line count formats and suffixes
    - Sets default input to stdin if no files specified
    - Adjusts verbosity based on number of files and quiet flag

    Args:
        args: Parsed command line arguments containing tail options

    Returns:
        Namespace: Adjusted arguments with validated values

    Raises:
        SystemExit: If byte/line count format is invalid
    """
    # Set -F implies -f and --retry
    if args.F:
        args.follow = True
        args.retry = True

    # Parse numbers with suffixes
    if args.bytes is not None:
        try:
            # Just validate the number format
            parse_number(args.bytes[1:] if args.bytes.startswith("+") else args.bytes)
        except ValueError as e:
            print(
                f"{PACKAGE} tail: invalid number of bytes: {str(e)}", file=sys.stderr
            )
            sys.exit(1)

    if args.lines is not None:
        try:
            # Just validate the number format
            parse_number(
                str(args.lines)[1:]
                if str(args.lines).startswith("+")
                else str(args.lines)
            )
        except ValueError as e:
            print(
                f"{PACKAGE} tail: invalid number of lines: {str(e)}", file=sys.stderr
            )
            sys.exit(1)

    # Default to stdin if no files specified
    if not args.file:
        args.file = ["-"]

    args.verbose = (len(args.file) > 1 and not args.quiet) or args.verbose
    return args


@asynccontextmanager
async def _open_and_seek(path: PanPath, offset: int):
    """Yield an open binary handle positioned at ``offset``."""
    opener = None
    already_positioned = False
    if offset > 0 and isinstance(path, CloudPath):
        try:
            opener = path.a_open("rb", offset=offset)
            already_positioned = True
        except TypeError:
            opener = None
    if opener is None:
        opener = path.a_open("rb")
    async with opener as fh:
        if offset > 0 and not already_positioned:
            await fh.seek(offset)
        yield fh


async def _read_cloud_slice(path: PanPath, offset: int, length: int) -> bytes:
    """Read ``length`` bytes from ``path`` starting at ``offset``."""
    async with _open_and_seek(path, offset) as fh:
        return await fh.read(length)


async def _tail_cloud_lines_ranged(
    path: PanPath,
    num_lines: int,
    delim: bytes,
    file_size: int,
) -> list[bytes]:
    """Fetch last ``num_lines`` from a cloud file using trailing range reads."""
    if num_lines == 0 or file_size == 0:
        return []

    chunk_size = 65536
    cursor = file_size
    tail_chunks: list[bytes] = []  # newest (closest to EOF) first
    delims = 0  # running count of delimiters across all read chunks
    trailing_delim = False

    while cursor > 0:
        start = max(0, cursor - chunk_size)
        slice_bytes = await _read_cloud_slice(path, start, cursor - start)
        if not tail_chunks:
            # Every later chunk is prepended, so the tail of the combined
            # content is fixed after this first read.
            trailing_delim = slice_bytes.endswith(delim)
        tail_chunks.append(slice_bytes)
        cursor = start

        # The old code re-joined every chunk and re-counted the whole buffer
        # on each read, which made this loop quadratic in the file size.
        # Both callers pass a one-byte delimiter, where counting each chunk
        # is exactly the same as counting the joined content. Keep an exact
        # path for the general (multi-byte) case.
        if len(delim) == 1:
            delims += slice_bytes.count(delim)
        else:
            delims = b"".join(reversed(tail_chunks)).count(delim)

        if cursor == 0:
            break
        # Equivalent to `combined[:-len(delim)] if combined.endswith(delim)
        # else combined`, whose count is the running total minus that one
        # trailing delimiter.
        if delims - int(trailing_delim) >= num_lines:
            break
        chunk_size = min(chunk_size * 2, 4 * 1024 * 1024)

    content = b"".join(reversed(tail_chunks))
    lines = content.split(delim)
    if lines and not lines[-1]:
        lines.pop()
    lines = lines[-num_lines:]
    return [(line if line.endswith(delim) else line + delim) for line in lines]


async def _tail_cloud_file(
    fh: BinaryIO,
    args: Namespace,
    filename: Optional[str] = None,
    file_size: Optional[int] = None,
    fh_offset: int = 0,
) -> None:
    """Process a cloud file and output its tail content.

    Supports two modes of operation:
    1. Byte-based: Read exact number of bytes from start or end
       - Positive count: Read from start
       - Negative count: Read from end
    2. Line-based: Read specified number of lines
       - Positive count: Read from start
       - Negative count: Read from end
       - Handles zero-terminated lines if specified

    Args:
        fh: Binary file handle to read from
        args: Parsed command line arguments containing tail options
        filename: Name of the file being processed, used for headers

    Note:
        For cloud files, all content must be downloaded before processing
        due to lack of random access in cloud storage.
    """
    if args.verbose and filename:
        _print_header(filename)

    # Handle byte counts
    if args.bytes is not None:
        start_at_begin = args.bytes.startswith("+")
        nbytes = parse_number(args.bytes[1:] if start_at_begin else args.bytes)

        if start_at_begin:
            target = max(0, nbytes - 1)
            if fh_offset < target:
                await fh.seek(target)
            content = await fh.read()
        elif nbytes == 0:
            content = b""
        elif file_size is not None:
            target = max(0, file_size - nbytes)
            if fh_offset < target:
                await fh.seek(target)
            content = await fh.read()
        else:
            try:
                await fh.seek(0, 2)
                size = await fh.tell()
                await fh.seek(max(0, size - nbytes), 0)
                content = await fh.read()
            except OSError:
                data = await fh.read()
                content = data[-nbytes:]

        sys.stdout.buffer.write(content)
        return

    # Handle line counts
    delim = b"\0" if args.zero_terminated else b"\n"
    start_at_begin = str(args.lines).startswith("+")
    num_lines = parse_number(
        str(args.lines)[1:] if start_at_begin else str(args.lines)
    )

    if start_at_begin:
        # Output starting from line num_lines
        skipped = 0
        while skipped < num_lines - 1:
            line = await fh.readline()
            if not line:
                break
            if line.endswith(delim):
                skipped += 1
        content = await fh.read()
        sys.stdout.buffer.write(content)
    else:
        # Read all lines and output last num_lines
        content = await fh.read()
        lines = content.split(delim)
        if lines and not lines[-1]:
            lines.pop()
        lines = [] if num_lines == 0 else lines[-num_lines:]
        lines = [(line if line.endswith(delim) else line + delim) for line in lines]
        sys.stdout.buffer.writelines(lines)


def _tail_local_file(args: Namespace, file: str) -> None:
    """Handle local file using GNU tail."""
    cmd = ["tail"]
    # tail has a default -n 10; passing it alongside -c makes GNU tail
    # honour the last option and silently ignore the byte count.
    if args.bytes is not None:
        cmd.extend(["-c", str(args.bytes)])
    elif args.lines is not None:
        cmd.extend(["-n", str(args.lines)])
    if args.follow:
        cmd.append("-f")
    if args.retry:
        cmd.append("--retry")
    if args.pid:
        cmd.extend(["--pid", str(args.pid)])
    if args.quiet:
        cmd.append("-q")
    if args.verbose:
        cmd.append("-v")
    if args.zero_terminated:
        cmd.append("-z")
    cmd.append(file)

    # Read raw bytes: text=True raises UnicodeDecodeError on binary input.
    # Tests may mock CompletedProcess with str output; accept both.
    proc = subprocess.run(cmd, capture_output=True)
    if isinstance(proc.stdout, str):
        sys.stdout.write(proc.stdout)
    elif proc.stdout:
        sys.stdout.buffer.write(proc.stdout)
    if isinstance(proc.stderr, str):
        sys.stderr.write(proc.stderr)
    elif proc.stderr:
        sys.stderr.buffer.write(proc.stderr)
    if proc.returncode != 0:
        sys.exit(proc.returncode)


async def _follow_cloud_file(
    path: Path,
    args: Namespace,
    output_queue: Queue,
    filename: Optional[str] = None,
) -> None:
    """Follow a file as it grows, similar to tail -f.

    Implementation details:
    - Uses file size checking to detect changes
    - Supports both local and cloud files
    - Handles file disappearance with --retry option
    - Uses queue for multi-file following
    - Supports interval-based polling

    Args:
        path: Path to the file to follow (local or cloud)
        args: Command line arguments
        output_queue: Queue for multi-file output coordination
        filename: File name for header printing

    Behavior:
    1. Gets initial file size
    2. Polls file for size changes
    3. Reads and outputs new content when size increases
    4. Handles file not found with retry option
    5. Supports clean shutdown on interrupt
    """
    last_size = 0
    unchanged_stats = 0
    max_unchanged = getattr(args, "max_unchanged_stats", None)
    max_unchanged_n = int(max_unchanged) if max_unchanged else None

    while True:
        try:
            size = (await path.a_stat()).st_size
            if size > last_size:
                unchanged_stats = 0
                async with _open_and_seek(path, last_size) as fh:
                    content = await fh.read()
                    if output_queue and not getattr(output_queue, "_closed", False):
                        output_queue.put((filename, content))
                    else:
                        sys.stdout.buffer.write(content)
                        sys.stdout.buffer.flush()
                last_size = size
            else:
                unchanged_stats += 1
                if max_unchanged_n and unchanged_stats >= max_unchanged_n:
                    await path.a_exists()
                    unchanged_stats = 0
            await asyncio.sleep(
                float(args.sleep_interval if args.sleep_interval else 1)
            )
        except (FileNotFoundError, OSError, NoStatError):
            if not args.retry:
                return
            await asyncio.sleep(
                float(args.sleep_interval if args.sleep_interval else 1)
            )
        except (KeyboardInterrupt, BrokenPipeError):
            return


def _follow_local_file(
    path: Path,
    args: Namespace,
    output_queue: Queue,
    filename: Optional[str] = None,
) -> None:
    """Follow a local file using GNU tail in subprocess mode.

    This implementation:
    1. Uses GNU tail's native following capability
    2. Streams output through a pipe
    3. Supports multi-file following through queue
    4. Handles clean process termination

    Args:
        path: Path to local file
        args: Command line arguments
        output_queue: Queue for multi-file output coordination
        filename: File name for header printing

    Benefits of using GNU tail directly:
    - More efficient for local files
    - Better handling of file rotation
    - Native support for all tail options
    """
    cmd = ["tail"]
    # tail has a default -n 10; passing it alongside -c makes GNU tail
    # honour the last option and silently ignore the byte count.
    if args.bytes is not None:
        cmd.extend(["-c", str(args.bytes)])
    elif args.lines is not None:
        cmd.extend(["-n", str(args.lines)])
    cmd.extend(["-f", "--retry"])
    if getattr(args, "max_unchanged_stats", None):
        cmd.extend(["--max-unchanged-stats", str(args.max_unchanged_stats)])
    cmd.append(str(path))
    if args.pid:
        cmd.extend(["--pid", str(args.pid)])

    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        while True:
            line = proc.stdout.readline()
            if not line:
                break
            if output_queue and not getattr(output_queue, "_closed", False):
                output_queue.put((filename, line))
            else:
                sys.stdout.buffer.write(line)
                sys.stdout.buffer.flush()
    except (KeyboardInterrupt, BrokenPipeError):
        proc.terminate()
        proc.wait(timeout=1)


async def run(args: Namespace) -> None:
    """Execute the tail command with given arguments.

    This is the main entry point that:
    1. Validates and adjusts arguments
    2. Sets up output handling for multiple files
    3. Processes each file based on type:
       - stdin: Direct GNU tail
       - Local files: GNU tail or threaded following
       - Cloud files: Custom implementation
    4. Handles clean shutdown on interrupt

    Args:
        args: Parsed command line arguments

    Returns:
        int: Exit status (0 for success, 1 for error)

    Features:
    - Multi-file support with headers
    - Mixed local/cloud file handling
    - Follow mode with queue-based output coordination
    - Clean thread/process cleanup on exit

    Raises:
        SystemExit: If an error occurs
    """
    args = _check_args(args)

    if args.pid:
        try:
            int(args.pid)  # Validate PID format
        except ValueError:
            print(f"{PACKAGE} tail: invalid PID: {args.pid}", file=sys.stderr)
            sys.exit(1)

    # Set up output handling for multiple files
    output_queue = Queue() if args.follow and len(args.file) > 1 else None
    follow_threads = []
    cloud_follows = []
    output_thread = None

    if output_queue:

        def output_handler():
            try:
                last_file = None
                while True:
                    try:
                        filename, content = output_queue.get(timeout=0.5)
                        if filename is not None and filename != last_file:
                            _print_header(filename)
                            last_file = filename
                        sys.stdout.buffer.write(content)
                        sys.stdout.buffer.flush()
                        output_queue.task_done()
                    except QueueEmpty:
                        if getattr(output_queue, "_closed", False):
                            break
            except (KeyboardInterrupt, BrokenPipeError):
                pass

        output_thread = threading.Thread(target=output_handler)
        output_thread.daemon = True
        output_thread.start()

    try:
        for file in args.file:
            try:
                path = PanPath(file)
                if file == "-":
                    # Use GNU tail directly for stdin
                    _tail_local_file(args, file)
                elif isinstance(path, LocalPath):
                    if not args.follow:
                        _tail_local_file(args, file)
                    else:
                        if not await path.a_exists():
                            if not args.retry:
                                print(
                                    f"{PACKAGE} tail: {file}: "
                                    "No such file or directory",
                                    file=sys.stderr,
                                )
                                sys.exit(1)
                            # Retry mode: Wait for file to appear
                            while not await path.a_exists():
                                await asyncio.sleep(1)
                        # Follow local file in a thread for multiple files
                        thread = threading.Thread(
                            target=_follow_local_file,
                            args=(path, args, output_queue, str(path)),
                        )
                        thread.daemon = True
                        thread.start()
                        follow_threads.append(thread)
                else:
                    # Cloud file
                    if not args.follow:
                        if args.bytes is not None:
                            s = str(args.bytes)
                            start_at = s.startswith("+")
                            nb = parse_number(s[1:] if start_at else s)
                            if start_at:
                                offset = max(0, nb - 1)
                                fsize = None
                            elif nb == 0:
                                offset = 0
                                fsize = 0
                            else:
                                fsize = (await path.a_stat()).st_size
                                offset = max(0, fsize - nb)
                            if nb == 0 and not start_at:
                                if args.verbose:
                                    _print_header(str(path))
                            else:
                                async with _open_and_seek(path, offset) as fh:
                                    await _tail_cloud_file(
                                        fh,
                                        args,
                                        str(path),
                                        file_size=fsize,
                                        fh_offset=offset,
                                    )
                        else:
                            lstr = str(args.lines)
                            start_at = lstr.startswith("+")
                            nl = parse_number(lstr[1:] if start_at else lstr)
                            if not start_at and isinstance(path, CloudPath):
                                fsize = (await path.a_stat()).st_size
                                if fsize > 65536 or nl == 0:
                                    if args.verbose:
                                        _print_header(str(path))
                                    delim = b"\0" if args.zero_terminated else b"\n"
                                    out = await _tail_cloud_lines_ranged(
                                        path, nl, delim, fsize
                                    )
                                    sys.stdout.buffer.writelines(out)
                                    continue
                            async with path.a_open("rb") as fh:
                                await _tail_cloud_file(fh, args, str(path))
                    else:
                        if not await path.a_exists():
                            if not args.retry:
                                print(
                                    f"{PACKAGE} tail: {file}: "
                                    "No such file or directory",
                                    file=sys.stderr,
                                )
                                sys.exit(1)
                            # Retry mode: Wait for file to appear
                            while not await path.a_exists():
                                await asyncio.sleep(1)

                        # Collect coroutines; awaiting here would block
                        # every subsequent file in a multi-cloud `tail -f`.
                        cloud_follows.append(
                            _follow_cloud_file(
                                path,
                                args,
                                output_queue,
                                str(path),
                            )
                        )

            except (OSError, IOError, NoStatError) as e:
                print(f"{PACKAGE} tail: {file}: {str(e)}", file=sys.stderr)
                if not args.retry:
                    sys.exit(1)

        # Poll all cloud files concurrently; the first one no longer
        # starves the rest of the follow list.
        if cloud_follows:
            await asyncio.gather(*cloud_follows)

        # Wait for KeyboardInterrupt if following
        if follow_threads:
            try:
                while True:
                    await asyncio.sleep(0.1)
            except KeyboardInterrupt:
                pass

    except KeyboardInterrupt:
        if output_queue:
            output_queue._closed = True
        for thread in follow_threads:
            thread.join(timeout=0.5)
        if output_thread:
            output_thread.join(timeout=0.5)
