"""Check installed dependencies, model files, and GPU availability."""

from __future__ import annotations

import contextlib
import importlib.metadata
import json
import re
import sys
from pathlib import Path
from typing import Any

_DEPENDENCY_PACKAGES = (
    "Pillow",
    "numpy",
    "torch",
    "spandrel",
    "tensorrt_cu12",
)
_VERSION_RE = re.compile(r'^__version__\s*=\s*["\']([^"\']+)["\']', re.MULTILINE)


def _package_version(name: str) -> str | None:
    try:
        return importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        return None


def _detect_pyside6_version(root: Path) -> str | None:
    for candidate in ("PySide6", "PySide6-Essentials"):
        version = _package_version(candidate)
        if version:
            return version

    ui_runtime = root / "ui_runtime"
    if ui_runtime.is_dir():
        with contextlib.suppress(Exception):
            for dist in importlib.metadata.distributions(path=[str(ui_runtime)]):
                dist_name = (dist.metadata.get("Name") or "").lower()
                if dist_name in {"pyside6", "pyside6-essentials"} and dist.version:
                    return dist.version

        init_file = ui_runtime / "PySide6" / "__init__.py"
        if init_file.is_file():
            with contextlib.suppress(OSError):
                match = _VERSION_RE.search(init_file.read_text(encoding="utf-8", errors="ignore"))
                if match:
                    return match.group(1)

    module = sys.modules.get("PySide6")
    if module is not None:
        version = getattr(module, "__version__", None)
        if isinstance(version, str) and version:
            return version

    return None


def _probe_gpu() -> dict[str, Any]:
    gpu: dict[str, Any] = {
        "available": False,
        "name": None,
        "vram_gb": None,
        "cuda": None,
    }
    with contextlib.suppress(Exception):
        import torch

        gpu["cuda"] = getattr(torch.version, "cuda", None)
        if torch.cuda.is_available():
            props = torch.cuda.get_device_properties(0)
            gpu["available"] = True
            gpu["name"] = getattr(props, "name", None) or torch.cuda.get_device_name(0)
            total_memory = getattr(props, "total_memory", None)
            if total_memory is not None:
                gpu["vram_gb"] = round(total_memory / (1024**3), 1)
    return gpu


def collect_diagnostics(root: Path | None = None) -> dict[str, Any]:
    """Collect runtime, dependency, model, and GPU diagnostics as a JSON-safe dict."""
    resolved_root = Path(root).resolve() if root is not None else Path(__file__).resolve().parent
    if str(resolved_root) not in sys.path:
        sys.path.insert(0, str(resolved_root))

    from backend.runtime_config import load_runtime

    runtime_path = resolved_root / "runtime.json"
    runtime = load_runtime(runtime_path) if runtime_path.is_file() else {}

    dependencies: dict[str, str | None] = {
        package: _package_version(package) for package in _DEPENDENCY_PACKAGES
    }
    dependencies["PySide6"] = _detect_pyside6_version(resolved_root)

    models_cfg = runtime.get("models", {})
    model_files_present = {
        key: Path(value["path"]).is_file()
        for key, value in models_cfg.items()
        if isinstance(value, dict) and "path" in value
    }

    configured_python = runtime.get("python")
    configured_python_exists = bool(configured_python) and Path(configured_python).is_file()
    qt_runtime_exists = (resolved_root / "ui_runtime" / "PySide6" / "__init__.py").is_file()
    resource_root = runtime.get("resource_root", resolved_root)
    resource_root_exists = Path(resource_root).is_dir()

    gpu = _probe_gpu()
    ok = (
        bool(model_files_present)
        and all(model_files_present.values())
        and all(dependencies.values())
        and qt_runtime_exists
        and configured_python_exists
        and resource_root_exists
    )

    return {
        "python": sys.version.split()[0],
        "configured_python_exists": configured_python_exists,
        "qt_runtime_exists": qt_runtime_exists,
        "resource_root_exists": resource_root_exists,
        "dependencies": dependencies,
        "model_files_present": model_files_present,
        "gpu": gpu,
        "ok": ok,
    }


def main() -> int:
    report = collect_diagnostics()
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
