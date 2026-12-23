"""Gọi Claude (Anthropic API) – dùng chung cho dịch và viết nội dung đăng."""
from __future__ import annotations

from . import config

# Chỉ các model này nhận tham số "fallbacks" (tự chuyển model khi bị từ chối);
# gửi tham số đó cho model khác (vd claude-sonnet-4-6) sẽ bị API báo lỗi.
_FALLBACK_PREFIX = ("claude-fable-5", "claude-mythos-5", "claude-opus-5", "claude-sonnet-5-5")


def ask(prompt: str, system: str = "", effort: str = "low", max_tokens: int = 16000) -> str:
    """Gửi 1 câu hỏi, trả về phần chữ Claude trả lời."""
    import anthropic
    client = anthropic.Anthropic(api_key=config.ANTHROPIC_API_KEY, max_retries=4, timeout=300)
    models = list(dict.fromkeys([config.CLAUDE_MODEL] + _BACKUP_MODELS))
    err = None
    for model in models:
        try:
            return _ask(client, model, prompt, system, effort, max_tokens)
        except (anthropic.NotFoundError, anthropic.PermissionDeniedError) as e:
            err = e   # tài khoản không dùng được model này -> thử model kế tiếp
        except anthropic.BadRequestError as e:
            if "model" not in str(e).lower():
                raise
            err = e
    raise err


# model dự phòng khi model chính không có trong tài khoản (khoá API cũ, gói giới hạn...)
_BACKUP_MODELS = ["claude-sonnet-4-6", "claude-haiku-4-5"]


def _ask(client, model, prompt, system, effort, max_tokens):
    kw = {"model": model, "max_tokens": max_tokens, "messages": [{"role": "user", "content": prompt}]}
    if system:
        kw["system"] = system
    # tham số effort báo lỗi trên Sonnet 4.5 / Haiku 4.5 và các model cũ hơn
    extra = {}
    if not model.startswith(("claude-haiku-4", "claude-sonnet-4-5", "claude-3")):
        # gửi qua extra_body: chạy được cả với thư viện anthropic bản cũ (Colab hay cài sẵn bản cũ)
        extra["output_config"] = {"effort": effort}
    if model.startswith(_FALLBACK_PREFIX):
        extra["fallbacks"] = "default"
        msg = client.messages.create(**kw, extra_body=extra,
                                     extra_headers={"anthropic-beta": "server-side-fallback-2026-07-01"})
    else:
        msg = client.messages.create(**kw, extra_body=extra or None)
    if msg.stop_reason == "refusal":
        raise RuntimeError("Claude từ chối yêu cầu")
    if msg.stop_reason == "max_tokens":
        raise RuntimeError("Câu trả lời của Claude bị cắt giữa chừng (quá dài)")
    return "".join(b.text for b in msg.content if getattr(b, "type", "") == "text").strip()
