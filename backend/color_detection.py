"""Detect local page color while discounting small marginal scanlation marks."""

import math

VERSION = 2


def _thumb_size(w, h, limit=1024):
    if w <= limit and h <= limit:
        return None
    aspect = w / h
    if aspect <= 1.0:
        num = limit * aspect
        tw = max(
            min(math.floor(num), math.ceil(num), key=lambda n: abs(aspect - n / limit)),
            1,
        )
        th = limit
    else:
        num = limit / aspect
        tw = limit
        th = max(
            min(
                math.floor(num),
                math.ceil(num),
                key=lambda n: 0 if n == 0 else abs(aspect - limit / n),
            ),
            1,
        )
    return (tw, th)


def classify(image):
    import numpy as np
    from PIL import Image

    if image.mode in ("L", "1", "LA"):
        return {
            "color": False,
            "color_version": VERSION,
            "chroma": 0.0,
            "color_fraction": 0.0,
            "body_color_fraction": 0.0,
        }

    size = _thumb_size(image.width, image.height)
    if image.mode == "RGB":
        sample = (
            image.resize(size, Image.Resampling.LANCZOS, reducing_gap=2.0)
            if size is not None
            else image
        )
    elif image.mode == "RGBA":
        sample = (
            image.resize(size, Image.Resampling.LANCZOS, reducing_gap=2.0)
            if size is not None
            else image
        )
        background = Image.new("RGB", sample.size, "white")
        background.paste(sample, mask=sample.getchannel("A"))
        sample = background
    elif image.mode == "P":
        if "transparency" in image.info:
            sample = image.convert("RGBA")
            if size is not None:
                sample = sample.resize(size, Image.Resampling.LANCZOS, reducing_gap=2.0)
            background = Image.new("RGB", sample.size, "white")
            background.paste(sample, mask=sample.getchannel("A"))
            sample = background
        else:
            sample = image.convert("RGB")
            if size is not None:
                sample = sample.resize(size, Image.Resampling.LANCZOS, reducing_gap=2.0)
    else:
        sample = image.convert("RGB")
        if size is not None:
            sample = sample.resize(size, Image.Resampling.LANCZOS, reducing_gap=2.0)

    arr = np.asarray(sample, dtype=np.uint8)
    r, g, b = arr[:, :, 0], arr[:, :, 1], arr[:, :, 2]
    pmax = np.maximum(np.maximum(r, g), b)
    pmin = np.minimum(np.minimum(r, g), b)
    spread = pmax - pmin
    # Estimate mild scan tint from near-neutral paper, without neutralizing colored artwork.
    paper = (pmin >= 180) & (spread <= 12)
    if paper.mean() >= 0.5:
        g_paper = g[paper].astype(np.int16)
        off_r = int(np.median(r[paper].astype(np.int16) - g_paper))
        off_b = int(np.median(b[paper].astype(np.int16) - g_paper))
        if off_r or off_b:
            r16 = r.astype(np.int16) - off_r
            g16 = g.astype(np.int16)
            b16 = b.astype(np.int16) - off_b
            pmax = np.maximum(np.maximum(r16, g16), b16)
            pmin = np.minimum(np.minimum(r16, g16), b16)
            spread = pmax - pmin
    colored = spread >= 16
    if not colored.any():
        return {
            "color": False,
            "color_version": VERSION,
            "chroma": round(float(spread.mean()), 3),
            "color_fraction": 0.0,
            "body_color_fraction": 0.0,
        }
    h, w = colored.shape
    c = colored.astype(np.uint8)
    h_sum = c.copy()
    if w > 1:
        h_sum[:, 1:] += c[:, :-1]
        h_sum[:, :-1] += c[:, 1:]
    support = h_sum.copy()
    if h > 1:
        support[1:, :] += h_sum[:-1, :]
        support[:-1, :] += h_sum[1:, :]
    colored &= support >= min(3, h * w)
    dy, dx = int(h * 0.08), int(w * 0.08)
    core = colored[dy : h - dy, dx : w - dx]
    ink = pmin[dy : h - dy, dx : w - dx] < 245
    area = h * w
    body_count = int(core.sum())
    total_count = int(colored.sum())
    foreground = int(ink.sum())
    minimum = min(12, area * 0.1)
    color = (
        body_count >= max(minimum, area * 0.0008)
        or (body_count >= max(minimum, area * 0.0002) and body_count >= foreground * 0.03)
        or total_count >= max(minimum, area * 0.012)
    )
    return {
        "color": bool(color),
        "color_version": VERSION,
        "chroma": round(float(spread.mean()), 3),
        "color_fraction": round(total_count / area, 6),
        "body_color_fraction": round(body_count / area, 6),
    }
