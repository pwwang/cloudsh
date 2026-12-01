# PYTHON_ARGCOMPLETE_OK
from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from .utils import PACKAGE, __version__

if TYPE_CHECKING:
    from argx import ArgumentParser

_NATIVE_FAST_COMMANDS = frozenset(
    {"cat", "cp", "head", "less", "ls", "mkdir", "more", "mv", "rm", "tail", "touch"}
)


def _is_command(name: str) -> bool:
    """Return True when *name* has both an argument spec and a handler."""
    root = Path(__file__).parent
    return (root / "args" / f"{name}.toml").exists() and (
        root / "commands" / f"{name}.py"
    ).exists()


def _find_native_binary(cmd: str) -> str | None:
    """Return the path to native executable *cmd*, or None if unavailable."""
    import shutil

    binary = shutil.which(cmd)
    if binary is None:
        return None
    if os.name == "nt" and cmd == "more" and binary.lower().endswith(".com"):
        return None
    return binary


def _exec_native(
    binary: str, cmd: str, args: list[str], *, fallback: bool = True
) -> bool:
    """Execute native binary via execvp (POSIX) or subprocess (non-POSIX).

    Returns True when executed (only reachable on POSIX if os.execvp is mocked),
    or False when execution raised OSError and *fallback* is True.
    """
    if sys.stdout is not None:
        sys.stdout.flush()
    if sys.stderr is not None:
        sys.stderr.flush()

    if os.name == "posix":
        import signal

        prev_sigpipe = None
        if hasattr(signal, "SIGPIPE"):
            prev_sigpipe = signal.signal(signal.SIGPIPE, signal.SIG_DFL)
        try:
            os.execvp(binary, [cmd, *args])
        except OSError:
            if prev_sigpipe is not None:
                signal.signal(signal.SIGPIPE, prev_sigpipe)
            if fallback:
                return False
            raise
        return True

    import subprocess

    try:
        p = subprocess.run([binary, *args])
    except OSError:
        if fallback:
            return False
        raise
    sys.exit(p.returncode)


def create_parser(command: str | None = None) -> ArgumentParser:
    """Load command configurations from TOML files."""
    # Keep argx/simpleconf/argcomplete out of the fast paths in main().
    from argx import ArgumentParser as _ArgumentParser
    from simpleconf import Config

    arg_defs = {
        "prog": PACKAGE,
        "description": "Shell utilities for both local cloud files",
        "commands": [],
        "arguments": [
            {
                "flags": ["--version"],
                "help": f"Show version of {PACKAGE}",
                "action": "store_true",
            }
        ],
    }
    args_dir = Path(__file__).parent.joinpath("args")
    if command is not None and (args_dir / f"{command}.toml").exists():
        argfiles = [args_dir / f"{command}.toml"]
    else:
        argfiles = list(args_dir.iterdir())

    path_options = {}
    for argfile in argfiles:
        cmd = argfile.stem
        cmd_args = Config.load(argfile)
        path_options[cmd] = cmd_args.pop("path_options", [])
        cmd_args.setdefault("name", cmd)
        arg_defs["commands"].append(cmd_args)

    parser = _ArgumentParser.from_configs(arg_defs)
    if "_ARGCOMPLETE" in os.environ:
        import argcomplete

        from .commands.complete import sync_path_completer

        for name, options in path_options.items():
            if isinstance(options, str):
                options = [options]
            for action in parser._actions[-1]._name_parser_map[name]._actions:
                if action.dest in options:
                    action.completer = sync_path_completer

        argcomplete.autocomplete(parser)
    return parser


def main():
    argv = sys.argv[1:]

    # `cloudsh <cmd> -- <native args...>`: route straight to the native tool
    # without importing panpath, simpleconf, argx, argcomplete, or asyncio.
    if len(argv) >= 2 and argv[1] == "--" and argv[0] in _NATIVE_FAST_COMMANDS:
        cmd = argv[0]
        binary = _find_native_binary(cmd)
        if binary is not None and _exec_native(binary, cmd, argv[2:], fallback=False):
            return
        import subprocess

        p = subprocess.run([cmd, *argv[2:]])
        sys.exit(p.returncode)

    argv_before_dd = argv[: argv.index("--")] if "--" in argv else argv
    if "--version" in argv_before_dd:
        print(f"{PACKAGE} version: v{__version__}")
        sys.exit(0)

    # Auto native fast-path for pure-local wrapped commands.
    if "_ARGCOMPLETE" not in os.environ and argv and argv[0] in _NATIVE_FAST_COMMANDS:
        cmd = argv[0]
        cmd_args = argv[1:]
        before_dd = cmd_args[: cmd_args.index("--")] if "--" in cmd_args else cmd_args
        needs_python = (
            "--help" in before_dd
            or (cmd != "ls" and "-h" in before_dd)
            or any("://" in arg for arg in cmd_args)
        )
        if not needs_python:
            binary = _find_native_binary(cmd)
            if binary is not None and _exec_native(
                binary, cmd, cmd_args, fallback=True
            ):
                return

    target_cmd = None
    if "_ARGCOMPLETE" not in os.environ and argv and not argv[0].startswith("-"):
        cand = argv[0]
        if _is_command(cand):
            target_cmd = cand

    args = create_parser(command=target_cmd).parse_args()

    import asyncio
    import importlib

    module = importlib.import_module(f".commands.{args.COMMAND}", package=PACKAGE)
    asyncio.run(module.run(args))
