"""In câu hook lên những giây đầu của video đã xuất (không cần xử lý lại từ đầu)."""
from __future__ import annotations

import subprocess
from pathlib import Path

from . import textstyle
from .utils import probe_video, run, video_encode_args

# vị trí theo tỉ lệ chiều cao, tránh vùng giao diện TikTok/Reels (trên cùng ~10%, dưới cùng ~25%)
POSITIONS = {"top": ("Phía trên", 0.17), "center": ("Giữa màn hình", 0.45), "lower": ("Phía dưới", 0.64)}


def _size(path):
    out = subprocess.check_output(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                                   "stream=width,height", "-of", "csv=p=0", str(path)], text=True)
    w, h = out.strip().split(",")[:2]
    return int(w), int(h)


def burn(src: Path, out: Path, text: str, preset="yellow_box", font="bevietnam", seconds=3.0, position="center",
         bg_mode="preset", bg_color=""):
    W, H = _size(src)
    st = textstyle.resolve_style(preset, "", bg_color, "", -1, bg_mode)
    size = max(20, int(W * 0.075))
    fnt, sz, lines = textstyle.fit_text(text.strip(), font, size, W * 0.88, 3, st)
    img = textstyle.render_text(lines, fnt, sz, st)
    png = out.with_suffix(".hook.png")
    img.save(png)
    seconds = max(1.0, min(8.0, float(seconds)))
    yr = POSITIONS.get(position, POSITIONS["center"])[1]
    y = max(0, int(H * yr - img.height / 2))
    fo = max(0.0, seconds - 0.35)
    # không hiện dần: khung hình đầu đã có câu hook (TikTok lấy khung đầu làm ảnh bìa)
    flt = (f"[1:v]format=rgba,fade=t=out:st={fo:.2f}:d=0.35:alpha=1[h];"
           f"[0:v][h]overlay=x=(W-w)/2:y={y}:enable='between(t,0,{seconds:.2f})'[v]")
    run(["ffmpeg", "-y", "-loglevel", "error", "-i", src, "-loop", "1", "-t", f"{seconds:.2f}", "-i", png,
         "-filter_complex", flt, "-map", "[v]", "-map", "0:a?", *video_encode_args("high", probe_video(src)["color"]),
         "-c:a", "copy", out])
    png.unlink(missing_ok=True)
    return out


class HookOverlay:
    """Câu hook vẽ trực tiếp lên những giây đầu khi xuất video (theo tab Câu hook trong Cài đặt).

    hook_position = "cover": tự bắt khung chữ có sẵn trong những giây đầu, đặt câu hook đè đúng chỗ đó,
    nền câu hook phủ kín khung chữ cũ; chữ Việt dịch của khung đó tạm ẩn trong lúc hiện hook.
    """

    def __init__(self, opts, W, H, info=None):
        import numpy as np
        self.sec = max(1.0, min(15.0, float(opts.hook_seconds)))
        self.hidden, self.hide_until, self.covered = set(), self.sec, False
        st = textstyle.resolve_style(opts.hook_preset or "yellow_box", opts.hook_text_color, opts.hook_bg_color, "", -1,
                                     opts.hook_bg_mode)
        size = max(20, int(W * min(0.14, max(0.03, opts.hook_size))))
        target = self._find_text(info, W, H) if opts.hook_position == "cover" else None
        min_w = min_h = 0
        max_w = W * 0.9
        if target is not None:
            x0, y0, x1, y1, trs = target
            pad = 0.012 * W
            min_w, min_h = min(W, (x1 - x0) + 2 * pad), min(H, (y1 - y0) + 2 * pad)
            max_w = max(max_w * 0.7, min_w)
            self.hidden = {id(t) for t in trs}
            self.covered = True
        fnt, sz, lines = textstyle.fit_text(opts.hook_text.strip(), opts.hook_font, size, max_w, 4, st)
        img = textstyle.render_text(lines, fnt, sz, st, min_w, min_h)
        arr = np.array(img)
        self.bgr = arr[..., [2, 1, 0]].astype(np.float32)
        self.a = arr[..., 3:4].astype(np.float32) / 255.0
        h, w = self.a.shape[:2]
        if target is not None:
            cx, cy = (target[0] + target[2]) / 2, (target[1] + target[3]) / 2
        else:
            pos = opts.hook_position if opts.hook_position in POSITIONS else "center"
            cx, cy = W / 2, H * POSITIONS[pos][1]
        self.x = int(max(0, min(W - w, cx - w / 2)))
        self.y = int(max(0, min(H - h, cy - h / 2)))

    def _find_text(self, info, W, H):
        """Khung chữ (tiêu đề / phụ đề) xuất hiện trong những giây đầu -> vùng cần che."""
        if not info:
            return None
        trs = [t for t in info.get("tracks", []) if not t.get("wm") and not t.get("absorbed")
               and t.get("t0", 0) < self.sec and t.get("t1", 0) > 0.2]
        if not trs:
            return None
        main = [t for t in trs if t.get("kind") != "scene"] or trs
        area = lambda t: (t["ref"][2] - t["ref"][0]) * (t["ref"][3] - t["ref"][1])  # noqa: E731
        main.sort(key=area, reverse=True)
        pick = [main[0]]
        for t in main[1:]:   # gộp các khung chữ sát nhau (tiêu đề nhiều dòng), không gộp chữ ở xa
            b, r = t["ref"], [min(p["ref"][i] for p in pick) if i < 2 else max(p["ref"][i] for p in pick) for i in range(4)]
            gap = max(b[1] - r[3], r[1] - b[3])
            if gap < 0.06 * H:
                pick.append(t)
        x0 = min(t["ref"][0] for t in pick); y0 = min(t["ref"][1] for t in pick)
        x1 = max(t["ref"][2] for t in pick); y1 = max(t["ref"][3] for t in pick)
        if (y1 - y0) > 0.5 * H:
            return None
        return float(x0), float(y0), float(x1), float(y1), pick

    def draw(self, frame, t):
        from .signature import _blend
        if t >= self.sec:
            return
        # hiện rõ NGAY từ khung hình đầu (TikTok/Facebook lấy khung đầu làm ảnh bìa), chỉ mờ dần lúc kết thúc
        k = min(1.0, (self.sec - t) / 0.35)
        if k > 0.01:
            _blend(frame, self.bgr, self.a * k, self.x, self.y)


def build_overlay(opts, W, H, info=None):
    if not getattr(opts, "hook_enabled", False) or not opts.hook_text.strip():
        return None
    return HookOverlay(opts, W, H, info)


# ---------------- Ảnh bìa mở đầu: 0,5 giây khung hình sạch chỉ có câu hook ----------------
INTRO_SECONDS = 0.5


def _hook_style(opts):
    return textstyle.resolve_style(opts.hook_preset or "yellow_box", opts.hook_text_color, opts.hook_bg_color, "", -1,
                                   opts.hook_bg_mode)


def _clean_time(info, end_t):
    """Mốc lấy khung hình làm bìa: quanh 85% thời lượng, chọn lúc không có chữ gốc nào trên hình."""
    tracks = [t for t in info.get("tracks", []) if not t.get("wm") and not t.get("absorbed")]
    fps = info.get("fps") or 30
    last = max(0.0, end_t - 2.0 / fps)
    for f in (0.85, 0.8, 0.9, 0.75, 0.7, 0.65, 0.6, 0.95, 0.55, 0.5, 0.45, 0.4):
        t = min(last, end_t * f)
        if not any(tr["t0"] - 0.3 <= t <= tr["t1"] + 0.3 for tr in tracks):
            return t
    return min(last, end_t * 0.85)


def intro_card(opts, W, H):
    """Câu hook cỡ lớn, nằm gọn trong vùng an toàn 1:1 chính giữa khung hình (ảnh vuông khi chia sẻ / lưới hồ sơ)."""
    import numpy as np
    st = _hook_style(opts)
    safe = min(W, H)
    size = max(24, int(W * min(0.16, max(0.05, opts.hook_size * 1.25))))
    img = None
    for _ in range(8):
        fnt, sz, lines = textstyle.fit_text(opts.hook_text.strip(), opts.hook_font, size, safe * 0.86, 4, st)
        img = textstyle.render_text(lines, fnt, sz, st)
        if img.height <= safe * 0.8 and img.width <= safe * 0.94:
            break
        size = int(size * 0.88)
    arr = np.array(img)
    h, w = arr.shape[:2]
    return {"bgr": arr[..., [2, 1, 0]].astype(np.float32), "a": arr[..., 3:4].astype(np.float32) / 255.0,
            "x": int(max(0, (W - w) / 2)), "y": int(max(0, (H - h) / 2))}


def intro_spec(opts, info, end_t):
    """Thông tin chèn ảnh bìa mở đầu (None nếu không bật câu hook hoặc tắt tuỳ chọn ảnh bìa)."""
    if not (getattr(opts, "hook_enabled", False) and opts.hook_text.strip() and getattr(opts, "hook_intro", True)):
        return None
    if not end_t or end_t < 1.5:
        return None
    return {"t": _clean_time(info, end_t), "seconds": INTRO_SECONDS, "card": intro_card(opts, info["W"], info["H"])}


def draw_intro(frame, card, dim=0.22):
    """Làm tối nhẹ khung hình cho câu hook nổi bật rồi vẽ câu hook vào giữa."""
    from .signature import _blend
    frame[:] = (frame.astype("float32") * (1 - dim)).astype("uint8")
    _blend(frame, card["bgr"], card["a"], card["x"], card["y"])
