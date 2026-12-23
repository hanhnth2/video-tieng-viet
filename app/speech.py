"""Giọng nói: nhận dạng tiếng Trung -> dịch -> lồng tiếng Việt khớp thời gian."""
from __future__ import annotations

import json
import re
import threading
import wave
from pathlib import Path

import numpy as np

from . import config, voices
from .utils import has_audio, probe_duration, run

CJK = re.compile(r"[一-鿿]")
_whisper = {}
_whisper_lock = threading.Lock()


# ---------------- Nhận dạng giọng ----------------
_force_cpu = False
CUDA_ERR = ("cublas", "cudnn", "cuda", "libcu", "cannot be loaded", "no kernel image")


def _preload_cuda_libs():
    """Nạp sẵn libcublas/libcudnn từ gói pip nvidia-*-cu12 (Colab đôi khi thiếu đúng bản CUDA 12)."""
    import ctypes
    import glob
    import os
    dirs = []
    for mod in ("nvidia.cublas.lib", "nvidia.cudnn.lib", "nvidia.cuda_runtime.lib"):
        try:
            m = __import__(mod, fromlist=["_"])
            dirs += list(getattr(m, "__path__", []))
        except Exception:  # noqa: BLE001
            pass
    loaded = 0
    for d in dirs:
        for pat in ("libcudart.so.12*", "libcublasLt.so.12*", "libcublas.so.12*", "libcudnn*.so.9*"):
            for f in sorted(glob.glob(os.path.join(d, pat))):
                try:
                    ctypes.CDLL(f, mode=ctypes.RTLD_GLOBAL)
                    loaded += 1
                except OSError:
                    pass
    return loaded


def _get_whisper(size: str):
    global _force_cpu
    from faster_whisper import WhisperModel
    key = size + ("@cpu" if _force_cpu else "")
    with _whisper_lock:
        if key not in _whisper:
            if not _force_cpu:
                try:
                    n = _preload_cuda_libs()
                    if n:
                        print(f"Đã nạp {n} thư viện CUDA 12 từ pip")
                    import ctranslate2
                    if ctranslate2.get_cuda_device_count() > 0:
                        _whisper[key] = WhisperModel(size, device="cuda", compute_type="float16")
                    else:
                        _force_cpu = True
                except Exception as e:  # noqa: BLE001
                    print("Whisper GPU lỗi, chuyển CPU:", str(e)[:150])
                    _force_cpu = True
            if _force_cpu:
                key = size + "@cpu"
                if key not in _whisper:
                    import os
                    _whisper[key] = WhisperModel(size, device="cpu", compute_type="int8",
                                                 cpu_threads=os.cpu_count() or 4)
        return _whisper[key]


def _load_wav(p):
    with wave.open(str(p), "rb") as w:
        raw = w.readframes(w.getnframes())
    return np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0


def _run_transcribe(model, audio):
    with _whisper_lock:  # 1 model dùng chung, tránh chạy song song trên cùng GPU
        segs, _ = model.transcribe(audio, language="zh", vad_filter=True,
                                   initial_prompt="以下是普通话的句子。")
        return list(segs)   # lỗi thiếu thư viện CUDA thường chỉ xuất hiện ở bước này


def transcribe(wav: Path, size: str, log=print):
    global _force_cpu
    audio = _load_wav(wav)
    try:
        segs = _run_transcribe(_get_whisper(size), audio)
    except Exception as e:  # noqa: BLE001
        if _force_cpu or not any(k in str(e).lower() for k in CUDA_ERR):
            raise
        log(f"  GPU lỗi ({str(e)[:90]}), chuyển sang CPU – sẽ chậm hơn")
        _force_cpu = True
        segs = _run_transcribe(_get_whisper(size), audio)
    return [(s.start, s.end, s.text.strip()) for s in segs if s.text.strip()]


# ---------------- Dịch ----------------
_cache_lock = threading.Lock()
_CACHE_FILE = config.CACHE_DIR / "translations.json"

# Quy tắc chung cho mọi kênh: ngôi xưng, độ dài câu, không dịch bừa tên thương hiệu.
_BASE_RULES = """QUY TẮC BẮT BUỘC:
1. Ngôi xưng: người nói xưng "mình"; gọi người xem là {you}. TUYỆT ĐỐI không dùng "tôi", "anh", "chị ấy", "cô ấy", "anh ấy", "ông", "bà" để chỉ người nói hoặc người xem, kể cả khi bản gốc dùng 我/你/她/他.
2. Lời thoại (type="speech") sẽ được lồng tiếng: câu Việt ngắn gọn, tự nhiên như người Việt nói, độ dài gần bằng câu gốc để đọc kịp thời gian. Bỏ từ đệm thừa.
3. Chữ trên hình (type="screen") là tiêu đề/phụ đề in lên video: rút gọn tối đa 6–8 chữ (tiếng), giữ ý chính, không dấu chấm cuối câu.
4. Lời thoại và chữ trên hình nói về cùng một thứ thì dùng CÙNG một từ (thuật ngữ thống nhất trong cả video).
5. Dùng đúng từ điển thuật ngữ bên dưới, không tự dịch khác.
6. Tên thương hiệu (nồi, máy, gia vị, mỹ phẩm, cửa hàng...) không dịch từng chữ thành từ vô nghĩa (vd 幸福锅 KHÔNG dịch "nồi hạnh phúc", 莲花 KHÔNG dịch "Liên Hoa"): gọi theo loại sản phẩm ("cái nồi này", "loại gia vị này") hoặc giữ phiên âm Latinh.
7. Không hứa hẹn chữa bệnh, giảm cân thần tốc, cam kết hiệu quả y tế; nói nhẹ nhàng ("hỗ trợ", "giúp cơ thể dễ chịu hơn").
8. Không thêm, không bỏ câu; mỗi id trả đúng một bản dịch.
9. Chữ Trung được máy nhận dạng (đọc chữ trên hình / nghe giọng) nên có thể SAI chữ đồng âm hoặc nét gần giống (vd 柜子 thực ra là 跪姿, 凹陶 là 凹陷): đoán chữ đúng theo ngữ cảnh cả video rồi mới dịch, không dịch theo chữ sai.
10. Chỉ dịch sang tiếng Việt, không để sót chữ Hán, không thêm phiên âm hay chú thích trong ngoặc."""

# Từ điển thuật ngữ: (mẫu tiếng Trung – có thể là biểu thức chính quy, tiếng Việt)
CHANNEL_PROMPTS = {
    "general": {
        "name": "Tổng hợp",
        "you": '"bạn" hoặc "mọi người"',
        "prompt": "Kênh video ngắn tổng hợp (mẹo hay, đời sống). Giọng văn gần gũi, vui vẻ, rõ ràng.",
        "glossary": [],
    },
    "sport": {
        "name": "Thể thao (Yoga · Giãn cơ)",
        "you": '"bạn" hoặc "mọi người"',
        "prompt": ("Kênh Thể thao/Yoga/Giãn cơ. Giọng huấn luyện viên năng lượng, dứt khoát, khích lệ "
                   "(\"cố lên nào\", \"giữ thêm chút nữa\"). Hướng dẫn động tác ngắn, rõ từng bước, đúng nhịp thở."),
        "glossary": [
            ("相扑深蹲", "squat sumo"),
            ("跪姿外展", "quỳ mở hông"),
            ("跪姿屈髋", "quỳ gập hông"),
            ("跪姿臀推", "quỳ đẩy hông"),
            ("臀桥", "cầu mông"),
            ("平板支撑", "plank"),
            ("骨盆前倾", "nghiêng khung chậu trước"),
            ("臀腿分界线", "ranh giới mông – đùi"),
            ("大肚腩", "bụng mỡ"),
            ("水桶腰", "eo bánh mì"),
            ("妈妈臀", "mông xệ sau sinh"),
            ("甩起来", "Vung lên!"),
            ("姐妹们", "chị em"),

            ("鲨鱼线", "cơ liên sườn"), ("巧克力腹肌", "cơ bụng săn chắc"), ("八块腹肌", "bụng 8 múi"),
            ("代偿", "chịu lực thay"), ("核心", "cơ lõi"), ("拉伸", "giãn cơ"), ("深呼吸", "hít thở sâu"),
            ("呼气", "thở ra"), ("吸气", "hít vào"), ("坚持", "giữ tư thế"), ("肩颈", "cổ vai gáy"),
            ("骨盆", "khung chậu"), (r"(\d+)\s*组", r"\1 hiệp"),
        ],
    },
    "wellness": {
        "name": "Dưỡng sinh (Trà · Thực dưỡng)",
        "you": '"chị em", "mọi người" hoặc "bạn"',
        "prompt": ("Kênh Dưỡng sinh/Trà thảo mộc/Thực dưỡng. Giọng nữ ấm áp, nhẹ nhàng, chậm rãi như chia sẻ với "
                   "chị em. Dùng đúng tên vị thuốc, thảo mộc theo cách gọi Đông y Việt Nam."),
        "glossary": [
            ("银耳", "nấm tuyết"),
            ("莲子", "hạt sen"),
            ("山药", "hoài sơn"),
            ("百合", "bách hợp"),
            ("糯薏米", "ý dĩ nếp"),
            ("小米", "hạt kê"),
            ("花生", "đậu phộng"),
            ("黑芝麻", "mè đen"),
            ("破壁机", "máy làm sữa hạt"),
            ("豆浆", "sữa đậu nành"),
            ("燕窝", "yến sào"),
            ("卡粉", "mốc nền"),
            ("橘子皮", "da sần vỏ cam"),
            ("漂亮水", "nước “xinh đẹp”"),
            ("姐妹们", "chị em"),
            ("小本本记好了", "Ghi chú lại ngay nhé!"),
            ("非医疗建议", "không thay thế tư vấn y tế"),
            ("仅供参考", "chỉ mang tính tham khảo"),

            ("红枣", "táo đỏ"), ("枸杞", "kỷ tử"), ("黄芪", "hoàng kỳ"), ("麦冬", "mạch môn"), ("桂圆", "long nhãn"),
            ("陈皮", "trần bì"), ("茯苓", "phục linh"), ("薏米", "ý dĩ"), ("黑豆", "đậu đen"), ("糙米", "gạo lứt"),
            ("冰糖", "đường phèn"), ("香油", "dầu mè"), ("麻油", "dầu mè"), ("南杏仁", "hạnh nhân ngọt"),
            ("祛湿", "trừ ẩm"), ("气血", "khí huyết"), ("脾胃", "tỳ vị"),
        ],
    },
    "food": {
        "name": "Món ngon (Nấu ăn · Đồ bếp)",
        "you": '"mọi người" hoặc "bạn"',
        "prompt": ("Kênh Món ngon/Nấu ăn/Đồ bếp. Giọng tươi vui, hào hứng, gợi cảm giác thèm ăn. Các bước nấu "
                   "ngắn gọn, đúng tên nguyên liệu, gia vị và mức lửa."),
        "glossary": [
            ("姐妹们", "chị em"),

            ("香油", "dầu mè"), ("麻油", "dầu mè"), ("生抽", "nước tương nhạt"), ("老抽", "hắc xì dầu"),
            ("蚝油", "dầu hào"), ("淀粉", "bột bắp"), ("料酒", "rượu nấu ăn"), ("冰糖", "đường phèn"),
            ("小火", "lửa nhỏ"), ("中火", "lửa vừa"), ("大火", "lửa lớn"), ("上锅蒸", "cho vào nồi hấp"),
            ("时间到", "hết giờ rồi"), ("你也试试吧", "bạn làm thử ngay nhé"),
        ],
    },
}


def _channel(channel: str) -> dict:
    return CHANNEL_PROMPTS.get(channel or "general", CHANNEL_PROMPTS["general"])


def apply_glossary(text: str, channel: str = "general") -> str:
    """Thay sẵn thuật ngữ trong câu tiếng Trung (dùng khi dịch bằng Google – không hiểu ngữ cảnh)."""
    gl = sorted(_channel(channel)["glossary"], key=lambda g: -len(g[0]))   # cụm dài thay trước (南杏仁 trước 杏仁)
    for pat, vi in gl:
        text = re.sub(pat, f" {vi} ", text)
    return re.sub(r"\s{2,}", " ", text).strip()


def _load_cache():
    try:
        return json.loads(_CACHE_FILE.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}


def _save_cache(c):
    with _cache_lock:
        _CACHE_FILE.write_text(json.dumps(c, ensure_ascii=False), encoding="utf-8")


def translate_google(texts, channel="general"):
    from deep_translator import GoogleTranslator, MyMemoryTranslator
    engines = [GoogleTranslator(source="zh-CN", target="vi")]
    try:
        engines.append(MyMemoryTranslator(source="zh-CN", target="vi-VN"))
    except Exception:  # noqa: BLE001
        pass
    out = []
    for t in texts:
        src = apply_glossary(t, channel)
        res, err = None, None
        if not CJK.search(src):   # cả câu đã là thuật ngữ trong từ điển
            out.append(src)
            continue
        for eng in engines:
            try:
                r = eng.translate(src)
                if r and r.strip() and (r.strip() != src.strip() or not CJK.search(src)):
                    res = r.strip()
                    break
            except Exception as e:  # noqa: BLE001
                err = e
        if res is None:
            raise RuntimeError(f"Không dịch được: {t!r} ({err})")
        out.append(res)
    return out


_NATURAL = """DỊCH CHO TỰ NHIÊN NHƯ NGƯỜI VIỆT VIẾT (người xem lướt TikTok/Reels):
- Dịch theo nghĩa và ngữ cảnh, dùng cách nói quen tai, KHÔNG dịch từng chữ. Ví dụ: 水桶腰 "eo bánh mì" (không phải "eo thùng nước"), 卡粉 "mốc nền", 妈妈臀 "mông xệ sau sinh", 橘子皮 (da) "da sần vỏ cam", 小本本记好了 "Ghi chú lại ngay nhé!", 漂亮水 nước "xinh đẹp" (giữ cách nói đáng yêu).
- Giữ đúng giọng điệu gốc: hài hước, thân mật hay khẳng định.
- Ngắn hơn hoặc bằng bản gốc nếu được (tiếng Việt thường dài gấp 1,5–2 lần).
- Nhân vật / thành ngữ quen thuộc dùng tên Hán Việt người Việt đã biết (猪八戒 Trư Bát Giới, 燕窝 yến sào).
- Nguyên liệu, dược liệu dùng tên ở chợ / nhà thuốc Việt. Động tác tập: thuật ngữ tiếng Anh quen thuộc giữ nguyên (squat, plank).
- Giữ CHÍNH XÁC các con số (gam, ml, số lần, số hiệp).
- Dòng lưu ý / miễn trừ (非医疗建议、仅供参考): "Nội dung chia sẻ kinh nghiệm, chỉ mang tính tham khảo, không thay thế tư vấn y tế!"
"""

_EXAMPLES = None


def _examples(channel):
    """Các câu đã được người dùng duyệt (từ video dựng tay), làm mẫu giọng văn cho Claude."""
    global _EXAMPLES
    if _EXAMPLES is None:
        try:
            _EXAMPLES = json.loads((Path(__file__).parent / "translate_examples.json").read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            _EXAMPLES = {}
    ex = _EXAMPLES.get(channel) or []
    if not ex:
        return ""
    return "VÍ DỤ BẢN DỊCH ĐÃ ĐƯỢC DUYỆT (học theo giọng văn này):\n" + "\n".join(f"- {a} → {b}" for a, b in ex) + "\n\n"


def translate_claude(items, context="", channel="general"):
    """items = [{"id": 0, "type": "speech"|"screen", "zh": "..."}] – cả video một lượt để Claude nắm trọn mạch.

    Trả về {id: bản dịch}.
    """
    from . import llm
    ch = _channel(channel)
    gl = "\n".join(f"- {zh} → {vi}" for zh, vi in ch["glossary"]) or "- (không có)"
    system = (f"Bạn là biên dịch viên video ngắn TikTok/Reels từ tiếng Trung sang tiếng Việt.\n"
              f"Kênh: {ch['prompt']}\n\n" + _BASE_RULES.format(you=ch["you"])
              + f"\n\nTỪ ĐIỂN THUẬT NGỮ BẮT BUỘC:\n{gl}\n\n" + _NATURAL + _examples(channel) +
              "Đọc hết toàn bộ danh sách trước để hiểu mạch video, rồi mới dịch.\n"
              'Chỉ trả về một mảng JSON dạng [{"id": 0, "vi": "..."}], đủ mọi id, không giải thích gì thêm.')
    prompt = (f"{context}\n" if context else "") + json.dumps(items, ensure_ascii=False)
    raw = llm.ask(prompt, system=system, effort="low")
    m = re.search(r"\[.*\]", raw, re.S)
    res = json.loads(m.group(0) if m else raw)
    out = {}
    for r in res if isinstance(res, list) else []:
        if isinstance(r, dict) and "id" in r and str(r.get("vi", "")).strip():
            out[int(r["id"])] = str(r["vi"]).strip()
    if not out:
        raise ValueError("Claude không trả về bản dịch")
    return out


def translate(texts, engine="auto", context="", channel="general", types=None, log=print):
    """Dịch danh sách câu. types[i] = "speech" (lời thoại) | "screen" (chữ trên hình)."""
    if not texts:
        return []
    channel = channel if channel in CHANNEL_PROMPTS else "general"
    types = list(types or ["speech"] * len(texts))
    cache = _load_cache()
    use_claude = engine == "claude" or (engine == "auto" and config.ANTHROPIC_API_KEY)

    def ck(tag, t, typ):   # bộ nhớ dịch tách riêng theo kênh (và riêng chữ trên hình vì được rút gọn)
        tag = "c3" if tag == "c" else tag   # đổi khi lời dặn dịch thay đổi -> không dùng lại bản dịch cũ
        return f"{tag}:{channel}:" + ("screen:" if typ == "screen" else "") + t

    pairs = list(dict.fromkeys(zip(types, texts)))
    if use_claude and config.ANTHROPIC_API_KEY and any(ck("c", t, typ) not in cache for typ, t in pairs):
        items = [{"id": i, "type": typ, "zh": t} for i, (typ, t) in enumerate(pairs)]
        for attempt in range(2):
            todo_items = [it for it in items if ck("c", it["zh"], it["type"]) not in cache]
            if not todo_items:
                break
            try:
                # lần 2 chỉ gửi câu còn thiếu, kèm cả video làm ngữ cảnh
                ctx = context if attempt == 0 else (context + "\nNgữ cảnh cả video: "
                                                     + " / ".join(t for _, t in pairs))[:6000]
                res = {}
                for k in range(0, len(todo_items), 60):   # video dài: chia lô cho câu trả lời không bị cắt
                    c2 = ctx if len(todo_items) <= 60 else (ctx + "\nNgữ cảnh cả video: "
                                                            + " / ".join(t for _, t in pairs))[:6000]
                    res.update(translate_claude(todo_items[k:k + 60], c2, channel))
                for it in todo_items:
                    v = res.get(it["id"])
                    if v and not CJK.search(v):
                        cache[ck("c", it["zh"], it["type"])] = v
                _save_cache(cache)
            except Exception as e:  # noqa: BLE001
                log(f"  ⚠ Claude dịch lỗi (lần {attempt + 1}): {str(e)[:160]}")
        left = sum(1 for typ, t in pairs if ck("c", t, typ) not in cache)
        if left:
            log(f"  ⚠ còn {left} câu Claude chưa dịch → dùng Google Dịch cho các câu này (kém tự nhiên hơn)")
    if use_claude:
        miss = [(typ, t) for typ, t in pairs if ck("c", t, typ) not in cache and ck("g", t, "speech") not in cache]
    else:
        miss = [(typ, t) for typ, t in pairs if ck("g", t, "speech") not in cache]
    todo = list(dict.fromkeys(t for _, t in miss))
    if todo:
        for zh, vi in zip(todo, translate_google(todo, channel)):
            cache[ck("g", zh, "speech")] = vi
        _save_cache(cache)
    out = [(cache.get(ck("c", t, typ)) if use_claude else None) or cache.get(ck("g", t, "speech"))
           for typ, t in zip(types, texts)]
    bad = [t for t, v in zip(texts, out) if not v or CJK.search(v)]
    if bad:
        raise RuntimeError(f"Còn {len(bad)} câu chưa dịch được, ví dụ: {bad[0]!r}")
    return out


# ---------------- Tách nhạc nền ----------------
def separate_background(src_wav: Path, work: Path, log=print) -> Path | None:
    """Tách bỏ giọng nói, lấy phần nhạc nền (demucs, chạy GPU nếu có). Không có demucs -> None."""
    out = work / "no_vocals.wav"
    if out.exists():
        return out
    try:
        import torch
        from demucs.apply import apply_model
        from demucs.pretrained import get_model
    except Exception:  # noqa: BLE001
        log("  (chưa cài demucs nên không tách được nhạc nền gốc)")
        return None
    try:
        model = get_model("htdemucs")
        model.eval()
        sr = model.samplerate
        # đọc bằng ffmpeg (không phụ thuộc backend của torchaudio)
        import subprocess
        raw = subprocess.run(["ffmpeg", "-loglevel", "error", "-i", str(src_wav), "-f", "f32le", "-ac", "2",
                              "-ar", str(sr), "-"], capture_output=True, check=True).stdout
        wav = torch.from_numpy(np.frombuffer(raw, dtype=np.float32).reshape(-1, 2).T.copy())
        ref = wav.mean(0)
        mu, sd = ref.mean(), ref.std() + 1e-8
        dev = "cuda" if torch.cuda.is_available() else "cpu"
        with torch.no_grad():
            src = apply_model(model.to(dev), ((wav - mu) / sd)[None].to(dev), split=True, overlap=0.25,
                              progress=False)[0].cpu() * sd + mu
        vi = model.sources.index("vocals")
        bg = sum(src[i] for i in range(len(model.sources)) if i != vi).numpy().T
        del model, src
        if dev == "cuda":
            torch.cuda.empty_cache()
        with wave.open(str(out), "wb") as w:
            w.setnchannels(2)
            w.setsampwidth(2)
            w.setframerate(sr)
            w.writeframes((np.clip(bg, -1, 1) * 32767).astype(np.int16).tobytes())
        return out
    except Exception as e:  # noqa: BLE001
        log(f"  tách nhạc nền lỗi: {str(e)[:150]}")
        return None


# ---------------- Lồng tiếng ----------------
def build_dub(segs, vi, opts, work: Path, src_video: Path, total: float, log=print):
    """Trả về (đường dẫn dub.wav, danh sách cue phụ đề)."""
    sr = 44100
    dub = np.zeros(int((total + 1.0) * sr), dtype=np.float32)
    cues = []
    for i, (st, en, _) in enumerate(segs):
        nxt = segs[i + 1][0] if i + 1 < len(segs) else total
        allowed = max(0.3, max(en - st, nxt - st - 0.05))
        mp3 = voices.synth(vi[i], opts.voice, work / f"tts_{i:04d}.mp3", speed=opts.speed)
        dur = probe_duration(mp3)
        filt = []
        if dur > allowed:
            # câu cuối: được đọc nhanh hơn (tối đa 2x) để kết thúc trước khi hết hình, không bị cắt ngang
            lim = opts.max_speedup if i + 1 < len(segs) else max(opts.max_speedup, 2.0)
            factor = min(dur / allowed, lim)
            filt.append(f"atempo={factor:.3f}")
            dur /= factor
        wav = work / f"tts_{i:04d}.wav"
        cmd = ["ffmpeg", "-y", "-loglevel", "error", "-i", mp3, "-ac", "1", "-ar", str(sr)]
        if filt:
            cmd += ["-filter:a", ",".join(filt)]
        run(cmd + [wav])
        a = _load_wav(wav)
        p = int(st * sr)
        if p >= len(dub):
            continue
        a = a[: len(dub) - p]
        dub[p:p + len(a)] += a
        cues.append((st, min(max(en, st + dur), nxt), vi[i]))
        if (i + 1) % 5 == 0:
            log(f"  đã tạo giọng {i + 1}/{len(segs)} câu")

    voice_only = dub.copy()
    bed = np.zeros_like(dub)          # phần nền không có giọng Việt (dùng lại cho đoạn hook mở đầu)
    has_bed = False
    src_audio = has_audio(src_video)
    if src_audio:
        full = work / "orig_44k.wav"
        run(["ffmpeg", "-y", "-loglevel", "error", "-i", src_video, "-vn", "-ac", "1", "-ar", str(sr), full])
    if src_audio and not segs and not opts.music:
        # video chỉ có nhạc (không ai nói): giữ nguyên âm thanh gốc
        bg = _load_wav(full)[: len(dub)]
        bed[: len(bg)] += bg
        has_bed = True
        log("  video không có lời thoại → giữ nguyên âm thanh gốc")
    elif src_audio and segs and getattr(opts, "keep_bgm", True) and opts.separate_vocals:
        # bỏ giọng Trung, giữ nhạc nền gốc (giảm nhỏ khi có giọng Việt)
        bg_src = separate_background(full, work, log)
        if bg_src:
            mono = work / "bg_mono.wav"
            run(["ffmpeg", "-y", "-loglevel", "error", "-i", bg_src, "-ac", "1", "-ar", str(sr), mono])
            bg = _load_wav(mono)[: len(dub)]
            rms = float(np.sqrt(np.mean(bg ** 2))) if len(bg) else 0.0
            if rms > 10 ** (-40 / 20):
                from .music import _moving_avg
                env = _moving_avg((np.abs(voice_only) > 0.02).astype(np.float32), 0.25 * sr)[: len(bg)]
                duck = 1 - 0.45 * np.clip(env * 3, 0, 1)
                bed[: len(bg)] += bg * getattr(opts, "bgm_volume", 0.55) * duck
                has_bed = True
                log("  đã bỏ giọng Trung, giữ nhạc nền gốc")
            else:
                log("  video gốc không có nhạc nền")
    if opts.bg_volume > 0 and src_audio and not has_bed:
        # tuỳ chọn cũ: giữ âm thanh gốc (kể cả giọng) ở mức nhỏ
        bg = _load_wav(full)[: len(dub)]
        bed[: len(bg)] += bg * opts.bg_volume
        has_bed = True
    music_id = opts.music
    if not music_id and segs and not has_bed and getattr(opts, "auto_music", True):
        # có giọng đọc mà không có nhạc -> tự thêm nhạc nhẹ cho đỡ trống
        music_id = "vui-tuoi" if getattr(opts, "channel", "") == "sport" else "lofi"
        log("  chưa có nhạc nền → tự thêm nhạc nhẹ")
    dub += bed

    if music_id:
        from . import music
        mp = music.track_path(music_id)
        if mp and mp.exists():
            mb = music.music_bed(mp, len(dub), opts.music_volume, voice_only, opts.music_duck,
                                 end_sample=int(total * sr))
            dub += mb
            bed += music.music_bed(mp, len(dub), opts.music_volume, None, False, end_sample=int(total * sr))
            log(f"  đã chèn nhạc nền: {mp.stem}")
        else:
            log("  không tìm thấy bản nhạc đã chọn, bỏ qua")

    peak = float(np.max(np.abs(dub))) if len(dub) else 0
    if peak > 0.98:
        dub *= 0.98 / peak
    with wave.open(str(work / "bed.wav"), "wb") as w:   # nền không giọng, cho đoạn hook mở đầu
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes((np.clip(bed, -1, 1) * 32767).astype(np.int16).tobytes())
    out = work / "dub.wav"
    with wave.open(str(out), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes((dub * 32767).astype(np.int16).tobytes())
    if getattr(opts, "loudnorm", True) and peak > 0.001:
        # lọc tiếng ù, chuẩn độ to -14 LUFS (mức TikTok/Reels/YouTube khuyến nghị), stereo 48 kHz
        norm = work / "dub_norm.wav"
        try:
            run(["ffmpeg", "-y", "-loglevel", "error", "-i", out, "-af",
                 "highpass=f=70,loudnorm=I=-14:TP=-1.5:LRA=11", "-ar", "48000", "-ac", "2", norm])
            log("  đã chuẩn hoá âm thanh -14 LUFS")
            return norm, cues
        except Exception as e:  # noqa: BLE001
            log(f"  bỏ qua chuẩn hoá âm thanh: {str(e)[:80]}")
    return out, cues


def extract_wav16k(src: Path, dst: Path):
    run(["ffmpeg", "-y", "-loglevel", "error", "-i", src, "-vn", "-ac", "1", "-ar", "16000", dst])
    return dst
