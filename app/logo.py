"""Logo ở góc video (Thảo Mộc Dưỡng Sinh, Cùng Tập Yoga, hoặc logo riêng của bạn)."""
from __future__ import annotations

import re
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

from . import config
from .signature import POSITIONS, _blend

STATIC = Path(__file__).resolve().parent / "static" / "logos"
CUSTOM = config.DATA_DIR / "logos"
BUILTIN = {
    "thao-moc-duong-sinh": "Thảo Mộc Dưỡng Sinh (tròn, lá xanh)",
    "cung-tap-yoga-tron": "Cùng Tập Yoga (tròn, nền trắng)",
    "cung-tap-yoga": "Cùng Tập Yoga (không nền)",
}
# "auto": chọn logo theo chủ đề video
AUTO_BY_NICHE = {"tập luyện": "cung-tap-yoga-tron"}
AUTO_DEFAULT = "thao-moc-duong-sinh"


def list_logos():
    out = [{"id": "auto", "name": "Tự động theo chủ đề video", "url": None}]
    out += [{"id": k, "name": v, "url": f"/logos/{k}.png"} for k, v in BUILTIN.items()]
    if CUSTOM.exists():
        for p in sorted(CUSTOM.glob("*.png")):
            out.append({"id": "custom:" + p.name, "name": "Logo của bạn: " + p.stem, "url": f"/api/logos/{p.name}"})
    return out


def save_custom(filename: str, data: bytes, cut_white: bool = True) -> str:
    """Lưu logo tải lên thành PNG nền trong suốt (tuỳ chọn bỏ nền trắng), cắt sát, tối đa 512px."""
    import io
    try:
        im = Image.open(io.BytesIO(data)).convert("RGBA")
    except Exception as e:  # noqa: BLE001
        raise ValueError("File không phải ảnh hợp lệ") from e
    a = np.array(im).astype(np.int32)
    if cut_white:
        light = a[..., :3].min(2)
        cut = np.where(light >= 245, 0, np.where(light > 215, (245 - light) * 255 // 30, 255))
        a[..., 3] = np.minimum(a[..., 3], cut)
    im = Image.fromarray(a.astype(np.uint8))
    bb = im.getchannel("A").getbbox()
    if bb:
        im = im.crop(bb)
    im.thumbnail((512, 512), Image.LANCZOS)
    CUSTOM.mkdir(parents=True, exist_ok=True)
    stem = re.sub(r"[^\w\-]+", "_", Path(filename).stem)[:40] or "logo"
    p = CUSTOM / f"{stem}.png"
    im.save(p, optimize=True)
    return "custom:" + p.name


def resolve(logo_id: str, niche: str = "") -> Path | None:
    if logo_id == "auto" or not logo_id:
        logo_id = AUTO_BY_NICHE.get(niche, AUTO_DEFAULT)
    if logo_id.startswith("custom:"):
        p = CUSTOM / Path(logo_id[7:]).name
    else:
        p = STATIC / f"{Path(logo_id).name}.png"
    return p if p.exists() else None


class Logo:
    def __init__(self, path: Path, opts, W, H):
        self.W, self.H = W, H
        self.pos = opts.logo_pos if opts.logo_pos in POSITIONS else "bottom-right"
        self.opacity = min(1.0, max(0.1, opts.logo_opacity))
        side = max(24, int(min(W, H) * min(0.5, max(0.05, opts.logo_size))))
        im = Image.open(path).convert("RGBA")
        sc = side / max(im.width, im.height)
        im = im.resize((max(1, int(im.width * sc)), max(1, int(im.height * sc))), Image.LANCZOS)
        arr = np.array(im)
        self.bgr = arr[..., [2, 1, 0]].astype(np.float32)
        self.a = arr[..., 3:4].astype(np.float32) / 255.0
        self.h, self.w = self.a.shape[:2]
        self._place()

    def resize(self, k):
        """Thu nhỏ logo (k < 1) để không đè lên chữ của video."""
        import cv2
        w, h = max(8, int(self.w * k)), max(8, int(self.h * k))
        self.bgr = cv2.resize(self.bgr, (w, h), interpolation=cv2.INTER_AREA)
        self.a = cv2.resize(self.a, (w, h), interpolation=cv2.INTER_AREA)[..., None]
        self.h, self.w = h, w
        self._place()

    def _place(self):
        W, H = self.W, self.H
        m = int(min(W, H) * 0.035)
        x = {"left": m, "center": (W - self.w) // 2, "right": W - self.w - m}
        y = {"top": m, "center": (H - self.h) // 2, "bottom": H - self.h - m}
        v, hz = ("center", "center") if self.pos == "center" else self.pos.split("-")
        self.x, self.y = int(x[hz]), int(y[v])

    def draw(self, frame, t):
        _blend(frame, self.bgr, self.a * self.opacity, self.x, self.y)


def build(opts, W, H, niche: str = "", log=print):
    if not getattr(opts, "logo_enabled", False):
        return None
    p = resolve(opts.logo, niche)
    if p is None:
        log(f"  ⚠ không tìm thấy logo “{opts.logo}”, bỏ qua")
        return None
    return Logo(p, opts, W, H)
