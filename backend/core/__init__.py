"""Self-contained v6 core primitives with zero legacy v5 dependencies."""

from .errors import ERROR_CODES, error_report
from .imaging import check_blank_result, natural, open_generated, sha, validate_member
from .platform_win import is_remote_path, keep_awake, single_gpu_mutex, source_signature
from .rules import choose, output_size, page_scale, rules_for

__all__ = [
    "ERROR_CODES",
    "check_blank_result",
    "choose",
    "error_report",
    "is_remote_path",
    "keep_awake",
    "natural",
    "open_generated",
    "output_size",
    "page_scale",
    "rules_for",
    "sha",
    "single_gpu_mutex",
    "source_signature",
    "validate_member",
]
