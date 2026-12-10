"""Gộp các lớp vẽ lên mọi khung hình khi xuất: câu hook, logo, chữ ký."""
from __future__ import annotations

from . import hookvideo, logo, signature


class Overlays:
    def __init__(self, layers):
        self.layers = layers

    def draw(self, frame, t):
        for ly in self.layers:
            ly.draw(frame, t)


def build(opts, W, H, niche: str = "", log=print):
    lg = logo.build(opts, W, H, niche, log)
    sig = signature.build(opts, W, H)
    hook = hookvideo.build_overlay(opts, W, H)
    if lg and sig and sig.pos == lg.pos and sig.effect in ("static", "breathe", "blink", "pop") and sig.pos != "center":
        gap = int(min(W, H) * 0.015)   # chữ ký cùng góc với logo -> đặt chữ ký sát trên (hoặc dưới) logo
        sig.dy = -(lg.h + gap) if sig.pos.startswith("bottom") else (lg.h + gap)
    if hook:
        log(f"  chèn câu hook {hook.sec:.0f} giây đầu: {opts.hook_text.strip()[:60]}")
    if lg:
        log(f"  chèn logo: {opts.logo if opts.logo != 'auto' else 'tự động theo chủ đề'} ({lg.pos})")
    if sig:
        log(f"  chèn chữ ký: {opts.wm_text} ({signature.EFFECTS[sig.effect]})")
    layers = [x for x in (hook, lg, sig) if x]
    return Overlays(layers) if layers else None
