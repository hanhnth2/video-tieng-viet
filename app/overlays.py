"""Gộp các lớp vẽ lên mọi khung hình khi xuất: câu hook, logo, chữ ký."""
from __future__ import annotations

from . import hookvideo, logo, signature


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
    if lg and sig and sig.pos == lg.pos and sig.effect in ("static", "breathe", "blink", "pop") and sig.pos != "center":
        gap = int(min(W, H) * 0.015)   # chữ ký cùng góc với logo -> đặt chữ ký sát trên (hoặc dưới) logo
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
