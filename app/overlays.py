"""Gộp các lớp vẽ lên mọi khung hình khi xuất: câu hook, logo, chữ ký."""
from __future__ import annotations

from . import hookvideo, logo, signature


def _text_rects(info):
    """Khung chữ Việt sẽ hiện lâu trong video (tiêu đề cố định...) -> logo/chữ ký tránh đè lên."""
    if not info:
        return []
    dur = max(1e-3, (info.get("trim_at") or 0) or max([t["t1"] for t in info.get("tracks", [])] or [1]))
    out = []
    for tr in info.get("tracks", []):
        if tr.get("wm") or tr.get("erase_only") or tr.get("absorbed") or tr.get("skip"):
            continue
        if tr["t1"] - tr["t0"] >= 0.3 * dur:
            r = [float(v) for v in tr["ref"]]
            pad = tr.get("line_h", r[3] - r[1]) * 0.6   # chữ Việt có thể dài hơn, xuống 2 dòng
            out.append([r[0], r[1] - pad, r[2], r[3] + pad])
    return out


def _shrink_logo(lg, busy, W, H):
    def hit():
        r = (lg.x, lg.y, lg.x + lg.w, lg.y + lg.h)
        return [b for b in busy if r[0] < b[2] and b[0] < r[2] and r[1] < b[3] and b[1] < r[3]]
    hits = hit()
    if not hits:
        return
    top = lg.pos.startswith("top")
    gap = int(min(W, H) * 0.01)
    room = (min(b[1] for b in hits) - gap - lg.y) if top else (lg.y + lg.h - max(b[3] for b in hits) - gap)
    k = max(0.55, min(1.0, room / max(1, lg.h)))
    if k < 0.98:
        lg.resize(k)


class Overlays:
    def __init__(self, layers, hidden=None, hide_until=0.0, hide_all=False):
        self.layers = layers
        self.hide_all = hide_all   # đang hiện câu hook -> ẩn hết chữ Việt dịch cho khung hình gọn
        self.hidden, self.hide_until = hidden or set(), hide_until   # khung chữ Việt tạm ẩn (đang bị câu hook che)

    def draw(self, frame, t):
        for ly in self.layers:
            ly.draw(frame, t)


def build(opts, W, H, niche: str = "", log=print, info=None):
    lg = logo.build(opts, W, H, niche, log)
    sig = signature.build(opts, W, H)
    hook = hookvideo.build_overlay(opts, W, H, info)
    busy = _text_rects(info)
    if lg and busy and lg.pos != "center":
        _shrink_logo(lg, busy, W, H)
    if lg and sig and sig.pos == lg.pos and sig.effect in ("static", "breathe", "blink", "pop") and sig.pos != "center":
        gap = int(min(W, H) * 0.015)
        side_ok = lg.w + gap + sig.w + 2 * sig.m <= W * 0.98
        if side_ok and not sig.pos.endswith("center"):
            # chữ ký cùng góc với logo -> đặt ngay cạnh logo (cùng một hàng, không lấn xuống tiêu đề)
            sig.dx = (lg.w + gap) if sig.pos.endswith("left") else -(lg.w + gap)
            sig.dy = (lg.h - sig.h) // 2
        else:
            sig.dy = -(lg.h + gap) if sig.pos.startswith("bottom") else (lg.h + gap)
    if hook:
        log(f"  chèn câu hook {hook.sec:.0f} giây đầu: {opts.hook_text.strip()[:60]}"
            + (" (che khung chữ có sẵn)" if hook.covered else ""))
    if lg:
        log(f"  chèn logo: {opts.logo if opts.logo != 'auto' else 'tự động theo chủ đề'} ({lg.pos})")
    if sig:
        log(f"  chèn chữ ký: {opts.wm_text} ({signature.EFFECTS[sig.effect]})")
    layers = [x for x in (lg, sig, hook) if x]   # câu hook vẽ sau cùng: nằm trên logo/chữ ký, không bị đè
    if not layers:
        return None
    return Overlays(layers, hook.hidden if hook else None, hook.hide_until if hook else 0.0, hide_all=bool(hook))
