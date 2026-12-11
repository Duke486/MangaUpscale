"""Install dependencies and fetch models from their upstream releases."""

import hashlib
import http.client
import json
import math
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CHUNK_SIZE = 256 * 1024
PROGRESS_INTERVAL_S = 0.5
_TRANSIENT_HTTP_CODES = frozenset({408, 429, 500, 502, 503, 504})
_CONTENT_RANGE_RE = re.compile(r"^bytes\s+(?:(\d+)-(\d+)|\*)/(\d+|\*)$", re.IGNORECASE)


def _resolve_download_url(url: str) -> str:
    """Apply optional MANGA_DOWNLOAD_MIRROR prefix for GitHub release downloads."""
    mirror = os.environ.get("MANGA_DOWNLOAD_MIRROR", "").strip()
    if mirror and url.startswith("https://github.com/"):
        prefix = mirror.rstrip("/") + "/"
        if not url.startswith(prefix):
            return prefix + url
    return url


def _parse_content_range(header: str | None):
    """Parse an HTTP Content-Range header into (start, end, total) integers or None."""
    if not header:
        return None, None, None
    match = _CONTENT_RANGE_RE.match(header.strip())
    if not match:
        return None, None, None
    start = int(match.group(1)) if match.group(1) is not None else None
    end = int(match.group(2)) if match.group(2) is not None else None
    total = int(match.group(3)) if match.group(3) != "*" else None
    return start, end, total


def _format_eta(seconds: float | None) -> str:
    if seconds is None or seconds < 0 or not math.isfinite(seconds):
        return "--:--"
    whole = int(round(seconds))
    if whole >= 3600:
        return f"{whole // 3600}:{(whole % 3600) // 60:02d}:{whole % 60:02d}"
    return f"{whole // 60:02d}:{whole % 60:02d}"


def _print_progress(
    downloaded: int,
    total: int | None,
    speed_bps: float,
    *,
    final: bool = False,
    is_tty: bool = False,
):
    dl_mb = downloaded / (1024 * 1024)
    speed_mb = max(0.0, speed_bps) / (1024 * 1024)
    if total and total > 0:
        total_mb = total / (1024 * 1024)
        pct = min(100.0, downloaded * 100.0 / total)
        eta = (max(0, total - downloaded) / speed_bps) if speed_bps > 0 else None
        line = (
            f"  {dl_mb:7.2f} / {total_mb:7.2f} MB ({pct:5.1f}%)"
            f"  {speed_mb:5.2f} MB/s  ETA {_format_eta(eta)}"
        )
    else:
        line = f"  {dl_mb:7.2f} MB  {speed_mb:5.2f} MB/s"

    if is_tty:
        sys.stdout.write("\r" + line.ljust(74) + ("\n" if final else ""))
    else:
        sys.stdout.write(line + "\n")
    sys.stdout.flush()


def fetch(url, destination, retries=4, timeout=120, backoff_base=2.0):
    """Download url to destination with HTTP Range resume, live progress, and retries."""
    destination = Path(destination)
    if destination.is_file():
        return
    destination.parent.mkdir(parents=True, exist_ok=True)
    resolved_url = _resolve_download_url(url)
    temporary = destination.with_suffix(destination.suffix + ".partial")
    is_tty = bool(getattr(sys.stdout, "isatty", lambda: False)())
    max_attempts = max(1, int(retries))

    print("Downloading:", resolved_url, flush=True)
    last_error = None

    for attempt in range(max_attempts):
        offset = temporary.stat().st_size if temporary.is_file() else 0
        headers = {"User-Agent": "MangaUpscale-Setup/1.0"}
        if offset > 0:
            headers["Range"] = f"bytes={offset}-"
        request = urllib.request.Request(resolved_url, headers=headers)
        printed_progress = False
        try:
            with urllib.request.urlopen(request, timeout=timeout) as source:
                status = getattr(source, "status", None) or source.getcode()
                cl_raw = source.headers.get("Content-Length")
                content_length = (
                    int(cl_raw.strip())
                    if (cl_raw is not None and cl_raw.strip().isdigit())
                    else None
                )
                cr_start, _, cr_total = _parse_content_range(source.headers.get("Content-Range"))

                if status == 206 and offset > 0:
                    if cr_start is not None and cr_start != offset:
                        if cr_start == 0:
                            offset = 0
                            mode = "wb"
                            expected_chunk_len = content_length
                            expected_total = cr_total if cr_total is not None else content_length
                        else:
                            temporary.unlink(missing_ok=True)
                            raise OSError(
                                f"Unexpected Content-Range start {cr_start} (expected {offset})"
                            )
                    else:
                        mode = "ab"
                        expected_chunk_len = content_length
                        if cr_total is not None:
                            expected_total = cr_total
                        elif content_length is not None:
                            expected_total = offset + content_length
                        else:
                            expected_total = None
                else:
                    offset = 0
                    mode = "wb"
                    expected_chunk_len = content_length
                    expected_total = content_length

                written_this_attempt = 0
                downloaded = offset
                start_time = time.monotonic()
                last_report = start_time

                with temporary.open(mode) as target:
                    while True:
                        chunk = source.read(CHUNK_SIZE)
                        if not chunk:
                            break
                        target.write(chunk)
                        n = len(chunk)
                        written_this_attempt += n
                        downloaded += n
                        now = time.monotonic()
                        if now - last_report >= PROGRESS_INTERVAL_S:
                            elapsed = max(1e-6, now - start_time)
                            _print_progress(
                                downloaded,
                                expected_total,
                                written_this_attempt / elapsed,
                                final=False,
                                is_tty=is_tty,
                            )
                            printed_progress = True
                            last_report = now
                    target.flush()

                if expected_chunk_len is not None and written_this_attempt != expected_chunk_len:
                    raise OSError(
                        f"Incomplete download: expected {expected_chunk_len} bytes, "
                        f"received {written_this_attempt}"
                    )
                actual_size = temporary.stat().st_size
                if expected_total is not None and actual_size != expected_total:
                    raise OSError(
                        f"Download size mismatch: expected {expected_total} bytes, got {actual_size}"
                    )

                elapsed = max(1e-6, time.monotonic() - start_time)
                _print_progress(
                    actual_size,
                    expected_total if expected_total is not None else actual_size,
                    written_this_attempt / elapsed,
                    final=True,
                    is_tty=is_tty,
                )
                temporary.replace(destination)
                return

        except urllib.error.HTTPError as exc:
            last_error = exc
            try:
                if is_tty and printed_progress:
                    sys.stdout.write("\n")
                    sys.stdout.flush()
                if exc.code == 416 and offset > 0:
                    temporary.unlink(missing_ok=True)
                    if attempt + 1 < max_attempts:
                        print(
                            f"Range rejected (HTTP 416), restarting from 0 "
                            f"(attempt {attempt + 2}/{max_attempts})...",
                            flush=True,
                        )
                        continue
                    raise
                if exc.code not in _TRANSIENT_HTTP_CODES:
                    raise
            finally:
                exc.close()
        except (urllib.error.URLError, http.client.HTTPException, TimeoutError, OSError) as exc:
            last_error = exc
            if is_tty and printed_progress:
                sys.stdout.write("\n")
                sys.stdout.flush()

        if attempt + 1 >= max_attempts:
            raise last_error

        delay = backoff_base * (2**attempt)
        print(
            f"Download interrupted ({last_error}); retrying in {delay:.1f}s "
            f"(attempt {attempt + 2}/{max_attempts})...",
            flush=True,
        )
        time.sleep(delay)


def main():
    cache = ROOT / "downloads"
    cache.mkdir(exist_ok=True)
    pip_index_url = os.environ.get("MANGA_PIP_INDEX_URL", "").strip()
    torch_index_url = (
        os.environ.get("MANGA_TORCH_INDEX_URL", "").strip()
        or "https://download.pytorch.org/whl/cu128"
    )
    if not (ROOT / "dependencies.ok").exists():
        try:
            import pip  # noqa: F401
        except ImportError:
            script = cache / "get-pip.py"
            fetch("https://bootstrap.pypa.io/get-pip.py", script)
            subprocess.run([sys.executable, str(script)], check=True)
        subprocess.run(
            [
                sys.executable,
                "-m",
                "pip",
                "install",
                "torch==2.11.0",
                "torchvision==0.26.0",
                "--index-url",
                torch_index_url,
            ],
            check=True,
        )
        pip_cmd = [
            sys.executable,
            "-m",
            "pip",
            "install",
            "PySide6==6.12.0",
            "Pillow==13.0.0",
            "numpy==2.4.6",
            "spandrel==0.4.2",
            "tensorrt-cu12==10.9.0.34",
            "timm",
            "einops",
            "packaging",
            "pyyaml",
            "requests",
            "tqdm",
        ]
        if pip_index_url:
            pip_cmd.extend(["--index-url", pip_index_url])
        subprocess.run(pip_cmd, check=True)
        (ROOT / "dependencies.ok").write_text("ready")
    config = json.loads((ROOT / "runtime.json").read_text(encoding="utf-8"))
    archives = [
        (
            "manga",
            "https://github.com/the-database/MangaJaNai/releases/download/1.0.0/MangaJaNai_V1_ModelsOnly.zip",
        ),
        (
            "color",
            "https://github.com/the-database/MangaJaNai/releases/download/3.0.0/IllustrationJaNai_V3_ONNX_bf16.7z",
        ),
        (
            "flat",
            "https://github.com/nagadomi/nunif/releases/download/0.0.0/waifu2x_pretrained_models_20250502.zip",
        ),
    ]
    for group, url in archives:
        models = [
            (key, model)
            for key, model in config["models"].items()
            if (
                key.startswith("manga-")
                if group == "manga"
                else key
                == ("flat-art-denoise2" if group == "flat" else "illustration-detail-fdat-m-2x")
            )
        ]
        if all((ROOT / model["path"]).is_file() for _, model in models):
            continue
        archive = cache / url.rsplit("/", 1)[-1]
        fetch(url, archive)
        if group == "color":
            seven = ROOT / "runtime/tools/7z.exe"
            listing = subprocess.check_output(
                [str(seven), "l", "-slt", str(archive)], text=True, encoding="utf-8"
            )
            names = [line[7:] for line in listing.splitlines() if line.startswith("Path = ")]
            candidates = [
                name
                for name in names
                if "2x_IllustrationJaNai_V3detail_FDAT_M" in Path(name).name
                and name.endswith(".onnx")
            ]
            if not candidates:
                raise RuntimeError("官方模型包中没有找到 FDAT M 2× ONNX 模型")
            name = sorted(candidates)[0]
            target = ROOT / models[0][1]["path"]
            target.parent.mkdir(parents=True, exist_ok=True)
            partial = target.with_suffix(".partial")
            with partial.open("wb") as output:
                subprocess.run(
                    [str(seven), "x", "-so", str(archive), name], stdout=output, check=True
                )
            actual_sha256 = hashlib.sha256(partial.read_bytes()).hexdigest()
            expected_sha256 = models[0][1].get("sha256")
            if expected_sha256 and actual_sha256 != expected_sha256:
                partial.unlink(missing_ok=True)
                raise RuntimeError("模型校验失败：" + target.name)
            partial.replace(target)
            models[0][1]["sha256"] = actual_sha256
        else:
            with zipfile.ZipFile(archive) as source:
                for _, model in models:
                    target = ROOT / model["path"]
                    candidates = [
                        name for name in source.namelist() if Path(name).name == target.name
                    ]
                    if group == "flat":
                        candidates = [
                            name
                            for name in candidates
                            if "swin_unet/art/" in name.replace("\\", "/")
                        ]
                    if len(candidates) != 1:
                        raise RuntimeError("无法唯一定位官方模型：" + target.name)
                    data = source.read(candidates[0])
                    if hashlib.sha256(data).hexdigest() != model["sha256"]:
                        raise RuntimeError("模型校验失败：" + target.name)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(data)
        (ROOT / "runtime.json").write_text(
            json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    (ROOT / "client-ready.ok").write_text("ready")


if __name__ == "__main__":
    main()
