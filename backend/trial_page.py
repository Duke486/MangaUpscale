"""Read or render a page without touching the production task cache."""

import argparse
import contextlib
import io
import json
import os
import sys
import zipfile
from pathlib import Path

from archive_pages import IMAGES, archive_entries
from cache_store import fast_page_metadata
from core.imaging import check_blank_result, natural, sha
from core.platform_win import single_gpu_mutex, source_signature
from core.rules import choose, page_scale, rules_for
from fileio import read_text_shared
from PIL import Image


def _folder_entries(source: Path):
    return sorted(
        (
            p
            for p in source.iterdir()
            if p.is_file() and not p.is_symlink() and p.suffix.lower() in IMAGES
        ),
        key=lambda p: natural(p.name),
    )


def _archive_image_entries(archive: zipfile.ZipFile, source: Path):
    return [
        entry
        for entry in archive_entries(archive, source.suffix.lower() == ".epub")
        if Path(entry.filename).suffix.lower() in IMAGES
    ]


def _read_page_bytes(source: Path, page_index: int) -> bytes:
    if source.is_dir():
        entries = _folder_entries(source)
        if not entries:
            raise ValueError("漫画中没有可预览的图片")
        return entries[page_index].read_bytes()
    with zipfile.ZipFile(source) as archive:
        entries = _archive_image_entries(archive, source)
        if not entries:
            raise ValueError("漫画中没有可预览的图片")
        return archive.read(entries[page_index])


def _save_png_atomic(image: Image.Image, destination: Path):
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    tmp = destination.with_name(f"{destination.name}.{os.getpid()}.tmp")
    try:
        image.save(tmp, format="PNG")
        tmp.replace(destination)
    except Exception:
        with contextlib.suppress(OSError):
            tmp.unlink(missing_ok=True)
        raise


class TrialRenderer:
    """Reusable renderer that keeps Engine, runtime.json, and model SHA checks warm."""

    def __init__(self, runtime_path: Path | None = None, engine=None):
        self.runtime_path = (
            Path(runtime_path)
            if runtime_path is not None
            else Path(__file__).resolve().parents[1] / "runtime.json"
        )
        self._engine = engine
        self._runtime = None
        self._runtime_sig = None
        self._verified_models: dict[tuple[str, int, int, str], bool] = {}

    def _get_runtime(self):
        from runtime_config import load_runtime

        s = self.runtime_path.stat()
        sig = (s.st_size, s.st_mtime_ns)
        if self._runtime is None or self._runtime_sig != sig:
            self._runtime = load_runtime(self.runtime_path)
            self._runtime_sig = sig
        return self._runtime

    def _verify_model(self, model: dict):
        expected = model.get("sha256")
        if not expected:
            return
        model_path = Path(model["path"])
        s = model_path.stat()
        key = (str(model_path), s.st_size, s.st_mtime_ns, expected)
        if self._verified_models.get(key):
            return
        if sha(model_path) != expected:
            raise ValueError("模型文件已变化")
        self._verified_models[key] = True

    def _get_engine(self, runtime: dict):
        if self._engine is None:
            from inference import Engine

            self._engine = Engine(resource_root=runtime.get("resource_root"))
        return self._engine

    def render(self, image, page, request, destination) -> str:
        mode = request["mode"]
        plan = {**request["plan"], "bw_mode": mode, "scale": 4, "color_scale": 2}
        if page_scale(page, plan) == 1:
            _save_png_atomic(image, Path(destination))
            return "passthrough"
        rule = choose(page, rules_for(mode))
        runtime = self._get_runtime()
        model = runtime["models"][rule["model"]]
        self._verify_model(model)
        is_color = bool(page["color"] or mode == "color")
        with single_gpu_mutex():
            engine = self._get_engine(runtime)
            result = engine.upscale(image, model, rule, is_color)
        check_blank_result(image, result, request["page"] + 1)
        _save_png_atomic(result, Path(destination))
        return "color" if is_color else "bw"

    def handle_daemon_request(self, request: dict) -> dict:
        source = Path(request["source"])
        if source_signature(source) != request["signature"]:
            raise ValueError("源漫画已变化，请重新检测")
        page_index = int(request["page"])
        data = _read_page_bytes(source, page_index)
        destination = Path(request["destination"])
        with Image.open(io.BytesIO(data)) as image:
            if not request.get("mode"):
                _save_png_atomic(image, destination)
                kind = "passthrough"
            else:
                kind = self.render(image, fast_page_metadata(data), request, destination)
        return {
            "kind": kind,
            "path": str(destination),
            "bytes": destination.stat().st_size,
        }


def run_daemon(renderer: TrialRenderer | None = None):
    ipc_out = sys.stdout
    sys.stdout = sys.stderr
    renderer = renderer or TrialRenderer()
    try:
        for raw_line in sys.stdin:
            line = raw_line.strip()
            if not line:
                continue
            req_id = None
            try:
                req = json.loads(line)
                if isinstance(req, dict):
                    req_id = req.get("id")
                res = renderer.handle_daemon_request(req)
                payload = {"id": req_id, "ok": True, **res}
            except Exception as exc:
                payload = {"id": req_id, "ok": False, "error": str(exc)}
            ipc_out.write(json.dumps(payload) + "\n")
            ipc_out.flush()
    finally:
        sys.stdout = ipc_out


def run_single(request_path: Path):
    request = json.loads(read_text_shared(request_path))
    source = Path(request["source"])
    if source_signature(source) != request["signature"]:
        raise ValueError("源漫画已变化，请重新检测")
    page = request.get("page")
    if source.is_dir():
        entries = _folder_entries(source)
        if page is None:
            print(json.dumps(len(entries)))
            return
        data = entries[page].read_bytes()
        if not request.get("mode"):
            thumbs = range(max(0, page - 2), min(len(entries), page + 3))
            for index in thumbs:
                path = request_path.with_name(f"thumb-{request['book']}-{index}.png")
                if path.exists():
                    continue
                try:
                    with Image.open(entries[index]) as thumb:
                        thumb.thumbnail((64, 80))
                        thumb.convert("RGB").save(path)
                except (OSError, ValueError):
                    continue
    else:
        with zipfile.ZipFile(source) as archive:
            entries = _archive_image_entries(archive, source)
            if page is None:
                print(json.dumps(len(entries)))
                return
            data = archive.read(entries[page])
            if not request.get("mode"):
                thumbs = range(max(0, page - 2), min(len(entries), page + 3))
                for index in thumbs:
                    path = request_path.with_name(f"thumb-{request['book']}-{index}.png")
                    if path.exists():
                        continue
                    try:
                        with archive.open(entries[index]) as stream, Image.open(stream) as thumb:
                            thumb.thumbnail((64, 80))
                            thumb.convert("RGB").save(path)
                    except (OSError, ValueError, zipfile.BadZipFile):
                        continue
    destination = request_path.with_name("image.png")
    request_path.with_name("image-info.json").write_text(
        json.dumps({"original_bytes": len(data)}), encoding="utf-8"
    )
    with Image.open(io.BytesIO(data)) as image:
        if not request.get("mode"):
            image.save(destination, format="PNG")
            return
        render(image, fast_page_metadata(data), request, destination)


def render(image, page, request, destination):
    kind = TrialRenderer().render(image, page, request, destination)
    print(kind)
    return kind


def main():
    from parent_guard import start

    start()
    parser = argparse.ArgumentParser()
    parser.add_argument("request", type=Path, nargs="?")
    parser.add_argument("--daemon", action="store_true")
    args = parser.parse_args()
    if args.daemon:
        run_daemon()
        return
    if args.request is None:
        parser.error("request is required unless --daemon is set")
    run_single(args.request)


if __name__ == "__main__":
    main()
