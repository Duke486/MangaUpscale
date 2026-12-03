"""Canonical structured error codes and exception reporting."""

from __future__ import annotations

import os
import traceback
from pathlib import Path

try:
    from control import Stopped
except ImportError:
    from backend.control import Stopped


ERROR_CODES = {
    "source_directory_changed",
    "output_directory_changed",
    "output_overlaps_input",
    "output_name_collision",
    "insufficient_disk_space",
    "source_prefix_changed",
    "source_changed_during_copy",
    "input_unavailable",
    "job_input_changed",
    "local_paths_inside_input",
    "no_supported_pages_or_archives",
    "archive_has_no_pages",
    "invalid_epub",
    "unsupported_epub_image",
    "duplicate_zip_names",
    "unsafe_member",
    "source_or_stage_changed",
    "model_changed",
    "target_exists",
    "invalid_archive_selection",
    "another_janai_task_is_running",
    "no_matching_rule",
    "unexpected_blank_page",
}


def error_report(error: BaseException) -> dict:
    return {
        "state": "stopped" if isinstance(error, Stopped) else "failed",
        "error_type": type(error).__name__,
        "code": str(error) if str(error) in ERROR_CODES else "processing_failed",
        "errno": getattr(error, "errno", None),
        "winerror": getattr(error, "winerror", None),
        "page": getattr(error, "page", None),
        "frames": [
            {"module": Path(f.filename).name, "function": f.name, "line": f.lineno}
            for f in traceback.extract_tb(error.__traceback__)
        ],
        "pid": os.getpid(),
    }
