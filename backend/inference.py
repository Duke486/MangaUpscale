import numpy as np
from control import check


class Engine:
    def __init__(self, resource_root=None):
        self.resource_root = resource_root
        self.active = None
        self.model = None
        self.trt = None

    def upscale(self, image, model, rule, color):
        if rule.get("engine") == "tensorrt":
            return self.trt_upscale(image, model, rule, color)
        if self.trt is not None:
            self.trt = None
            __import__("gc").collect()
            __import__("torch").cuda.empty_cache()
        if rule.get("engine") == "waifu2x":
            return self.flat_upscale(image, model, rule, color)
        import gc

        import torch
        from PIL import Image
        from spandrel import ModelLoader

        if rule.get("engine", "spandrel") != "spandrel":
            raise ValueError("unsupported_engine")
        precision = model.get("precision", "float32")
        dtype = {"float32": torch.float32, "float16": torch.float16, "bfloat16": torch.bfloat16}[
            precision
        ]
        key = (model["path"], precision)
        if key != self.active:
            if self.model is not None:
                self.model = None
                gc.collect()
                torch.cuda.empty_cache()
            torch.set_num_threads(4)
            torch.backends.cuda.matmul.allow_tf32 = False
            torch.backends.cudnn.allow_tf32 = False
            torch.backends.cudnn.benchmark = True
            self.model = ModelLoader().load_from_file(model["path"]).eval().cuda()
            if self.model.scale != 4:
                raise ValueError("model_is_not_native_4x")
            if precision == "float16" and not self.model.supports_half:
                raise ValueError("fp16_unsupported")
            if precision == "bfloat16" and not self.model.supports_bfloat16:
                raise ValueError("bf16_unsupported")
            self.model.model.to(dtype=dtype)
            if model.get("channels_last", False):
                self.model.model.to(memory_format=torch.channels_last)
            self.active = key
        core = int(rule.get("tile", 192 if color else 384))
        pad = int(rule.get("padding", 64 if color else 96))
        if not 32 <= core <= 2048 or not 16 <= pad <= 512:
            raise ValueError("invalid_tile_parameters")
        rgb = image if image.mode == "RGB" else image.convert("RGB")
        a = np.array(rgb, dtype=np.uint8)
        h, w = a.shape[:2]
        channels_last = bool(model.get("channels_last", False))
        if "batch_size" in rule:
            batch_size = max(1, int(rule["batch_size"]))
        else:
            batch_size = 2
            try:
                free_vram, _ = torch.cuda.mem_get_info()
                if free_vram >= 8 * 1024**3:
                    batch_size = 4
                elif free_vram >= 3 * 1024**3:
                    batch_size = 2
                else:
                    batch_size = 1
            except Exception:
                pass
        groups = {}
        for y in range(0, h, core):
            ye = min(y + core, h)
            y0, y1 = max(y - pad, 0), min(ye + pad, h)
            for x in range(0, w, core):
                xe = min(x + core, w)
                x0, x1 = max(x - pad, 0), min(xe + pad, w)
                groups.setdefault((y1 - y0, x1 - x0), []).append((y, ye, x, xe, y0, y1, x0, x1))
        with torch.inference_mode():
            src_gpu = (
                torch.from_numpy(a)
                .to("cuda", non_blocking=True)
                .permute(2, 0, 1)
                .unsqueeze(0)
                .to(torch.float32)
                .div_(255.0)
            )
            if dtype != torch.float32:
                src_gpu = src_gpu.to(dtype=dtype)
            out_gpu = torch.empty((h * 4, w * 4, 3), device="cuda", dtype=torch.uint8)
            all_finite = torch.tensor(True, device="cuda")
            for shape_tiles in groups.values():
                idx = 0
                count = len(shape_tiles)
                while idx < count:
                    check()
                    bs = min(batch_size, count - idx)
                    chunk = shape_tiles[idx : idx + bs]
                    t = pred = None
                    try:
                        if bs == 1:
                            _, _, _, _, y0, y1, x0, x1 = chunk[0]
                            t = src_gpu[:, :, y0:y1, x0:x1]
                        else:
                            t = torch.cat(
                                [
                                    src_gpu[:, :, y0:y1, x0:x1]
                                    for _, _, _, _, y0, y1, x0, x1 in chunk
                                ],
                                dim=0,
                            )
                        if channels_last:
                            t = t.contiguous(memory_format=torch.channels_last)
                        else:
                            t = t.contiguous()
                        pred = self.model(t)
                        for i, (y, ye, x, xe, y0, _y1, x0, _x1) in enumerate(chunk):
                            v = pred[
                                i,
                                :,
                                (y - y0) * 4 : (ye - y0) * 4,
                                (x - x0) * 4 : (xe - x0) * 4,
                            ]
                            all_finite &= torch.isfinite(v).all()
                            # FP16 represents all integers 0..255 with zero rounding error; avoid redundant .float() cast for fp16 tiles!
                            if v.dtype == torch.float16:
                                q = v.clamp(0, 1).mul_(255.0).round_().byte().permute(1, 2, 0)
                            else:
                                q = (
                                    v.float()
                                    .clamp_(0, 1)
                                    .mul_(255)
                                    .round_()
                                    .byte()
                                    .permute(1, 2, 0)
                                )
                            out_gpu[y * 4 : ye * 4, x * 4 : xe * 4] = q
                        del t, pred
                        idx += bs
                    except torch.cuda.OutOfMemoryError:
                        del t, pred
                        if bs <= 1:
                            raise
                        torch.cuda.empty_cache()
                        batch_size = max(1, bs // 2)
            del src_gpu
            if not bool(all_finite.item()):
                del out_gpu
                raise ValueError("nonfinite_output")
            out = out_gpu.cpu().numpy()
            del out_gpu
        result = Image.fromarray(out)
        return result if color else result.convert("L")

    def flat_upscale(self, image, model, rule, color):
        import gc
        import sys
        from pathlib import Path

        import torch
        from PIL import Image

        root = model["nunif_root"]
        if root not in sys.path:
            sys.path.insert(0, root)
        from waifu2x.utils import Waifu2x

        noise = int(rule.get("noise_level", -1))
        method = "noise_scale4x" if noise >= 0 else "scale4x"
        key = (model["path"], "waifu2x", method, noise)
        if self.active != key:
            if self.model is not None:
                self.model = None
                gc.collect()
                torch.cuda.empty_cache()
            self.model = Waifu2x(str(Path(model["path"]).parent), [0])
            self.model.load_model(method, noise)
            self.active = key
        check()
        rgb = image if image.mode == "RGB" else image.convert("RGB")
        a = np.array(rgb, dtype=np.uint8)
        device = self.model.device
        tile_size = rule.get("tile", 256)
        batch_size = max(1, int(rule.get("batch_size", 2)))
        with torch.inference_mode():
            x = (
                torch.from_numpy(a)
                .to(device=device, non_blocking=True)
                .permute(2, 0, 1)
                .float()
                .div_(255.0)
            )
            while True:
                try:
                    result, _ = self.model.convert(
                        x,
                        None,
                        method,
                        noise,
                        tile_size=tile_size,
                        batch_size=batch_size,
                        tta=False,
                        enable_amp=True,
                        output_device=device,
                    )
                    break
                except torch.cuda.OutOfMemoryError:
                    if batch_size <= 1:
                        raise
                    torch.cuda.empty_cache()
                    batch_size = max(1, batch_size // 2)
            del x
            check()
            pixels = (
                result.float()
                .clamp_(0, 1)
                .mul_(255)
                .round_()
                .byte()
                .permute(1, 2, 0)
                .contiguous()
                .cpu()
                .numpy()
            )
            del result
        im = Image.fromarray(pixels)
        return im if color else im.convert("L")

    def trt_upscale(self, image, model, rule, color):
        import gc
        from pathlib import Path

        import torch
        from janai_trt import Engine as TensorEngine

        emit = getattr(self, "emit", lambda event: None)
        if self.trt is None:
            self.model = None
            self.active = None
            gc.collect()
            torch.cuda.empty_cache()
            self.trt = TensorEngine(
                Path(self.resource_root)
                if self.resource_root
                else Path(__file__).resolve().parent.parent,
                emit,
            )
        check()
        return self.trt.upscale(image, model, rule, color)
