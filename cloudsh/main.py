# PYTHON_ARGCOMPLETE_OK
from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from .utils import PACKAGE, __version__

if TYPE_CHECKING:
    from argx import ArgumentParser


def _is_command(name: str) -> bool:
    """Return True when *name* has both an argument spec and a handler."""
    root = Path(__file__).parent
    return (root / "args" / f"{name}.toml").exists() and (
        root / "commands" / f"{name}.py"
    ).exists()


def create_parser(command: str | None = None) -> ArgumentParser:
    """Load command configurations from TOML files."""
    # Keep panpath/simpleconf/argcomplete out of the fast paths in main().
    from argx import ArgumentParser as _ArgumentParser
    from simpleconf import Config

    from .commands.complete import sync_path_completer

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
    for name, options in path_options.items():
        if isinstance(options, str):
            options = [options]
        for action in parser._actions[-1]._name_parser_map[name]._actions:
            if action.dest in options:
                action.completer = sync_path_completer

    if command is None or "_ARGCOMPLETE" in os.environ:
        import argcomplete

        argcomplete.autocomplete(parser)
    return parser


def main():
    # `cloudsh <cmd> -- <native args...>`: route straight to the native tool
    # without importing panpath, simpleconf, argx or asyncio (~145ms saved).
    if len(sys.argv) >= 3 and sys.argv[2] == "--" and _is_command(sys.argv[1]):
        import subprocess

        p = subprocess.run([sys.argv[1], *sys.argv[3:]])
        sys.exit(p.returncode)

    if "--version" in sys.argv:
        print(f"{PACKAGE} version: v{__version__}")
        sys.exit(0)

    target_cmd = None
    if (
        "_ARGCOMPLETE" not in os.environ
        and len(sys.argv) >= 2
        and not sys.argv[1].startswith("-")
    ):
        cand = sys.argv[1]
        if _is_command(cand):
            target_cmd = cand

    args = create_parser(command=target_cmd).parse_args()

    import asyncio
    import importlib

    module = importlib.import_module(f".commands.{args.COMMAND}", package=PACKAGE)
    asyncio.run(module.run(args))
