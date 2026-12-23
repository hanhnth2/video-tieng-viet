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
    if getattr(opts, "hook_intro", True) and info is not None:
        return None   # dùng đoạn hook mở đầu riêng, không in câu hook đè lên video chính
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
    # không có lúc nào sạch chữ: chọn lúc vùng chữ phải xoá nhỏ nhất (ảnh bìa ít vết xoá nhất)
    def dirty(t):
        a = 0.0
        for tr in tracks:
            if tr["t0"] - 0.2 <= t <= tr["t1"] + 0.2 and not tr.get("skip"):
                b = tr["ref"]
                a += max(0.0, (b[2] - b[0]) * (b[3] - b[1]))
        return a
    cands = [min(last, end_t * k / 100) for k in range(30, 96, 5)]
    return min(cands, key=lambda t: (round(dirty(t) / 2000), abs(t / max(end_t, 1e-6) - 0.85)))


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


# ---------------- Đoạn hook mở đầu (như skill dựng tay) ----------------
# cảnh đẹp đã xoá chữ, zoom chậm, nhãn đỏ chữ HOA, 2–3 dòng chữ lớn viền đen (dòng 1 trắng, sau vàng),
# giọng đọc + hiệu ứng âm thanh. Khung hình đầu tiên đã hiện đủ chữ -> dùng làm ảnh bìa.
HOOK_MIN, HOOK_MAX, COVER_TRIM = 2.6, 4.5, 0.1
_SR = 44100


def hook_lines(text: str):
    """Tách câu hook thành 2–3 dòng (mỗi dòng ≤ ~22 ký tự). Người dùng xuống dòng thì giữ nguyên."""
    rows = [r.strip() for r in text.replace("\\n", "\n").split("\n") if r.strip()]
    if len(rows) >= 2:
        return rows[:3]
    # ưu tiên ngắt sau dấu câu (? ! . , :) cho mỗi dòng trọn ý
    import re as _re
    parts = [p.strip() for p in _re.split(r"(?<=[?!.,:…])\s+", text.strip()) if p.strip()]
    if 2 <= len(parts) <= 3 and all(len(p) <= 28 for p in parts):
        return parts
    if len(parts) >= 2 and len(parts[0]) <= 28:
        rest = " ".join(parts[1:])
        if len(rest) <= 24:
            return [parts[0], rest]
        w = rest.split()
        cut = min(range(1, len(w)), key=lambda i: max(len(" ".join(w[:i])), len(" ".join(w[i:]))), default=0)
        if cut and max(len(" ".join(w[:cut])), len(" ".join(w[cut:]))) <= 26:
            return [parts[0], " ".join(w[:cut]), " ".join(w[cut:])]
    words = text.split()
    if len(text) <= 22 or len(words) < 2:
        return [text.strip()]
    n = 2 if len(text) <= 44 else 3
    # chia đều số chữ mỗi dòng (không để 1–2 chữ lẻ loi ở dòng cuối)
    best = None
    import itertools
    for cuts in itertools.combinations(range(1, len(words)), n - 1):
        idx = (0,) + cuts + (len(words),)
        rows = [" ".join(words[idx[i]:idx[i + 1]]) for i in range(n)]
        score = max(len(r) for r in rows)
        if best is None or score < best[0]:
            best = (score, rows)
    return best[1]


def _arr(img):
    import numpy as np
    a = np.array(img.convert("RGBA"))
    return a[..., [2, 1, 0]].astype("float32"), a[..., 3:4].astype("float32") / 255.0


def _wav(path, sr=_SR):
    import numpy as np
    raw = subprocess.run(["ffmpeg", "-loglevel", "error", "-i", str(path), "-f", "f32le", "-ac", "1", "-ar", str(sr), "-"],
                         capture_output=True, check=True).stdout
    return np.frombuffer(raw, dtype=np.float32).copy()


def _sfx(kind, sr=_SR):
    import numpy as np
    if kind == "boom":
        t = np.arange(int(.7 * sr)) / sr
        return np.sin(2 * np.pi * (40 + 90 * np.exp(-t * 18)) * t) * np.exp(-t * 5) * 0.55
    n = int(0.5 * sr)
    noise, out = np.random.default_rng(3).standard_normal(n), np.zeros(n)
    for k, w in enumerate(np.linspace(60, 4, 8)):
        seg = slice(int(k * n / 8), int((k + 1) * n / 8))
        out[seg] = np.convolve(noise, np.ones(int(w)) / int(w), "same")[seg]
    out *= np.sin(np.pi * np.arange(n) / n) ** 2
    return out / (np.abs(out).max() + 1e-9) * 0.35


def clip_spec(opts, info, end_t, work: Path, bed_wav: Path | None = None, log=print):
    """Chuẩn bị đoạn hook mở đầu: chữ, giọng đọc, âm thanh, đoạn cảnh làm nền. None nếu không dùng."""
    import numpy as np
    if not (getattr(opts, "hook_enabled", False) and opts.hook_text.strip() and getattr(opts, "hook_intro", True)):
        return None
    if not end_t or end_t < HOOK_MIN + 1:
        return None
    W, H = info["W"], info["H"]
    k = W / 1080
    lines = hook_lines(opts.hook_text.strip())
    font_id = opts.hook_font or "anton"
    size = int(150 * k)
    while size > 40 * k:
        f = textstyle.load_font(font_id, size)
        if max(f.getlength(t) for t in lines) <= W * 0.86:
            break
        size -= 2
    cols = ["#FFFFFF"] + ["#FFDE00"] * (len(lines) - 1) if len(lines) > 1 else ["#FFDE00"]
    limgs = []
    for t, c in zip(lines, cols):
        st = {"fg": c, "stroke": ("#000000", 0.12)}
        limgs.append(_arr(textstyle.render_text([t], textstyle.load_font(font_id, size), size, st)))
    tag = None
    if getattr(opts, "hook_tag", "").strip():
        tsz = int(58 * k)
        st = {"fg": "#FFFFFF", "bg": "rect", "bg_color": "#EC1C40", "padx": 0.55, "pady": 0.28}
        tag = _arr(textstyle.render_text([opts.hook_tag.strip().upper()], textstyle.load_font(font_id, tsz), tsz, st))

    # giọng đọc câu hook (nhanh hơn một chút cho dứt khoát)
    vo = np.zeros(0, np.float32)
    if getattr(opts, "hook_voice", True):
        try:
            from . import voices
            mp3 = voices.synth(" ".join(lines), opts.voice, work / "hook_vo.mp3", speed=1.15)
            vo = _wav(mp3)
            nz = np.where(np.abs(vo) > 0.01)[0]
            if len(nz):
                vo = vo[max(0, nz[0] - 800): nz[-1] + 1600]
            vo = vo / (np.abs(vo).max() + 1e-9) * 0.89
        except Exception as e:  # noqa: BLE001
            log(f"  không tạo được giọng đọc câu hook: {str(e)[:80]}")
            vo = np.zeros(0, np.float32)
    secs = min(HOOK_MAX, max(HOOK_MIN, 0.25 + len(vo) / _SR + 0.35))
    room = secs - 0.6
    if len(vo) / _SR > room > 0:   # đọc dài quá thì tăng tốc cho vừa
        tmp = work / "hook_vo_raw.wav"
        import wave
        with wave.open(str(tmp), "wb") as w:
            w.setnchannels(1); w.setsampwidth(2); w.setframerate(_SR)
            w.writeframes((vo * 32767).astype(np.int16).tobytes())
        fac = min(2.0, len(vo) / _SR / room)
        fast = work / "hook_vo_fast.wav"
        run(["ffmpeg", "-y", "-loglevel", "error", "-i", tmp, "-af", f"atempo={fac:.3f}", fast])
        vo = _wav(fast)

    # đoạn cảnh làm nền: ưu tiên quãng giữa video, ít chữ gốc nhất (chữ gốc vẫn được xoá)
    t0 = _clean_time(info, end_t)
    t0 = max(0.0, min(t0, end_t - secs - 0.2))

    # âm thanh: nhạc nền nhỏ + tiếng "bùm" mở màn + giọng đọc + tiếng "vút" chuyển cảnh
    n = int(secs * _SR)
    mix = np.zeros(n + _SR, np.float32)

    def add(a, t, g=1.0):
        i0 = int(t * _SR)
        L = max(0, min(len(a), len(mix) - i0))
        mix[i0:i0 + L] += a[:L] * g
    if bed_wav and Path(bed_wav).exists():
        bed = _wav(bed_wav)
        seg = bed[int(t0 * _SR):int(t0 * _SR) + n]
        seg = np.pad(seg, (0, n - len(seg)))
        fl = int(.15 * _SR)
        fade = np.ones(n, np.float32)
        fade[:fl] = np.linspace(0, 1, fl)
        fade[-fl:] = np.linspace(1, .6, fl)
        rms = float(np.sqrt(np.mean(seg ** 2))) + 1e-6
        add(seg * fade * min(0.3, 0.06 / rms), 0)
    add(_sfx("boom"), 0)
    add(_sfx("whoosh"), max(0, secs - .45), .9)
    if len(vo):
        add(vo, 0.25)
    import wave
    a_path = work / "hook_audio.wav"
    with wave.open(str(a_path), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(_SR)
        w.writeframes((np.clip(mix[:n], -1, 1) * 32767).astype(np.int16).tobytes())

    # bố cục: nhãn đỏ + các dòng chữ quanh 40% chiều cao (trong vùng an toàn, tránh giao diện TikTok)
    gap = int(size * 1.28)
    tag_h = tag[1].shape[0] if tag else 0
    ytop = int(H * 0.40 - (tag_h + (30 * k if tag else 0) + gap * len(limgs)) / 2)
    pos = []
    if tag:
        pos.append((tag, W / 2, ytop + tag_h / 2))
    y = ytop + tag_h + (30 * k if tag else 0)
    for li in limgs:
        pos.append((li, W / 2, y + gap / 2))
        y += gap
    yy, xx = np.mgrid[0:H, 0:W]
    vig = np.clip(1 - 0.55 * (((xx - W / 2) / (W * .75)) ** 2 + ((yy - H * .45) / (H * .7)) ** 2), .35, 1)
    log(f"  đoạn hook mở đầu {secs:.1f} giây: {' / '.join(lines)}"
        + (f" [{opts.hook_tag.strip().upper()}]" if tag else "") + (" + giọng đọc" if len(vo) else ""))
    return {"clip": True, "t": t0, "seconds": secs, "audio": a_path, "items": pos,
            "dim": (vig * 0.72).astype("float32")[..., None], "trim": COVER_TRIM, "offset": secs - COVER_TRIM}


def draw_clip(frame, spec, t):
    """1 khung của đoạn hook: zoom chậm, làm tối + vignette, chữ 'thở' nhẹ, chớp trắng ở cuối."""
    import cv2
    import numpy as np
    from .signature import _blend
    H, W = frame.shape[:2]
    secs = spec["seconds"]
    z = 1.0 + 0.10 * (t / secs)
    cw, ch = int(W / z), int(H / z)
    x0, y0 = (W - cw) // 2, (H - ch) // 2
    img = cv2.resize(frame[y0:y0 + ch, x0:x0 + cw], (W, H), interpolation=cv2.INTER_LINEAR)
    img = (img.astype(np.float32) * spec["dim"]).astype(np.uint8)
    s = 1.0 + 0.035 * np.sin(np.pi * min(1.0, t / secs))
    for (bgr, a), cx, cy in spec["items"]:
        if abs(s - 1) > 1e-3:
            h, w = a.shape[:2]
            nw, nh = max(1, int(w * s)), max(1, int(h * s))
            bgr = cv2.resize(bgr, (nw, nh), interpolation=cv2.INTER_LINEAR)
            a = cv2.resize(a, (nw, nh), interpolation=cv2.INTER_LINEAR)[..., None]
        h, w = a.shape[:2]
        _blend(img, bgr, a, int(cx - w / 2), int(cy - h / 2))
    if t > secs - 0.12:
        k = min(1.0, (t - (secs - 0.12)) / 0.12) * 0.8
        img = (img.astype(np.float32) * (1 - k) + 255 * k).astype(np.uint8)
    frame[:] = img


# ---------------- Claude tự viết câu hook (khi bật hook mà để trống) ----------------
_HOOK_RULES = """Viết HOOK mở đầu cho video ngắn TikTok/Reels tiếng Việt, dựa trên nội dung video bên dưới.
- "tag": nhãn đỏ, cụm danh từ VIẾT HOA, 2–5 chữ.
- "lines": 2–3 dòng, mỗi dòng ≤ 22 ký tự. Dòng 1 là vấn đề / câu hỏi chạm nỗi đau người xem; dòng 2–3 là lời hứa / giải pháp.
- Cả câu đọc lên trong ≤ 3,5 giây. Hấp dẫn nhưng KHÔNG hứa chữa bệnh, không phóng đại quá nội dung gốc.
- Xưng hô thân mật với người xem (bạn / chị em), không dùng "tôi".
Ví dụ đã được duyệt:
- Tập mông: tag "4 ĐỘNG TÁC VÀNG"; lines ["Mông lép, hông lõm?", "Chỉ cần 1 dây", "kháng lực!"]
- Sữa bí đỏ: tag "MẸO ĐẸP DA"; lines ["Không cần yến sào", "da vẫn mịn màng", "nhờ món này!"]
- Vung tay sau ăn: tag "EO THON MỖI NGÀY"; lines ["Bụng mỡ, eo bánh mì?", "Sau bữa ăn", "làm ngay 100 cái!"]
- Giãn lưng cho vợ: tag "GIÃN LƯNG CỰC ĐÃ"; lines ["Chồng thương vợ", "nhất định phải biết", "động tác này!"]
- Thức uống đẹp da: tag "BÍ QUYẾT DA CĂNG BÓNG"; lines ["Da khô, xỉn màu,", "trang điểm mốc nền?", "Uống ngay món này!"]
Chỉ trả về JSON: {"tag": "...", "lines": ["...", "..."]}"""


_FALLBACK_TAG = {"sport": "BÀI TẬP TẠI NHÀ", "wellness": "MẸO DƯỠNG SINH", "food": "MÓN NGON DỄ LÀM",
                 "general": "XEM NGAY"}


def fallback_hook(info, segs_vi, channel="general"):
    """Không có Claude: lấy TIÊU ĐỀ đã dịch của video (chữ to nhất xuất hiện sớm, không phải phụ đề/nhãn nhỏ)
    làm câu hook; không có tiêu đề thì lấy câu thoại đầu tiên. Trả về (tag, text) hoặc None."""
    import re
    W = info.get("W") or 1080
    best = None
    for tr in info.get("tracks", []):
        vi = str(tr.get("vi") or "").strip()
        if (tr.get("wm") or tr.get("skip") or tr.get("erase_only") or tr.get("vertical") or tr.get("sub_cy")
                or not vi or len(vi) < 8 or len(vi) > 70):
            continue
        b = tr["ref"]
        score = tr.get("line_h", 0) * (1.6 if tr["t0"] < 3.0 else 1.0) * (1.3 if (b[2] - b[0]) > 0.4 * W else 1.0)
        if best is None or score > best[0]:
            best = (score, vi)
    text = best[1] if best else next((v.strip() for v in segs_vi if v and 8 <= len(v.strip()) <= 70), "")
    text = re.sub(r"\s+", " ", text).strip(" .,;:-–")
    if not text:
        return None
    return _FALLBACK_TAG.get(channel, "XEM NGAY"), text + ("" if text[-1] in "!?" else "!")


def auto_hook(texts, channel="general", log=print):
    """(tag, câu hook nhiều dòng) do Claude viết từ chữ trên hình + lời thoại tiếng Việt. Lỗi/không có key -> None."""
    import json
    import re
    from . import config, llm
    body = "\n".join(t for t in texts if t)[:3000]
    if not body.strip() or not getattr(config, "ANTHROPIC_API_KEY", ""):
        return None
    try:
        out = llm.ask(f"{_HOOK_RULES}\n\nChủ đề kênh: {channel}\nNội dung video (đã dịch):\n{body}", effort="low",
                      max_tokens=2000)
        m = re.search(r"\{.*\}", out, re.S)
        d = json.loads(m.group(0))
        lines = [str(x).strip() for x in d.get("lines", []) if str(x).strip()][:3]
        if not lines:
            return None
        return str(d.get("tag", "")).strip().upper()[:40], "\n".join(lines)
    except Exception as e:  # noqa: BLE001
        log(f"  không tự viết được câu hook: {str(e)[:100]}")
        return None
