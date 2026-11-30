"""Offline end-to-end cloud & CLI tests (zero live bucket calls)."""

from __future__ import annotations

import io
from types import SimpleNamespace
from typing import Any, Dict, List, Optional, Tuple

import pytest
from argx import Namespace
from panpath import PanPath
from panpath.gs_async_client import AsyncGSClient

from cloudsh.main import create_parser
from cloudsh.commands import (
    cat,
    complete,
    cp,
    head,
    ls,
    mkdir,
    more,
    mv,
    rm,
    sink,
    tail,
    touch,
)


class _FakeResponseError(Exception):
    def __init__(self, status: int, msg: str = "err") -> None:
        super().__init__(msg)
        self.status = status


class _FakeGSStream:
    def __init__(self, data: bytes) -> None:
        self._data = data
        self._pos = 0

    async def read(self, size: int = -1) -> bytes:
        if self._pos >= len(self._data):
            return b""
        if size is None or size < 0:
            out = self._data[self._pos :]
            self._pos = len(self._data)
            return out
        out = self._data[self._pos : self._pos + size]
        self._pos += len(out)
        return out

    async def close(self) -> None:
        return None


class _FakeStorage:
    def __init__(self, initial: Optional[Dict[str, Tuple[str, bytes]]] = None) -> None:
        self.blobs: Dict[str, Tuple[str, bytes]] = dict(initial or {})
        self.calls: List[str] = []
        self.range_headers: List[Optional[dict]] = []
        self.set_metadata_payloads: List[Tuple[str, dict]] = []
        self.session = SimpleNamespace(session=SimpleNamespace(closed=False))

    async def get_bucket_metadata(self, bucket: str) -> dict:
        self.calls.append("get_bucket_metadata")
        return {"name": bucket.rstrip("/")}

    async def download_metadata(self, bucket: str, blob: str) -> dict:
        self.calls.append(f"download_metadata:{blob}")
        if blob not in self.blobs:
            raise _FakeResponseError(404, f"Missing {blob}")
        updated, data = self.blobs[blob]
        return {
            "name": blob,
            "size": str(len(data)),
            "updated": updated,
            "timeCreated": updated,
        }

    async def patch_metadata(self, bucket: str, blob: str, metadata: dict) -> dict:
        self.calls.append(f"patch_metadata:{blob}")
        self.set_metadata_payloads.append((blob, metadata))
        return await self.download_metadata(bucket, blob)

    async def list_objects(self, bucket: str, params: Optional[dict] = None) -> dict:
        self.calls.append("list_objects")
        params = params or {}
        prefix = params.get("prefix", "")
        delimiter = params.get("delimiter")
        offset = int(params.get("pageToken", "0")) if params.get("pageToken") else 0

        items: List[dict] = []
        prefixes: List[str] = []
        seen_pfx = set()
        for key in sorted(self.blobs):
            if not key.startswith(prefix):
                continue
            rest = key[len(prefix) :]
            if delimiter and delimiter in rest:
                pfx = prefix + rest.split(delimiter, 1)[0] + delimiter
                if pfx not in seen_pfx:
                    seen_pfx.add(pfx)
                    prefixes.append(pfx)
            else:
                updated, data = self.blobs[key]
                items.append(
                    {
                        "name": key,
                        "size": str(len(data)),
                        "updated": updated,
                        "timeCreated": updated,
                    }
                )
        page_size = 500
        end = offset + page_size
        out: Dict[str, Any] = {"items": items[offset:end]}
        if offset == 0 and prefixes:
            out["prefixes"] = prefixes
        if end < len(items):
            out["nextPageToken"] = str(end)
        return out

    async def download(self, bucket: str, blob: str) -> bytes:
        self.calls.append(f"download:{blob}")
        if blob not in self.blobs:
            raise _FakeResponseError(404, f"Missing {blob}")
        return self.blobs[blob][1]

    async def download_stream(
        self, bucket: str, blob: str, headers: Optional[dict] = None
    ) -> _FakeGSStream:
        self.calls.append(f"download_stream:{blob}")
        self.range_headers.append(headers)
        if blob not in self.blobs:
            raise _FakeResponseError(404, f"Missing {blob}")
        data = self.blobs[blob][1]
        if headers and "Range" in headers:
            start = int(headers["Range"].split("=", 1)[1].split("-", 1)[0])
            if start >= len(data):
                raise _FakeResponseError(416, "InvalidRange")
            return _FakeGSStream(data[start:])
        return _FakeGSStream(data)

    async def upload(self, bucket: str, blob: str, data: Any) -> None:
        self.calls.append(f"upload:{blob}")
        raw = data.encode("utf-8") if isinstance(data, str) else bytes(data)
        self.blobs[blob] = ("2026-06-01T12:00:00Z", raw)

    async def delete(self, bucket: str, blob: str) -> None:
        self.calls.append(f"delete:{blob}")
        if blob not in self.blobs:
            raise _FakeResponseError(404, f"Missing {blob}")
        del self.blobs[blob]

    async def copy(
        self,
        bucket: str,
        blob: str,
        destination_bucket: str,
        *,
        new_name: Optional[str] = None,
    ) -> dict:
        self.calls.append(f"copy:{blob}->{new_name}")
        if blob not in self.blobs:
            raise _FakeResponseError(404, f"Missing {blob}")
        self.blobs[new_name or blob] = self.blobs[blob]
        return {"resource": {"name": new_name or blob}}


@pytest.fixture
def fake_gcs(monkeypatch):
    def _attach(initial: Optional[Dict[str, Tuple[str, bytes]]] = None) -> _FakeStorage:
        storage = _FakeStorage(initial)

        async def _fake_get_client(self):
            return storage

        monkeypatch.setattr(AsyncGSClient, "_get_client", _fake_get_client)
        monkeypatch.setattr("panpath.gs_async_client.Storage", lambda **kw: storage)
        return storage

    return _attach


class TestOfflineCloudAndCliFixes:
    async def test_rm_recursive_no_prompt_and_I_abort(self, tmp_path, monkeypatch):
        target_r = tmp_path / "dir_r"
        target_r.mkdir()
        (target_r / "a.txt").write_text("hi")

        # rm -r without -I must NOT prompt
        def _fail_prompt(_msg: str) -> bool:
            raise AssertionError("unexpected prompt")

        monkeypatch.setattr("cloudsh.commands.rm._prompt_user", _fail_prompt)
        await rm.run(
            Namespace(
                file=[str(target_r)],
                force=False,
                recursive=True,
                dir=False,
                verbose=False,
                i=False,
                I=False,
            )
        )
        assert not target_r.exists()

        # rm -I with 'n' aborts deletion
        target_i = tmp_path / "dir_I"
        target_i.mkdir()
        (target_i / "keep.txt").write_text("keep")
        monkeypatch.setattr("cloudsh.commands.rm._prompt_user", lambda _: False)
        await rm.run(
            Namespace(
                file=[str(target_i)],
                force=False,
                recursive=True,
                dir=False,
                verbose=False,
                i=False,
                I=True,
            )
        )
        assert (target_i / "keep.txt").exists()

    async def test_ls_cloud_long_sort_reverse_and_markerless_subdir(
        self, fake_gcs, capsys
    ):
        fake_gcs(
            {
                "mdir/small.txt": ("2026-01-01T00:00:00Z", b"1"),
                "mdir/large.txt": ("2026-01-03T00:00:00Z", b"1234567890"),
                "mdir/nested/deep.txt": ("2026-01-02T00:00:00Z", b"abc"),
            }
        )
        # Markerless dir ls -l should succeed cleanly
        await ls.run(
            Namespace(
                file=["gs://bkt/mdir"],
                all=False,
                almost_all=False,
                l=True,
                human_readable=False,
                si=False,
                recursive=False,
                reverse=False,
                S=False,
                t=False,
                one=False,
            )
        )
        out = capsys.readouterr().out
        assert "nested/" in out
        assert "large.txt" in out

        # ls -Sr reverses size order (smallest first)
        await ls.run(
            Namespace(
                file=["gs://bkt/mdir"],
                all=False,
                almost_all=False,
                l=False,
                human_readable=False,
                si=False,
                recursive=False,
                reverse=True,
                S=True,
                t=False,
                one=False,
            )
        )
        lines_sr = capsys.readouterr().out.strip().splitlines()
        assert lines_sr.index("small.txt") < lines_sr.index("large.txt")

        # ls -t newest first; ls -tr oldest first
        await ls.run(
            Namespace(
                file=["gs://bkt/mdir"],
                all=False,
                almost_all=False,
                l=False,
                human_readable=False,
                si=False,
                recursive=False,
                reverse=True,
                S=False,
                t=True,
                one=False,
            )
        )
        lines_tr = capsys.readouterr().out.strip().splitlines()
        assert lines_tr.index("small.txt") < lines_tr.index("large.txt")

    async def test_head_and_tail_cloud_range_and_zero_lines(
        self, fake_gcs, monkeypatch
    ):
        big_lines = "".join(f"line-{i:04d}\n" for i in range(4000)).encode("utf-8")
        storage = fake_gcs(
            {
                "f.txt": ("2026-01-01T00:00:00Z", b"abcdefghij"),
                "big.log": ("2026-01-01T00:00:00Z", big_lines),
            }
        )

        head_buf = io.BytesIO()
        monkeypatch.setattr(
            "sys.stdout",
            SimpleNamespace(buffer=head_buf, write=lambda s: None, flush=lambda: None),
        )
        await head.run(
            Namespace(
                file=["gs://bkt/f.txt"],
                bytes="-4",
                lines=None,
                quiet=False,
                verbose=False,
                zero_terminated=False,
            )
        )
        assert head_buf.getvalue() == b"abcdef"

        # tail -n 0 must output nothing
        tail_zero = io.BytesIO()
        monkeypatch.setattr(
            "sys.stdout",
            SimpleNamespace(buffer=tail_zero, write=lambda s: None, flush=lambda: None),
        )
        await tail.run(
            Namespace(
                file=["gs://bkt/f.txt"],
                bytes=None,
                lines="0",
                follow=False,
                F=False,
                pid=None,
                quiet=True,
                retry=False,
                sleep_interval=None,
                verbose=False,
                zero_terminated=False,
            )
        )
        assert tail_zero.getvalue() == b""

        # tail -n 3 on >64KiB cloud log uses ranged reads on updated panpath
        tail_big = io.BytesIO()
        monkeypatch.setattr(
            "sys.stdout",
            SimpleNamespace(buffer=tail_big, write=lambda s: None, flush=lambda: None),
        )
        await tail.run(
            Namespace(
                file=["gs://bkt/big.log"],
                bytes=None,
                lines="3",
                follow=False,
                F=False,
                pid=None,
                quiet=True,
                retry=False,
                sleep_interval=None,
                verbose=False,
                zero_terminated=False,
            )
        )
        assert tail_big.getvalue() == b"line-3997\nline-3998\nline-3999\n"
        # When panpath supports ranged streams, verify Range headers are used
        if any(h and "Range" in h for h in storage.range_headers):
            assert all(h and "Range" in h for h in storage.range_headers if h)

        # tail -f follow uses delta reads (offset=last_size) on updated panpath
        storage.blobs["follow.log"] = ("2026-01-01T00:00:00Z", b"alpha\n")
        storage.range_headers.clear()
        follow_buf = io.BytesIO()
        monkeypatch.setattr(
            "sys.stdout",
            SimpleNamespace(
                buffer=follow_buf, write=lambda s: None, flush=lambda: None
            ),
        )
        sleep_count = 0

        async def _fake_sleep(_dt: float) -> None:
            nonlocal sleep_count
            sleep_count += 1
            if sleep_count == 1:
                storage.blobs["follow.log"] = ("2026-01-01T00:00:01Z", b"alpha\nbeta\n")
            else:
                raise KeyboardInterrupt()

        monkeypatch.setattr("cloudsh.commands.tail.asyncio.sleep", _fake_sleep)
        follow_args = Namespace(
            file=["gs://bkt/follow.log"],
            bytes=None,
            lines="10",
            follow=True,
            F=False,
            max_unchanged_stats=1,
            pid=None,
            quiet=True,
            retry=False,
            sleep_interval="0.01",
            verbose=False,
            zero_terminated=False,
        )
        await tail._follow_cloud_file(
            PanPath("gs://bkt/follow.log"),
            follow_args,
            None,
            "gs://bkt/follow.log",
        )
        assert follow_buf.getvalue() == b"alpha\nbeta\n"
        if any(h and "Range" in h for h in storage.range_headers):
            assert storage.range_headers[-1] == {"Range": "bytes=6-"}

    async def test_cp_mv_t_flag_cli_markerless_and_update(self, tmp_path, fake_gcs):
        storage = fake_gcs(
            {
                "src/a.txt": ("2026-01-05T00:00:00Z", b"newer"),
                "src/b.txt": ("2026-01-05T00:00:00Z", b"bbb"),
                "dst_dir/existing.txt": ("2026-01-01T00:00:00Z", b"old"),
                "mv_dst/a.txt": ("2026-01-10T00:00:00Z", b"keep"),
            }
        )
        parser = create_parser()

        # mv -t DEST CLI parsing without positional DEST
        args_mv_cli = parser.parse_args(
            ["mv", "-t", "gs://bkt/mv_dst", "gs://bkt/src/a.txt"]
        )
        assert args_mv_cli.target_directory == "gs://bkt/mv_dst"
        assert args_mv_cli.DEST is None

        # cp -t DEST without trailing positional DEST
        args_cp = parser.parse_args(
            ["cp", "-t", "gs://bkt/out_t", "gs://bkt/src/a.txt", "gs://bkt/src/b.txt"]
        )
        assert args_cp.target_directory == "gs://bkt/out_t"
        assert args_cp.DEST is None
        await cp.run(args_cp)
        assert await PanPath("gs://bkt/out_t/a.txt").a_read_text() == "newer"
        assert await PanPath("gs://bkt/out_t/b.txt").a_read_text() == "bbb"

        # cp -r on markerless cloud directory
        await cp.run(
            Namespace(
                SOURCE=["gs://bkt/src"],
                DEST="gs://bkt/src_copy",
                recursive=True,
                interactive=False,
                force=False,
                no_clobber=False,
                verbose=False,
                preserve=False,
                target_directory=None,
                no_target_directory=False,
                parents=False,
            )
        )
        assert await PanPath("gs://bkt/src_copy/a.txt").a_read_text() == "newer"

        # mv -n handles missing target and multi-file skip; mv -u compares mtime
        await mv.run(
            Namespace(
                u=False,
                SOURCE=["gs://bkt/src_copy/a.txt"],
                DEST="gs://bkt/fresh_moved.txt",
                force=False,
                interactive=False,
                no_clobber=True,
                target_directory=None,
                no_target_directory=False,
                update=None,
                verbose=False,
            )
        )
        assert await PanPath("gs://bkt/fresh_moved.txt").a_read_text() == "newer"

        await mv.run(
            Namespace(
                u=False,
                SOURCE=["gs://bkt/src/a.txt", "gs://bkt/src/b.txt"],
                DEST=None,
                force=False,
                interactive=False,
                no_clobber=True,
                target_directory="gs://bkt/mv_dst",
                no_target_directory=False,
                update=None,
                verbose=False,
            )
        )
        assert await PanPath("gs://bkt/mv_dst/a.txt").a_read_text() == "keep"
        assert await PanPath("gs://bkt/mv_dst/b.txt").a_read_text() == "bbb"

        # mv -u on cloud paths compares timestamps without TypeError
        storage.blobs["fresh_moved.txt"] = ("2026-01-05T00:00:00Z", b"older_src")
        storage.blobs["mv_dst/a.txt"] = ("2026-08-01T00:00:00Z", b"keep")
        await mv.run(
            Namespace(
                u=True,
                SOURCE=["gs://bkt/fresh_moved.txt"],
                DEST="gs://bkt/mv_dst/a.txt",
                force=False,
                interactive=False,
                no_clobber=False,
                target_directory=None,
                no_target_directory=False,
                update=None,
                verbose=False,
            )
        )
        assert await PanPath(
            "gs://bkt/fresh_moved.txt"
        ).a_exists()  # skipped: target is newer
        assert await PanPath("gs://bkt/mv_dst/a.txt").a_read_text() == "keep"

        # Now make source newer than target -> mv -u replaces target
        storage.blobs["fresh_moved.txt"] = ("2026-09-01T00:00:00Z", b"newer_src")
        await mv.run(
            Namespace(
                u=True,
                SOURCE=["gs://bkt/fresh_moved.txt"],
                DEST="gs://bkt/mv_dst/a.txt",
                force=False,
                interactive=False,
                no_clobber=False,
                target_directory=None,
                no_target_directory=False,
                update=None,
                verbose=False,
            )
        )
        assert not await PanPath("gs://bkt/fresh_moved.txt").a_exists()
        assert await PanPath("gs://bkt/mv_dst/a.txt").a_read_text() == "newer_src"

    async def test_mkdir_cat_more_touch_sink_complete(
        self, tmp_path, fake_gcs, monkeypatch, capsys
    ):
        storage = fake_gcs(
            {"doc.txt": ("2026-01-01T00:00:00Z", b"one\n\ntwo\n\n\nthree\n")}
        )

        # mkdir -m 750, 000, 001 exact octal parsing
        assert mkdir._parse_mode("750") == 0o750
        assert mkdir._parse_mode("0o750") == 0o750
        assert mkdir._parse_mode("000") == 0
        assert mkdir._parse_mode("001") == 1
        d1 = tmp_path / "m750"
        d2 = tmp_path / "m001"
        await mkdir.run(
            Namespace(directory=[str(d1)], parents=False, mode="750", verbose=False)
        )
        await mkdir.run(
            Namespace(directory=[str(d2)], parents=False, mode="001", verbose=False)
        )
        assert d1.exists() and d2.exists()
        d2.chmod(0o755)

        # cat -b skips blank lines accurately without incrementing blank line numbers
        cat_out = io.BytesIO()
        monkeypatch.setattr(
            "sys.stdout", SimpleNamespace(buffer=cat_out, flush=lambda: None)
        )
        await cat.run(
            Namespace(
                file=["gs://bkt/doc.txt"],
                show_all=False,
                number_nonblank=True,
                e=False,
                show_ends=False,
                number=False,
                squeeze_blank=False,
                t=False,
                show_tabs=False,
                show_nonprinting=False,
            )
        )
        cat_txt = cat_out.getvalue().decode("utf-8")
        assert "     1\tone" in cat_txt
        assert "     2\ttwo" in cat_txt
        assert "     3\tthree" in cat_txt

        # touch does NOT send float {"updated": float} metadata
        await touch.run(
            Namespace(
                file=["gs://bkt/doc.txt"],
                a=False,
                m=False,
                no_create=False,
                date=None,
                reference=None,
                t=None,
                time=None,
            )
        )
        assert storage.set_metadata_payloads == []

        # sink defaults to 1 MiB chunks in TOML and sets upload_interval=0
        sink_args = create_parser("sink").parse_args(["sink", "gs://bkt/piped.bin"])
        assert sink_args.chunk_size == 1048576

        # more -u strips backspace overstrikes & ANSI formatting
        plain_out = io.BytesIO()
        monkeypatch.setattr(
            "sys.stdout",
            SimpleNamespace(buffer=plain_out, write=lambda s: None, flush=lambda: None),
        )
        monkeypatch.setattr(
            "sys.stdin",
            SimpleNamespace(
                isatty=lambda: False,
                buffer=io.BytesIO(b"_\x08H\x1b[1mi\x1b[0m\n"),
            ),
        )
        await more.run(
            Namespace(
                file=["-"],
                silent=False,
                no_pause=True,
                no_init=True,
                print_over=False,
                clean_print=False,
                squeeze=False,
                plain=True,
                lines=None,
            )
        )
        assert plain_out.getvalue() == b"Hi\n"

        # complete _scan_path recurses >2 levels and _update_cache creates parent dirs
        fake_gcs(
            {
                "tree/d1/d2/d3/leaf.txt": ("2026-01-01T00:00:00Z", b"leaf"),
                "tree/top.txt": ("2026-01-01T00:00:00Z", b"top"),
            }
        )
        scanned = [p async for p in complete._scan_path("gs://bkt/tree", depth=-1)]
        assert "gs://bkt/tree/d1/d2/d3/leaf.txt" in scanned

        # single-file scan has no debug prints
        capsys.readouterr()
        single = [p async for p in complete._scan_path("gs://bkt/tree/top.txt")]
        assert single == ["gs://bkt/tree/top.txt"]
        assert "GSPath(" not in capsys.readouterr().out

        # path_completer works with glob matches
        cache_p = PanPath(tmp_path / "nested" / "complete.cache")
        monkeypatch.setattr(complete, "COMPLETE_CACHE", cache_p)
        await complete._update_cache("gs://bkt/tree", scanned)
        assert await cache_p.a_exists()
        await cache_p.a_unlink()
        monkeypatch.setenv("CLOUDSH_COMPLETE_NO_FETCHING_INDICATOR", "1")
        matches = await complete.path_completer("gs://bkt/tree/to")
        assert "gs://bkt/tree/top.txt" in matches

        # sink on CloudPath sets chunk_size=1 MiB and upload_interval=0
        opened_kwargs: List[dict] = []

        class _FakeSinkHandle:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return None

            async def write(self, data: bytes) -> int:
                return len(data)

        monkeypatch.setattr(
            PanPath("gs://bkt/out.bin").__class__,
            "a_open",
            lambda self, **kw: opened_kwargs.append(kw) or _FakeSinkHandle(),
        )
        monkeypatch.setattr(
            "sys.stdin",
            SimpleNamespace(isatty=lambda: False, buffer=io.BytesIO(b"payload\n")),
        )
        await sink.run(
            Namespace(file="gs://bkt/out.bin", append=False, chunk_size=1048576)
        )
        assert opened_kwargs == [
            {"mode": "wb", "chunk_size": 1048576, "upload_interval": 0}
        ]

    def test_sync_path_completer_outside_loop(self) -> None:
        results = complete.sync_path_completer("")
        assert "gs://" in results and "s3://" in results and "az://" in results
