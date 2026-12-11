"""Local loopback tests for resumable HTTP downloads in setup_client.py."""

import os
import re
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import setup_client

_RANGE_RE = re.compile(r"^bytes=(\d+)-(\d*)$")


class _FixtureServer:
    """Configurable local HTTP server for testing Range resume, 200 fallback, and mid-stream drops."""

    def __init__(
        self, payload: bytes, *, support_range: bool = True, drop_first_after: int | None = None
    ):
        self.payload = payload
        self.support_range = support_range
        self.drop_first_after = drop_first_after
        self.requests: list[dict] = []
        self._lock = threading.Lock()
        self._dropped_once = False

        owner = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format, *args):  # noqa: A002
                pass

            def do_GET(self):
                range_hdr = self.headers.get("Range")
                with owner._lock:
                    req_index = len(owner.requests)
                    owner.requests.append({"path": self.path, "range": range_hdr})
                    should_drop = (
                        owner.drop_first_after is not None
                        and not owner._dropped_once
                        and req_index == 0
                    )
                    if should_drop:
                        owner._dropped_once = True

                total = len(owner.payload)
                if owner.support_range and range_hdr:
                    match = _RANGE_RE.match(range_hdr.strip())
                    if match:
                        start = int(match.group(1))
                        end = int(match.group(2)) if match.group(2) else total - 1
                        if start >= total or end < start:
                            self.send_response(416)
                            self.send_header("Content-Range", f"bytes */{total}")
                            self.send_header("Content-Length", "0")
                            self.send_header("Connection", "close")
                            self.end_headers()
                            return
                        end = min(end, total - 1)
                        body = owner.payload[start : end + 1]
                        self.send_response(206)
                        self.send_header("Accept-Ranges", "bytes")
                        self.send_header("Content-Range", f"bytes {start}-{end}/{total}")
                        self.send_header("Content-Length", str(len(body)))
                        self.send_header("Connection", "close")
                        self.end_headers()
                        if should_drop:
                            cut = max(1, min(owner.drop_first_after, len(body) - 1))
                            self.wfile.write(body[:cut])
                            self.wfile.flush()
                            return
                        self.wfile.write(body)
                        self.wfile.flush()
                        return

                self.send_response(200)
                if owner.support_range:
                    self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Length", str(total))
                self.send_header("Connection", "close")
                self.end_headers()
                if should_drop:
                    cut = max(1, min(owner.drop_first_after, total - 1))
                    self.wfile.write(owner.payload[:cut])
                    self.wfile.flush()
                    return
                self.wfile.write(owner.payload)
                self.wfile.flush()

        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()

    @property
    def url(self) -> str:
        host, port = self._httpd.server_address
        return f"http://{host}:{port}/artifact.bin"

    def close(self):
        self._httpd.shutdown()
        self._httpd.server_close()
        self._thread.join(timeout=2.0)


class SetupClientFetchTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="manga-fetch-test-")
        self.root = Path(self.temp.name)
        # 512 KiB deterministic pseudo-random-like binary payload
        self.payload = bytes((i * 37 + (i >> 8) * 13) % 256 for i in range(512 * 1024))

    def tearDown(self):
        self.temp.cleanup()

    def test_fresh_download_byte_exact_and_skips_when_present(self):
        server = _FixtureServer(self.payload, support_range=True)
        try:
            dest = self.root / "model.bin"
            setup_client.fetch(server.url, dest, retries=3, timeout=15, backoff_base=0.01)

            self.assertTrue(dest.is_file())
            self.assertEqual(dest.read_bytes(), self.payload)
            self.assertFalse(dest.with_suffix(".bin.partial").exists())
            self.assertEqual(len(server.requests), 1)
            self.assertIsNone(server.requests[0]["range"])

            # Calling fetch again should skip without making another HTTP request
            setup_client.fetch(server.url, dest, retries=3, timeout=15, backoff_base=0.01)
            self.assertEqual(len(server.requests), 1)
        finally:
            server.close()

    def test_resumable_206_partial_content(self):
        server = _FixtureServer(self.payload, support_range=True)
        try:
            dest = self.root / "resumed.zip"
            partial = dest.with_suffix(".zip.partial")
            prefix_len = 180 * 1024
            partial.write_bytes(self.payload[:prefix_len])

            setup_client.fetch(server.url, dest, retries=3, timeout=15, backoff_base=0.01)

            self.assertTrue(dest.is_file())
            self.assertEqual(dest.read_bytes(), self.payload)
            self.assertFalse(partial.exists())
            self.assertEqual(len(server.requests), 1)
            self.assertEqual(server.requests[0]["range"], f"bytes={prefix_len}-")
        finally:
            server.close()

    def test_fallback_to_200_ok_when_range_ignored(self):
        server = _FixtureServer(self.payload, support_range=False)
        try:
            dest = self.root / "fallback.7z"
            partial = dest.with_suffix(".7z.partial")
            # Write stale/garbage partial bytes to verify truncation on 200 OK
            partial.write_bytes(b"STALE_PARTIAL_PREFIX" * 2048)

            setup_client.fetch(server.url, dest, retries=3, timeout=15, backoff_base=0.01)

            self.assertTrue(dest.is_file())
            self.assertEqual(dest.read_bytes(), self.payload)
            self.assertFalse(partial.exists())
            self.assertEqual(len(server.requests), 1)
            self.assertTrue(server.requests[0]["range"].startswith("bytes="))
        finally:
            server.close()

    def test_retry_after_mid_stream_drop_and_resume_to_completion(self):
        drop_at = 150 * 1024
        server = _FixtureServer(self.payload, support_range=True, drop_first_after=drop_at)
        try:
            dest = self.root / "flaky.bin"
            setup_client.fetch(server.url, dest, retries=4, timeout=15, backoff_base=0.01)

            self.assertTrue(dest.is_file())
            self.assertEqual(dest.read_bytes(), self.payload)
            self.assertFalse(dest.with_suffix(".bin.partial").exists())
            self.assertEqual(len(server.requests), 2)
            self.assertIsNone(server.requests[0]["range"])
            self.assertEqual(server.requests[1]["range"], f"bytes={drop_at}-")
        finally:
            server.close()

    def test_416_oversized_partial_restarts_cleanly(self):
        server = _FixtureServer(self.payload, support_range=True)
        try:
            dest = self.root / "oversized.bin"
            partial = dest.with_suffix(".bin.partial")
            partial.write_bytes(self.payload + b"EXTRA_GARBAGE")

            setup_client.fetch(server.url, dest, retries=3, timeout=15, backoff_base=0.01)

            self.assertTrue(dest.is_file())
            self.assertEqual(dest.read_bytes(), self.payload)
            self.assertEqual(len(server.requests), 2)
            self.assertIsNotNone(server.requests[0]["range"])
            self.assertIsNone(server.requests[1]["range"])
        finally:
            server.close()

    def test_download_mirror_env_optional_prefix(self):
        gh_url = "https://github.com/org/repo/releases/download/1.0/model.zip"
        other_url = "https://bootstrap.pypa.io/get-pip.py"
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("MANGA_DOWNLOAD_MIRROR", None)
            self.assertEqual(setup_client._resolve_download_url(gh_url), gh_url)
        with patch.dict(
            os.environ, {"MANGA_DOWNLOAD_MIRROR": "https://mirror.example.com/"}, clear=False
        ):
            self.assertEqual(
                setup_client._resolve_download_url(gh_url),
                "https://mirror.example.com/" + gh_url,
            )
            self.assertEqual(setup_client._resolve_download_url(other_url), other_url)

    def test_color_model_sha256_mismatch_is_rejected(self):
        import hashlib
        import json

        fake_root = self.root / "client"
        (fake_root / "runtime/tools").mkdir(parents=True)
        (fake_root / "dependencies.ok").write_text("ready", encoding="utf-8")
        (fake_root / "runtime/models").mkdir(parents=True)
        # Pre-populate non-color models so setup_client only processes the color group
        config = {
            "python": "runtime/python/python.exe",
            "models": {
                "manga-1200": {
                    "path": "runtime/models/m.pth",
                    "sha256": hashlib.sha256(b"m").hexdigest(),
                },
                "flat-art-denoise2": {
                    "path": "runtime/models/f.pth",
                    "sha256": hashlib.sha256(b"f").hexdigest(),
                },
                "illustration-detail-fdat-m-2x": {
                    "path": "runtime/models/color.onnx",
                    "onnx": "runtime/models/color.onnx",
                    "sha256": "0" * 64,
                },
            },
        }
        (fake_root / "runtime/models/m.pth").write_bytes(b"m")
        (fake_root / "runtime/models/f.pth").write_bytes(b"f")
        (fake_root / "runtime.json").write_text(json.dumps(config), encoding="utf-8")

        def fake_fetch(_url, dest):
            Path(dest).parent.mkdir(parents=True, exist_ok=True)
            Path(dest).write_bytes(b"fake-7z")

        def fake_check_output(_cmd, **_kw):
            return "Path = 2x_IllustrationJaNai_V3detail_FDAT_M_bf16.onnx\n"

        def fake_run(_cmd, stdout=None, check=False):
            stdout.write(b"tampered-onnx-bytes")

        with (
            patch.object(setup_client, "ROOT", fake_root),
            patch.object(setup_client, "fetch", side_effect=fake_fetch),
            patch.object(setup_client.subprocess, "check_output", side_effect=fake_check_output),
            patch.object(setup_client.subprocess, "run", side_effect=fake_run),
            self.assertRaises(RuntimeError) as ctx,
        ):
            setup_client.main()

        self.assertIn("模型校验失败", str(ctx.exception))
        self.assertFalse((fake_root / "runtime/models/color.onnx").exists())
        self.assertFalse((fake_root / "runtime/models/color.partial").exists())


if __name__ == "__main__":
    unittest.main()
