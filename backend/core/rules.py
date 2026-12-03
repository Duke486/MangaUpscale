"""Canonical upscaling model selection rules and page sizing helpers."""

from __future__ import annotations


def rules_for(mode: str) -> list[dict]:
    color = {
        "color": True,
        "engine": "tensorrt",
        "model": "illustration-detail-fdat-m-2x",
        "tile": 256,
        "padding": 64,
    }
    if mode == "color":
        return [color, {**color, "color": False}]
    if mode == "flat":
        return [
            color,
            {
                "color": False,
                "engine": "waifu2x",
                "model": "flat-art-denoise2",
                "tile": 256,
                "batch_size": 1,
                "tta": False,
                "noise_level": 2,
            },
        ]
    heights = [1200, 1300, 1400, 1500, 1600, 1920, 2048]
    return [color] + [
        {
            "color": False,
            "engine": "spandrel",
            "height_min": 0 if i == 0 else (heights[i - 1] + h) // 2,
            "height_max": 999999 if i == len(heights) - 1 else (h + heights[i + 1]) // 2 - 1,
            "model": "manga-" + str(h),
            "tile": 384,
            "padding": 96,
        }
        for i, h in enumerate(heights)
    ]


def choose(page: dict, rules: list[dict]) -> dict:
    for r in rules:
        if r.get("color", page["color"]) != page["color"]:
            continue
        if (
            not r.get("height_min", 0)
            <= max(page["width"], page["height"])
            <= r.get("height_max", 10**9)
        ):
            continue
        return r
    raise ValueError("no_matching_rule")


def page_scale(page: dict, plan: dict) -> int:
    desired = (
        plan.get("color_scale", plan["scale"])
        if page["color"] or plan.get("bw_mode") == "color"
        else plan["scale"]
    )
    if plan.get("skip_above_recommended", False) and max(page["width"], page["height"]) > 2048:
        return 1
    if plan.get("page_height") is not None:
        return desired if max(page["width"], page["height"]) < plan["page_height"] else 1
    threshold = plan.get("page_threshold")
    if threshold is not None:
        w, h = page["width"], page["height"]
        ratio = (
            2752 / max(w, h)
            if plan.get("height_metric") == "long-edge"
            else round(min((2752 if w > h else 2064) / w, (2064 if w > h else 2752) / h), 3)
        )
        if ratio <= threshold:
            return 1
    return desired


def output_size(page: dict, plan: dict) -> tuple[int, int]:
    multiplier = page_scale(page, plan)
    return page["width"] * multiplier, page["height"] * multiplier
