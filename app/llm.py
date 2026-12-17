"""Gọi Claude (Anthropic API) – dùng chung cho dịch và viết nội dung đăng."""
from __future__ import annotations

from . import config

# Chỉ các model này nhận tham số "fallbacks" (tự chuyển model khi bị từ chối);
# gửi tham số đó cho model khác (vd claude-sonnet-4-6) sẽ bị API báo lỗi.
_FALLBACK_PREFIX = ("claude-fable-5", "claude-mythos-5", "claude-opus-5", "claude-sonnet-5-5")


def ask(prompt: str, system: str = "", effort: str = "low", max_tokens: int = 16000) -> str:
    """Gửi 1 câu hỏi, trả về phần chữ Claude trả lời."""
    import anthropic
    client = anthropic.Anthropic(api_key=config.ANTHROPIC_API_KEY)
    model = config.CLAUDE_MODEL
    kw = {"model": model, "max_tokens": max_tokens, "messages": [{"role": "user", "content": prompt}]}
    if system:
        kw["system"] = system
    if not model.startswith("claude-haiku-4"):
        kw["output_config"] = {"effort": effort}
    if model.startswith(_FALLBACK_PREFIX):
        msg = client.beta.messages.create(betas=["server-side-fallback-2026-07-01"], fallbacks="default", **kw)
    else:
        msg = client.messages.create(**kw)
    if msg.stop_reason == "refusal":
        raise RuntimeError("Claude từ chối yêu cầu")
    if msg.stop_reason == "max_tokens":
        raise RuntimeError("Câu trả lời của Claude bị cắt giữa chừng (quá dài)")
    return "".join(b.text for b in msg.content if getattr(b, "type", "") == "text").strip()
