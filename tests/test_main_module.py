"""Tests for __main__.py and main.py modules."""

from __future__ import annotations

import errno
import os
import shutil
import signal
import subprocess
import sys
from types import SimpleNamespace

import pytest

import cloudsh.main as main_mod


class _StopDispatch(Exception):
    """Sentinel raised by a stubbed create_parser to assert Python dispatch."""


class TestMainModule:
    """Test the main module entry points."""

    def test_main_module_execution(self):
        """Test running cloudsh via python -m cloudsh."""
        result = subprocess.run(
            [sys.executable, "-m", "cloudsh", "--version"],
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0
        assert "cloudsh version:" in result.stdout

    def test_main_passthrough_command(self, workdir):
        """Test passthrough to native ls with -- separator."""
        test_file = workdir / "test.txt"
        test_file.write_text("content")

        result = subprocess.run(
            [sys.executable, "-m", "cloudsh", "ls", "--", "-l", str(test_file)],
            capture_output=True,
            text=True,
            cwd=workdir,
        )
        assert result.returncode in [0, 1, 2]

    def test_main_version_flag(self):
        """Test --version flag in main() and after a subcommand."""
        for argv in (["--version"], ["ls", "--version"]):
            result = subprocess.run(
                [sys.executable, "-m", "cloudsh", *argv],
                capture_output=True,
                text=True,
            )
            assert result.returncode == 0
            assert "cloudsh version:" in result.stdout

    @pytest.mark.skipif(shutil.which("ls") is None, reason="native ls unavailable")
    def test_main_explicit_dd_version_passes_to_native(self):
        """Test `cloudsh ls -- --version` passes --version to native ls."""
        result = subprocess.run(
            [sys.executable, "-m", "cloudsh", "ls", "--", "--version"],
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0
        assert "cloudsh version:" not in result.stdout

    def test_main_help(self):
        """Test root help output."""
        result = subprocess.run(
            [sys.executable, "-m", "cloudsh", "--help"],
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0
        assert "cloudsh" in result.stdout.lower()

    def test_main_subcommand_help_routes_to_cloudsh(self):
        """Test `cloudsh ls --help` and `cloudsh cat -h` render cloudsh help."""
        ls_help = subprocess.run(
            [sys.executable, "-m", "cloudsh", "ls", "--help"],
            capture_output=True,
            text=True,
        )
        assert ls_help.returncode == 0
        assert "cloudsh ls" in ls_help.stdout
        assert "--human-readable" in ls_help.stdout
        assert "GNU coreutils" not in ls_help.stdout

        cat_help = subprocess.run(
            [sys.executable, "-m", "cloudsh", "cat", "-h"],
            capture_output=True,
            text=True,
        )
        assert cat_help.returncode == 0
        assert "cloudsh cat" in cat_help.stdout
        assert "--number-nonblank" in cat_help.stdout
        assert "GNU coreutils" not in cat_help.stdout

    def test_main_ls_human_readable_local(self, tmp_path):
        """Test `cloudsh ls -lh` and `-h` list locally instead of showing help."""
        sample = tmp_path / "sample.bin"
        sample.write_bytes(b"x" * 2048)

        for flags in (["-lh"], ["-h"]):
            result = subprocess.run(
                [sys.executable, "-m", "cloudsh", "ls", *flags, str(tmp_path)],
                capture_output=True,
                text=True,
            )
            assert result.returncode == 0
            assert "sample.bin" in result.stdout
            assert "usage:" not in result.stdout.lower()

    def test_main_command_execution(self, workdir):
        """Test executing a command through main."""
        test_file = workdir / "test.txt"
        test_file.write_text("test content\n")

        result = subprocess.run(
            [sys.executable, "-m", "cloudsh", "cat", str(test_file)],
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0
        assert "test content" in result.stdout

    def test_main_no_args_and_nonexistent_command(self):
        """Test handling of missing command and nonexistent command."""
        no_args = subprocess.run(
            [sys.executable, "-m", "cloudsh"],
            capture_output=True,
            text=True,
        )
        assert no_args.returncode != 0
        assert "COMMAND" in no_args.stderr

        invalid = subprocess.run(
            [sys.executable, "-m", "cloudsh", "nonexistent"],
            capture_output=True,
            text=True,
        )
        assert invalid.returncode != 0

    @pytest.mark.skipif(
        os.name != "posix" or shutil.which("cat") is None,
        reason="POSIX SIGPIPE test requires native cat",
    )
    def test_main_cat_sigpipe_clean_exit(self, tmp_path):
        """Test `cloudsh cat <bigfile>` piped to a short reader has no Broken pipe."""
        big = tmp_path / "big.txt"
        line = ("0123456789abcdef" * 4) + "\n"
        big.write_text(line * 40000)

        proc = subprocess.Popen(
            [sys.executable, "-m", "cloudsh", "cat", str(big)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        assert proc.stdout is not None and proc.stderr is not None
        first_line = proc.stdout.readline()
        proc.stdout.close()
        stderr = proc.stderr.read().decode("utf-8", errors="replace")
        proc.stderr.close()
        rc = proc.wait(timeout=10)

        assert first_line == line.encode("utf-8")
        assert stderr == ""
        assert rc == -signal.SIGPIPE

    def test_fast_path_skips_heavy_imports(self):
        """Native fast-path must not import argx, simpleconf, panpath, etc."""
        snippet = (
            "import os, sys, subprocess, types, cloudsh.main as m\n"
            "os.environ.pop('_ARGCOMPLETE', None)\n"
            "calls = []\n"
            "m._find_native_binary = lambda cmd: f'/bin/{cmd}'\n"
            "if os.name == 'posix':\n"
            "    os.execvp = lambda b, a: calls.append((b, a))\n"
            "else:\n"
            "    subprocess.run = lambda a: (\n"
            "        calls.append(a) or types.SimpleNamespace(returncode=0)\n"
            "    )\n"
            "sys.argv = ['cloudsh', 'ls', '-lh', '/tmp']\n"
            "try:\n"
            "    m.main()\n"
            "except SystemExit:\n"
            "    pass\n"
            "assert calls\n"
            "for mod in (\n"
            "    'argx', 'simpleconf', 'panpath', 'argcomplete',\n"
            "    'asyncio', 'cloudsh.commands.complete',\n"
            "):\n"
            "    assert mod not in sys.modules, f'{mod} imported on fast path'\n"
        )
        result = subprocess.run(
            [sys.executable, "-c", snippet],
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0, result.stderr

    def test_create_parser_without_argcomplete_is_lazy(self):
        """create_parser() without _ARGCOMPLETE must not import argcomplete."""
        snippet = (
            "import os, sys\n"
            "os.environ.pop('_ARGCOMPLETE', None)\n"
            "from cloudsh.main import create_parser\n"
            "create_parser('ls')\n"
            "assert 'argcomplete' not in sys.modules\n"
            "assert 'cloudsh.commands.complete' not in sys.modules\n"
            "create_parser()\n"
            "assert 'argcomplete' not in sys.modules\n"
            "assert 'cloudsh.commands.complete' not in sys.modules\n"
        )
        result = subprocess.run(
            [sys.executable, "-c", snippet],
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0, result.stderr


class TestFastPathUnit:
    """Unit tests for native fast-path dispatch and fallback behavior."""

    @pytest.mark.parametrize("cmd", sorted(main_mod._NATIVE_FAST_COMMANDS))
    def test_all_wrapped_commands_fast_path_local(self, monkeypatch, cmd):
        """All 11 wrapped commands dispatch natively for pure local args."""
        exec_calls = []
        monkeypatch.delenv("_ARGCOMPLETE", raising=False)
        monkeypatch.setattr(os, "name", "posix")
        monkeypatch.setattr(main_mod, "_find_native_binary", lambda c: f"/usr/bin/{c}")
        monkeypatch.setattr(
            os, "execvp", lambda b, argv: exec_calls.append((b, argv))
        )
        monkeypatch.setattr(sys, "argv", ["cloudsh", cmd, "local.txt"])

        main_mod.main()
        assert exec_calls == [(f"/usr/bin/{cmd}", [cmd, "local.txt"])]

    @pytest.mark.parametrize(
        "argv",
        [
            ["cloudsh", "complete", "gs://bkt"],
            ["cloudsh", "complete", "--", "local"],
            ["cloudsh", "sink", "out.txt"],
            ["cloudsh", "sink", "--", "out.txt"],
        ],
    )
    def test_cloudsh_only_commands_never_fast_path(self, monkeypatch, argv):
        """complete and sink must never dispatch to a native binary."""
        monkeypatch.delenv("_ARGCOMPLETE", raising=False)
        monkeypatch.setattr(
            main_mod,
            "_find_native_binary",
            lambda c: pytest.fail(f"unexpected native lookup for {c}"),
        )
        monkeypatch.setattr(
            main_mod,
            "create_parser",
            lambda command=None: (_ for _ in ()).throw(_StopDispatch(command)),
        )
        monkeypatch.setattr(sys, "argv", argv)

        with pytest.raises(_StopDispatch) as exc_info:
            main_mod.main()
        assert exc_info.value.args == (argv[1],)

    @pytest.mark.parametrize(
        "argv",
        [
            ["cloudsh", "ls", "gs://bucket/dir"],
            ["cloudsh", "cat", "s3://bucket/file.txt"],
            ["cloudsh", "rm", "az://container/blob"],
            ["cloudsh", "cp", "--target-directory=gs://bucket/dst", "a.txt"],
            ["cloudsh", "ls", "-l", "--", "gs://bucket"],
        ],
    )
    def test_cloud_uris_skip_fast_path(self, monkeypatch, argv):
        """Any cloud URI anywhere in args routes to Python cloudsh."""
        monkeypatch.delenv("_ARGCOMPLETE", raising=False)
        monkeypatch.setattr(
            main_mod,
            "_find_native_binary",
            lambda c: pytest.fail(f"unexpected native lookup for {argv}"),
        )
        monkeypatch.setattr(
            main_mod,
            "create_parser",
            lambda command=None: (_ for _ in ()).throw(_StopDispatch(command)),
        )
        monkeypatch.setattr(sys, "argv", argv)

        with pytest.raises(_StopDispatch) as exc_info:
            main_mod.main()
        assert exc_info.value.args == (argv[1],)

    @pytest.mark.parametrize(
        "argv",
        [
            ["cloudsh", "ls", "--help"],
            ["cloudsh", "cat", "-h"],
            ["cloudsh", "cp", "-h"],
            ["cloudsh", "rm", "--help"],
        ],
    )
    def test_help_flags_skip_fast_path(self, monkeypatch, argv):
        """--help on all commands and -h on non-ls commands skip fast-path."""
        monkeypatch.delenv("_ARGCOMPLETE", raising=False)
        monkeypatch.setattr(
            main_mod,
            "_find_native_binary",
            lambda c: pytest.fail(f"unexpected native lookup for {argv}"),
        )
        monkeypatch.setattr(
            main_mod,
            "create_parser",
            lambda command=None: (_ for _ in ()).throw(_StopDispatch(command)),
        )
        monkeypatch.setattr(sys, "argv", argv)

        with pytest.raises(_StopDispatch) as exc_info:
            main_mod.main()
        assert exc_info.value.args == (argv[1],)

    @pytest.mark.parametrize(
        "argv,expected_args",
        [
            (["cloudsh", "ls", "-h", "/tmp"], ["ls", "-h", "/tmp"]),
            (["cloudsh", "ls", "-lh", "/tmp"], ["ls", "-lh", "/tmp"]),
            (["cloudsh", "cat", "-n", "--", "-h"], ["cat", "-n", "--", "-h"]),
        ],
    )
    def test_ls_short_h_and_post_dd_dash_h_fast_path(
        self, monkeypatch, argv, expected_args
    ):
        """ls -h/-lh and post-`--` -h still take the native fast-path."""
        exec_calls = []
        monkeypatch.delenv("_ARGCOMPLETE", raising=False)
        monkeypatch.setattr(os, "name", "posix")
        monkeypatch.setattr(main_mod, "_find_native_binary", lambda c: f"/usr/bin/{c}")
        monkeypatch.setattr(
            os, "execvp", lambda b, a: exec_calls.append((b, a))
        )
        monkeypatch.setattr(sys, "argv", argv)

        main_mod.main()
        assert exec_calls == [(f"/usr/bin/{argv[1]}", expected_args)]

    def test_argcomplete_disables_fast_path_and_wires_completers(self, monkeypatch):
        """_ARGCOMPLETE=1 disables fast-path and attaches sync_path_completer."""
        monkeypatch.setenv("_ARGCOMPLETE", "1")
        monkeypatch.setattr(
            main_mod,
            "_find_native_binary",
            lambda c: pytest.fail("fast-path must not run under _ARGCOMPLETE"),
        )
        monkeypatch.setattr(
            main_mod,
            "create_parser",
            lambda command=None: (_ for _ in ()).throw(_StopDispatch(command)),
        )
        monkeypatch.setattr(sys, "argv", ["cloudsh", "ls", "/tmp"])

        with pytest.raises(_StopDispatch) as exc_info:
            main_mod.main()
        assert exc_info.value.args == (None,)

    def test_create_parser_completer_wiring_gated_by_argcomplete(self, monkeypatch):
        """Completers and argcomplete.autocomplete wire only with _ARGCOMPLETE."""
        import argcomplete

        from cloudsh.commands.complete import sync_path_completer

        monkeypatch.delenv("_ARGCOMPLETE", raising=False)
        parser_off = main_mod.create_parser("ls")
        ls_actions_off = parser_off._actions[-1]._name_parser_map["ls"]._actions
        file_action_off = next(a for a in ls_actions_off if a.dest == "file")
        assert not hasattr(file_action_off, "completer")

        called = []
        monkeypatch.setenv("_ARGCOMPLETE", "1")
        monkeypatch.setattr(argcomplete, "autocomplete", lambda p: called.append(p))
        parser_on = main_mod.create_parser("ls")
        ls_actions_on = parser_on._actions[-1]._name_parser_map["ls"]._actions
        file_action_on = next(a for a in ls_actions_on if a.dest == "file")
        assert file_action_on.completer is sync_path_completer
        assert called == [parser_on]

    def test_missing_binary_falls_back_to_python_cat_and_ls(
        self, monkeypatch, tmp_path, capsys
    ):
        """Missing native binary falls back seamlessly to Python handlers."""
        sample = tmp_path / "fallback.txt"
        sample.write_text("python fallback content\n")

        monkeypatch.delenv("_ARGCOMPLETE", raising=False)
        monkeypatch.setattr(main_mod, "_find_native_binary", lambda c: None)

        monkeypatch.setattr(sys, "argv", ["cloudsh", "cat", str(sample)])
        main_mod.main()
        assert capsys.readouterr().out == "python fallback content\n"

        monkeypatch.setattr(sys, "argv", ["cloudsh", "ls", str(tmp_path)])
        main_mod.main()
        assert "fallback.txt" in capsys.readouterr().out

    def test_execvp_oserror_falls_back_to_python_and_restores_sigpipe(
        self, monkeypatch, tmp_path, capsys
    ):
        """OSError in os.execvp restores SIGPIPE and falls back to Python."""
        sample = tmp_path / "exec_err.txt"
        sample.write_text("recovered via python\n")

        prev_sigpipe = (
            signal.getsignal(signal.SIGPIPE) if hasattr(signal, "SIGPIPE") else None
        )

        def _fail_execvp(binary, argv):
            raise OSError(errno.ENOENT, "No such file or directory")

        monkeypatch.delenv("_ARGCOMPLETE", raising=False)
        monkeypatch.setattr(os, "name", "posix")
        monkeypatch.setattr(main_mod, "_find_native_binary", lambda c: f"/missing/{c}")
        monkeypatch.setattr(os, "execvp", _fail_execvp)
        monkeypatch.setattr(sys, "argv", ["cloudsh", "cat", str(sample)])

        main_mod.main()
        assert capsys.readouterr().out == "recovered via python\n"
        if prev_sigpipe is not None:
            assert signal.getsignal(signal.SIGPIPE) == prev_sigpipe

        with pytest.raises(OSError):
            main_mod._exec_native("/missing/cat", "cat", [], fallback=False)
        if prev_sigpipe is not None:
            assert signal.getsignal(signal.SIGPIPE) == prev_sigpipe

    def test_find_native_binary_windows_more_com_guard(self, monkeypatch):
        """On Windows, System32 more.com returns None so Python more handles it."""
        monkeypatch.setattr(os, "name", "nt")

        monkeypatch.setattr(
            shutil, "which", lambda c: r"C:\Windows\System32\more.com"
        )
        assert main_mod._find_native_binary("more") is None
        assert main_mod._find_native_binary("ls") == r"C:\Windows\System32\more.com"

        monkeypatch.setattr(
            shutil, "which", lambda c: r"C:\Windows\System32\MORE.COM"
        )
        assert main_mod._find_native_binary("more") is None

        monkeypatch.setattr(
            shutil, "which", lambda c: r"C:\Program Files\Git\usr\bin\more.exe"
        )
        assert (
            main_mod._find_native_binary("more")
            == r"C:\Program Files\Git\usr\bin\more.exe"
        )

        monkeypatch.setattr(shutil, "which", lambda c: None)
        assert main_mod._find_native_binary("more") is None

        monkeypatch.setattr(os, "name", "posix")
        monkeypatch.setattr(shutil, "which", lambda c: "/usr/bin/more.com")
        assert main_mod._find_native_binary("more") == "/usr/bin/more.com"

    def test_exec_native_non_posix_and_explicit_dd_fallback(self, monkeypatch):
        """Test non-POSIX subprocess path and explicit `--` fallback when unfound."""
        ran = []

        monkeypatch.setattr(os, "name", "nt")
        monkeypatch.setattr(
            subprocess,
            "run",
            lambda argv: ran.append(argv) or SimpleNamespace(returncode=0),
        )
        with pytest.raises(SystemExit) as exc_info:
            main_mod._exec_native(r"C:\bin\ls.exe", "ls", ["-l"], fallback=True)
        assert exc_info.value.code == 0
        assert ran == [[r"C:\bin\ls.exe", "-l"]]

        def _raise_oserror(argv):
            raise OSError("cannot exec")

        monkeypatch.setattr(subprocess, "run", _raise_oserror)
        assert (
            main_mod._exec_native(r"C:\bin\ls.exe", "ls", ["-l"], fallback=True)
            is False
        )
        with pytest.raises(OSError):
            main_mod._exec_native(r"C:\bin\ls.exe", "ls", ["-l"], fallback=False)

        # Explicit `--` bypass with found binary uses _exec_native (no subprocess)
        dd_exec = []
        monkeypatch.setattr(os, "name", "posix")
        monkeypatch.setattr(main_mod, "_find_native_binary", lambda c: f"/usr/bin/{c}")
        monkeypatch.setattr(
            os, "execvp", lambda b, a: dd_exec.append((b, a))
        )
        monkeypatch.setattr(
            subprocess,
            "run",
            lambda argv: pytest.fail("subprocess.run should not run when execvp runs"),
        )
        monkeypatch.setattr(sys, "argv", ["cloudsh", "ls", "--", "--version"])
        main_mod.main()
        assert dd_exec == [("/usr/bin/ls", ["ls", "--version"])]

        # Explicit `--` bypass when _find_native_binary returns None uses subprocess.run
        dd_ran = []
        monkeypatch.setattr(main_mod, "_find_native_binary", lambda c: None)
        monkeypatch.setattr(
            subprocess,
            "run",
            lambda argv: dd_ran.append(argv) or SimpleNamespace(returncode=0),
        )
        monkeypatch.setattr(sys, "argv", ["cloudsh", "ls", "--", "-l"])
        with pytest.raises(SystemExit) as exc_info:
            main_mod.main()
        assert exc_info.value.code == 0
        assert dd_ran == [["ls", "-l"]]
