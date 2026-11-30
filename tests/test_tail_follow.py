"""Regression tests for concurrent cloud follow mode."""

import asyncio
from types import SimpleNamespace

import pytest

from cloudsh.commands import tail as tail_mod


class _FakeCloudPath:
    def __init__(self, name):
        self._name = name

    def __str__(self):
        return self._name

    async def a_exists(self):
        return True


def _args(files):
    return SimpleNamespace(
        file=files,
        follow=True,
        bytes=None,
        lines="10",
        retry=False,
        pid=None,
        quiet=True,
        verbose=False,
        zero_terminated=False,
        F=False,
        max_unchanged_stats=None,
        sleep_interval=None,
    )


@pytest.mark.asyncio
async def test_follow_starts_every_cloud_file(monkeypatch):
    """A blocking first cloud file must not starve the others."""
    started = []
    gate = asyncio.Event()

    async def fake_follow(path, args, output_queue, filename=None):
        started.append(filename)
        await gate.wait()

    monkeypatch.setattr(tail_mod, "_follow_cloud_file", fake_follow)
    monkeypatch.setattr(tail_mod, "PanPath", lambda f: _FakeCloudPath(f))

    files = ["gs://bucket/one", "gs://bucket/two", "gs://bucket/three"]
    task = asyncio.create_task(tail_mod.run(_args(files)))
    await asyncio.sleep(0.05)

    assert started == files, f"only followed {started!r}"
    gate.set()
    await asyncio.wait_for(task, timeout=2)
