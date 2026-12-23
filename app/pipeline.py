"""Chạy toàn bộ quy trình cho 1 job."""
from __future__ import annotations

import difflib
import json
import pickle
import shutil
import time
from pathlib import Path

from . import captions, config, onscreen, speech
from .config import JobOptions
from .downloader import download
from .utils import has_audio, mux_exact, probe_duration, run, video_encode_args, write_srt

def safe_vi(text: str) -> str:
    """Lọc từ dễ vi phạm chính sách sức khoẻ/cơ thể của TikTok, Facebook (cả lời đọc lẫn chữ trên hình)."""
    out = captions.soften(text or "")
    return out if out.strip() else (text or "").strip()


def _subtitle_lines(info, end_t):
    """Các câu phụ đề chèn trên video (chữ dạng câu, không phải nhãn/tiêu đề ngắn), theo thứ tự thời gian."""
    out = []
    onscreen.mark_subtitles(info)   # dải phụ đề (cùng một hàng dưới) -> lấy cả câu ngắn như tên động tác
    for tr in sorted(info.get("tracks", []), key=lambda t: t["t0"]):
        if tr["wm"] or tr.get("erase_only") or tr.get("absorbed") or tr.get("kind") == "scene":
            continue
        zh = "".join(speech.CJK.findall(tr["text"]))
        if len(zh) < (2 if tr.get("sub_cy") else 6) or tr["t0"] >= end_t - 0.3:
            continue
        if out and out[-1][2] == tr["text"] and tr["t0"] - out[-1][1] < 0.6:
            out[-1] = (out[-1][0], max(out[-1][1], tr["t1"]), tr["text"])
            continue
        out.append((tr["t0"], min(tr["t1"], end_t), tr["text"]))
    # câu phụ đề hiện suốt video (tiêu đề cố định) không phải lời thoại
    dur = max(1.0, end_t if end_t < 1e8 else max([t[1] for t in out] or [1.0]))
    return [s for s in out if s[1] - s[0] < 0.6 * dur]


def match_subtitles(segs, info, end_t, log):
    """Lời Whisper nghe được phải khớp với phụ đề trên video.

    Video có phụ đề mà lời nghe được không khớp (thường là LỜI BÀI HÁT nhạc nền) -> bỏ lời đó,
    lồng tiếng theo đúng các câu phụ đề trên hình."""
    subs = _subtitle_lines(info, end_t)
    if len(subs) < 2:
        return segs
    def sim(a, b):
        a, b = "".join(speech.CJK.findall(a)), "".join(speech.CJK.findall(b))
        if not a or not b:
            return 0.0
        return difflib.SequenceMatcher(None, a, b).ratio()
    matched = 0
    for s, e, t in segs:
        near = [x for x in subs if x[0] < e + 1.0 and s - 1.0 < x[1]]
        if any(sim(t, x[2]) >= 0.4 for x in near):
            matched += 1
    if segs and matched >= 0.3 * len(segs):
        # lời thoại khớp phụ đề -> đọc theo đúng chữ phụ đề trên hình (Whisper hay nghe nhầm chữ đồng âm),
        # giọng đọc và phụ đề Việt khớp nhau; đoạn nói không có phụ đề thì giữ lời Whisper
        def ov(a, b):
            return min(a[1], b[1]) - max(a[0], b[0])
        spoken = [x for x in subs if any(ov(x, sg) > 0.25 for sg in segs)]
        rest = [sg for sg in segs if not any(ov(sg, x) > 0.25 for x in subs)]
        if len(spoken) >= 2:
            log(f"  lời thoại khớp phụ đề → đọc theo {len(spoken)} câu phụ đề trên hình (chính xác hơn tai nghe)"
                + (f", giữ {len(rest)} câu nói không có phụ đề" if rest else ""))
            return sorted(spoken + rest, key=lambda x: x[0])
        return segs
    if segs:
        log(f"  lời nghe được không khớp phụ đề ({matched}/{len(segs)} câu) → có thể là lời bài hát, "
            f"bỏ qua và lồng tiếng theo {len(subs)} câu phụ đề trên video")
    else:
        log(f"  không nghe thấy lời thoại → lồng tiếng theo {len(subs)} câu phụ đề trên video")
    return subs


STYLE_KEYS = {"text_preset", "bg_mode", "bg_color", "text_color", "stroke_color", "bg_opacity", "font", "text_size"}


def track_opts(opts: JobOptions, override: dict | None) -> JobOptions:
    """Tuỳ chọn riêng cho 1 đoạn chữ (màu nền, màu chữ, kiểu chữ...), các tuỳ chọn khác lấy theo cài đặt chung."""
    if not override:
        return opts
    d = opts.to_dict()
    d.update({k: v for k, v in override.items() if k in STYLE_KEYS and v is not None})
    return JobOptions.from_dict(d)


# (tên bước, % bắt đầu, % kết thúc)
STEPS = {
    "download": ("Tải video", 0, 8),
    "analyze": ("Dò chữ & logo trên hình", 8, 35),
    "asr": ("Nhận dạng giọng Trung", 35, 50),
    "translate": ("Dịch sang tiếng Việt", 50, 56),
    "tts": ("Lồng giọng Việt", 56, 70),
    "render": ("Xoá chữ/logo, vẽ chữ Việt, xuất video", 70, 98),
    "finish": ("Hoàn tất", 98, 100),
}


# ---------------- điểm lưu (checkpoint): Colab tắt giữa chừng thì chạy tiếp từ bước đã xong ----------------
def _ck(job, name):
    d = job.dir / "ckpt"
    d.mkdir(exist_ok=True)
    return d / name


def ck_load(job, name):
    p = _ck(job, name)
    if not p.exists():
        return None
    try:
        return pickle.loads(p.read_bytes()) if p.suffix == ".pkl" else json.loads(p.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001  (file ghi dở khi Colab tắt)
        return None


def ck_save(job, name, data):
    p = _ck(job, name)
    tmp = p.with_name(p.name + ".tmp")
    if p.suffix == ".pkl":
        tmp.write_bytes(pickle.dumps(data))
    else:
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    tmp.replace(p)


def process(job, opts: JobOptions):
    work: Path = config.work_dir(job.dir)

    clock = {"t": time.time(), "name": None}

    def step(name):
        label, a, _ = STEPS[name]
        if clock["name"]:
            job.log(f"  ⏱ {STEPS[clock['name']][0]}: {time.time() - clock['t']:.0f} giây")
        clock.update(t=time.time(), name=name)
        job.update(step=name, step_label=label, progress=a)
        job.log(f"▶ {label}")

    def sub(name):
        _, a, b = STEPS[name]

        def _log(msg, progress=None):
            job.log(msg)
            if progress is not None:
                job.update(progress=round(a + (b - a) * min(1.0, progress), 1))
        return _log

    # ---------- 1. Video nguồn ----------
    src = job.dir / "source.mp4"
    if not src.exists():
        step("download")
        part = job.dir / "source.part.mp4"
        meta = download(job.data["input"], part, log=sub("download"))
        part.replace(src)
        job.update(title=meta.get("title", ""), video_source=meta.get("source", ""))
        if meta.get("source") == "origin":
            job.log("  đã lấy được bản gốc trên CDN (thường không có watermark)")
    total = probe_duration(src)
    job.update(duration=round(total, 2))

    # ---------- 2. Dò chữ / logo ----------
    step("analyze")
    info = ck_load(job, "analyze.pkl")
    if info is not None:
        job.log("  ↻ dùng lại kết quả dò chữ đã lưu")
    else:
        info = onscreen.analyze(src, opts, log=sub("analyze"))
        ck_save(job, "analyze.pkl", info)
    end_t = info["trim_at"] or total
    # chỉ dịch tiêu đề / phụ đề (chữ chèn lên video); bỏ qua chữ in trên thiết bị, dụng cụ, bao bì
    n_scene = 0
    for tr in info["tracks"]:
        if tr["wm"]:
            continue
        tr["skip"] = (not opts.replace_text) or (opts.text_scope == "overlay" and tr.get("kind") == "scene")
        n_scene += tr.get("kind") == "scene"
    if opts.replace_text and n_scene:
        job.log(f"  {n_scene} đoạn chữ nằm trên đồ vật/cảnh quay"
                + (" → giữ nguyên, không dịch" if opts.text_scope == "overlay" else " → vẫn dịch (chế độ dịch tất cả)"))
    if opts.replace_text or opts.remove_logo:
        job.update(debug_images=onscreen.save_debug(src, info, job.dir))

    # ---------- 3. Giọng nói ----------
    cues = []
    dub_wav = None
    if has_audio(src):
        step("asr")
        segs = ck_load(job, "asr.json")
        if segs is not None:
            segs = [tuple(x) for x in segs]
            job.log("  ↻ dùng lại lời thoại đã nhận dạng")
        else:
            wav16 = speech.extract_wav16k(src, work / "orig16k.wav")
            segs = speech.transcribe(wav16, config.WHISPER_MODEL, log=sub("asr"))
            ck_save(job, "asr.json", [list(x) for x in segs])
        segs = [(s, min(e, end_t), t) for s, e, t in segs if s < end_t - 0.2]
        n_zh = sum(1 for x in segs if speech.CJK.search(x[2]))
        if segs and n_zh < 0.2 * len(segs):
            # nhạc không lời / bài hát tiếng Anh: Whisper "nghe nhầm" ra chữ -> bỏ lồng tiếng, giữ nhạc nền sạch
            job.log(f"  chỉ {n_zh}/{len(segs)} câu có tiếng Trung → video không có lời thoại, bỏ qua lồng tiếng")
            segs = []
        segs = match_subtitles(segs, info, end_t, job.log)
        job.log(f"  {len(segs)} câu thoại")
    else:
        segs = []
        job.log("  video không có âm thanh")

    step("translate")
    cand = [t for t in info["tracks"] if not t["wm"] and not t.get("absorbed")] if opts.replace_text else []
    review = opts.review_text and bool(cand)
    # khi duyệt: dịch cả chữ bị loại để bạn xem và chọn lại
    text_tracks = cand if review else [t for t in cand if not t.get("skip")]
    text_tracks = [t for t in text_tracks if not t.get("erase_only")]   # chữ li ti chỉ xoá, khỏi dịch
    screen_texts = list(dict.fromkeys(t["text"] for t in text_tracks))
    all_zh = [s[2] for s in segs] + screen_texts
    all_types = ["speech"] * len(segs) + ["screen"] * len(screen_texts)
    saved = ck_load(job, "translate.json")
    if saved and saved.get("zh") == all_zh and saved.get("channel", "general") == opts.channel:
        all_vi = saved["vi"]
        job.log("  ↻ dùng lại bản dịch đã lưu")
    else:
        if opts.channel != "general":
            job.log(f"  dịch theo chủ đề kênh: {speech.CHANNEL_PROMPTS[opts.channel]['name']}")
        all_vi = speech.translate(all_zh, opts.translator, channel=opts.channel, types=all_types,
                                  log=job.log) if all_zh else []
        all_vi = [safe_vi(v) for v in all_vi]
        ck_save(job, "translate.json", {"zh": all_zh, "vi": all_vi, "channel": opts.channel})
    vi_speech = all_vi[:len(segs)]
    vi_map = dict(zip(screen_texts, all_vi[len(segs):]))
    for zh, vi in list(zip(all_zh, all_vi))[:8]:
        job.log(f"  {zh}  →  {vi}")
    spoken_vi = {s[2]: v for s, v in zip(segs, vi_speech)}
    for tr in text_tracks:
        # phụ đề trùng câu lồng tiếng -> dùng đúng bản dịch giọng đọc cho chữ và tiếng khớp nhau
        tr["vi"] = spoken_vi.get(tr["text"]) or vi_map[tr["text"]]

    # ---------- duyệt chữ trên hình (tuỳ chọn) ----------
    if review:
        items = []
        crops = onscreen.save_crops(src, cand, job.dir / "crops")
        for i, tr in enumerate(cand):
            items.append({"id": i, "zh": tr["text"], "vi": tr.get("vi", ""), "kind": tr.get("kind"), "score": tr.get("score"),
                          "why": tr.get("why", []), "checked": not tr.get("skip"), "crop": crops.get(i),
                          "t0": round(tr["t0"], 1), "t1": round(tr["t1"], 1)})
        decision = ck_load(job, "review.json")
        if decision is not None:
            job.log("  ↻ dùng lại lựa chọn duyệt chữ đã lưu")
        else:
            job.begin_review()
            job.update(status="review", review=items, step_label="Chờ bạn duyệt chữ trên hình")
            job.log("⏸ Chờ bạn duyệt chữ trên hình (bỏ chọn chữ không muốn dịch, sửa bản dịch nếu cần)…")
            decision = job.wait_review(timeout=3 * 3600)
            job.update(status="running", review=None)
            if decision is None:
                job.log("  hết thời gian chờ duyệt → dùng lựa chọn tự động")
                decision = {"selected": [it["id"] for it in items if it["checked"]], "edits": {}}
            ck_save(job, "review.json", decision)
        sel = {int(x) for x in decision.get("selected", [])}
        styles = {int(k): v for k, v in (decision.get("styles") or {}).items() if isinstance(v, dict)}
        edits = {int(k): str(v).strip() for k, v in (decision.get("edits") or {}).items() if str(v).strip()}
        for i, tr in enumerate(cand):
            tr["skip"] = i not in sel
            if i in edits:
                tr["vi"] = safe_vi(edits[i][:300])
            if i in styles:
                tr["style_override"] = styles[i]   # kiểu chữ / màu riêng cho đoạn này
        job.log(f"  đã duyệt: dịch {len(sel)}/{len(cand)} đoạn chữ")
        if opts.replace_text or opts.remove_logo:
            job.update(debug_images=onscreen.save_debug(src, info, job.dir))
        text_tracks = [t for t in cand if not t.get("skip")]

    job.update(transcript=[{"start": round(s[0], 2), "end": round(s[1], 2), "zh": s[2], "vi": v}
                           for s, v in zip(segs, vi_speech)],
               screen_texts=[{"zh": t["text"], "vi": t["vi"]} for t in text_tracks])

    step("tts")
    tts_ck = ck_load(job, "tts.json")
    if tts_ck is not None and (job.dir / "dub.wav").exists():
        cues = [tuple(c) for c in tts_ck["cues"]]
        job.log("  ↻ dùng lại giọng Việt đã lồng")
    else:
        dub_wav, cues = speech.build_dub(segs, vi_speech, opts, work, src, end_t, log=sub("tts"))
        if (work / "bed.wav").exists():
            shutil.copy(work / "bed.wav", job.dir / "bed.wav")
        shutil.copy(dub_wav, job.dir / "dub.part.wav")
        (job.dir / "dub.part.wav").replace(job.dir / "dub.wav")
        ck_save(job, "tts.json", {"cues": [list(c) for c in cues]})
    (job.dir / "cues.json").write_text(json.dumps([list(c) for c in cues], ensure_ascii=False), encoding="utf-8")
    write_srt(job.dir / "result.srt", cues)

    # ---------- 4. Xuất video ----------
    step("render")
    short = min(info["W"], info["H"])
    if opts.upscale and 0 < short < 1080:
        onscreen.scale_info(info, min(2.5, 1080 / short))
        job.log(f"  nâng độ phân giải: {info['srcW']}x{info['srcH']} → {info['W']}x{info['H']}")
    # lưu lại để "chỉnh từng dòng chữ & xuất lại" mà không phải xử lý lại từ đầu
    if not (job.dir / "crops").exists() and cand:
        onscreen.save_crops(src, cand, job.dir / "crops")
    save_state(job, info, cand, end_t)
    render_output(job, info, opts, src, job.dir / "dub.wav", end_t, work, sub("render"))

    step("finish")
    shutil.rmtree(work, ignore_errors=True)
    shutil.rmtree(job.dir / "ckpt", ignore_errors=True)
    job.update(progress=100, result="result.mp4", srt="result.srt", screen_items=screen_items(job, cand))


def render_output(job, info, opts, src, dub_wav, end_t, work, log):
    """Vẽ chữ Việt + chữ ký lên video và xuất file result.mp4 (dùng cho cả lần đầu và khi xuất lại)."""
    text_tracks = [t for t in info["tracks"] if not t["wm"] and not t.get("absorbed") and not t.get("skip")
                   and not t.get("erase_only") and str(t.get("vi", "")).strip()]
    onscreen.bridge_gaps(info)
    onscreen.mark_subtitles(info)
    for tr in text_tracks:
        tr["sprite"] = onscreen.make_sprite(tr["vi"], tr, info["W"], track_opts(opts, tr.get("style_override")))
    out = job.dir / "result.mp4"
    tmp_out = job.dir / "result.tmp.mp4"
    stage = work / "stage.mp4" if opts.burn_subs else tmp_out
    from . import hookvideo, overlays
    tr_ = job.data.get("transcript") or []
    sc_ = job.data.get("screen_texts") or []
    niche = captions.detect_niche(" ".join([t.get("vi", "") for t in tr_ + sc_]), " ".join([t.get("zh", "") for t in tr_ + sc_]), "")
    if getattr(opts, "hook_enabled", False) and not opts.hook_text.strip() and getattr(opts, "hook_auto", True):
        # bật hook mà để trống câu -> Claude tự viết (nhớ lại để lần xuất lại dùng đúng câu đó)
        ah = job.data.get("auto_hook")
        if not ah:
            got = hookvideo.auto_hook([t.get("vi", "") for t in sc_ + tr_], getattr(opts, "channel", "general"),
                                      job.log)
            if not got:
                # chưa có API key Claude / Claude lỗi -> lấy tiêu đề video đã dịch làm câu hook
                got = hookvideo.fallback_hook(info, [t.get("vi", "") for t in tr_], getattr(opts, "channel", "general"))
                if got:
                    job.log("  (không có Claude) lấy tiêu đề video làm câu hook")
            if got:
                ah = {"tag": got[0], "text": got[1]}
                job.update(auto_hook=ah)
        if ah:
            opts = JobOptions.from_dict({**opts.to_dict(), "hook_text": ah["text"],
                                         "hook_tag": opts.hook_tag or ah["tag"]})
            job.log(f"  câu hook tự viết: [{ah['tag']}] {ah['text'].replace(chr(10), ' / ')}")
    sig = overlays.build(opts, info["W"], info["H"], niche, job.log, info)
    intro = None
    if getattr(opts, "hook_enabled", False) and opts.hook_text.strip() and getattr(opts, "hook_intro", True):
        intro = hookvideo.clip_spec(opts, info, end_t, work, job.dir / "bed.wav", job.log)
    offset = intro["offset"] if intro else 0.0
    _write_srt_offset(job, offset)
    if info["tracks"] or info["regions"] or sig or intro or info.get("scale", 1.0) != 1.0:
        onscreen.render(src, dub_wav, info, opts, stage, log=log, signature=sig, intro=intro)
    else:
        vonly = work / "video_only.mp4"
        run(["ffmpeg", "-y", "-loglevel", "error", "-i", src, "-map", "0:v:0", "-an", "-t", f"{end_t:.3f}",
             *video_encode_args(opts.quality, info.get("color", "bt709")), vonly])
        mux_exact(vonly, dub_wav, stage)
    srt_ok = (job.dir / "result.srt").exists() and (job.dir / "result.srt").stat().st_size > 0
    if opts.burn_subs and not srt_ok:
        job.log("  không có lời thoại → bỏ qua bước in phụ đề")
        shutil.move(str(stage), str(tmp_out))
    elif opts.burn_subs:
        shutil.copy(job.dir / "result.srt", work / "subs.srt")
        style = ("FontName=Noto Sans,FontSize=16,PrimaryColour=&H00FFFFFF,BackColour=&H99000000,"
                 "BorderStyle=3,Outline=1,Alignment=2,MarginV=24")
        run(["ffmpeg", "-y", "-loglevel", "error", "-i", stage.name, "-vf",
             f"subtitles=subs.srt:force_style='{style}'", *video_encode_args(opts.quality, info.get("color", "bt709")),
             "-c:a", "copy", tmp_out.resolve()], cwd=work)
    tmp_out.replace(out)
    job.update(result_size=out.stat().st_size, intro_offset=offset)
    for tr in text_tracks:
        tr.pop("sprite", None)
    for tr in info["tracks"]:
        tr.pop("_cache", None)


def _write_srt_offset(job, offset: float):
    """Phụ đề .srt khớp video xuất ra (dời lùi khi có ảnh bìa mở đầu)."""
    p = job.dir / "cues.json"
    if not p.exists():
        return
    try:
        cues = json.loads(p.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return
    write_srt(job.dir / "result.srt", [(a + offset, b + offset, t) for a, b, t in cues])


# ---------------- lưu / chỉnh lại sau khi xuất ----------------
def save_state(job, info, cand, end_t):
    import pickle
    clean = dict(info)
    clean["tracks"] = [{k: v for k, v in tr.items() if k not in ("sprite", "_cache")} for tr in info["tracks"]]
    ids = [info["tracks"].index(t) for t in cand]
    with open(job.dir / "render_state.pkl", "wb") as f:
        pickle.dump({"info": clean, "cand": ids, "end_t": end_t}, f)


def screen_items(job, cand):
    items = []
    for i, tr in enumerate(cand):
        crop = f"crops/c{i}.jpg"
        items.append({"id": i, "zh": tr["text"], "vi": tr.get("vi", ""), "kind": tr.get("kind"),
                      "checked": not tr.get("skip"), "style": tr.get("style_override") or {},
                      "erase_only": bool(tr.get("erase_only")), "manual": bool(tr.get("manual")),
                      "crop": crop if (job.dir / crop).exists() else None,
                      "t0": round(tr["t0"], 1), "t1": round(tr["t1"], 1)})
    return items


def rerender(job, decision: dict):
    """Chỉnh từng dòng chữ (bản dịch, phông, nền, màu) rồi xuất lại – dùng lại kết quả dò chữ, dịch, lồng tiếng."""
    import pickle
    from . import speech
    t0 = time.time()
    with open(job.dir / "render_state.pkl", "rb") as f:
        st = pickle.load(f)
    info = st["info"]
    cand = [info["tracks"][i] for i in st["cand"]]
    od = dict(job.data.get("options") or {})
    ov = decision.get("overlay")
    if isinstance(ov, dict):   # chữ ký / logo / câu hook theo phần Cài đặt hiện tại
        od.update({k: v for k, v in ov.items() if k.startswith(("wm_", "logo", "hook_"))})
        job.update(options=od)
    opts = JobOptions.from_dict(od)
    sel = {int(x) for x in decision.get("selected", [])}
    edits = {int(k): str(v).strip() for k, v in (decision.get("edits") or {}).items() if str(v).strip()}
    styles = {int(k): v for k, v in (decision.get("styles") or {}).items() if isinstance(v, dict)}
    erase_ids = {int(x) for x in decision.get("erase_only", [])}
    need_tr = [tr for i, tr in enumerate(cand)
               if i in sel and not tr.get("vi") and i not in edits and i not in erase_ids]
    if need_tr:   # dòng trước đây không dịch (chữ trên đồ vật) nay được chọn -> dịch thêm
        vis = speech.translate([t["text"] for t in need_tr], opts.translator, channel=opts.channel,
                               types=["screen"] * len(need_tr))
        for tr, v in zip(need_tr, vis):
            tr["vi"] = safe_vi(v)
    erase = {int(x) for x in decision.get("erase_only", [])}
    for i, tr in enumerate(cand):
        tr["skip"] = i not in sel
        if i in edits:
            tr["vi"] = safe_vi(edits[i][:300])
        if i in styles:
            tr["style_override"] = styles[i]
        tr["erase_only"] = i in erase or (tr.get("manual") and not str(tr.get("vi", "")).strip())
    # khung chữ bạn quét thêm bằng tay (chữ Trung máy dò sót)
    from . import manual
    src = job.dir / "source.mp4"
    for item in (decision.get("added") or [])[:30]:
        try:
            tr = manual.make_track(src, info, item)
        except (KeyError, TypeError, ValueError):
            continue
        if isinstance(item.get("style"), dict):
            tr["style_override"] = item["style"]
        idx = len(cand)
        manual.save_crop(src, item, job.dir / "crops" / f"c{idx}.jpg")
        info["tracks"].append(tr)
        cand.append(tr)
        st["cand"].append(len(info["tracks"]) - 1)
        label = tr.get("vi") or "(chỉ xoá chữ Trung)"
        job.log(f"  + khung thêm tay {tr['t0']:.1f}s–{tr['t1']:.1f}s: {label}")
    job.update(status="running", step="render", step_label="Xuất lại video với chữ đã chỉnh", progress=70,
               hook_result=None)
    job.log("▶ Xuất lại video với chữ đã chỉnh")
    work = config.work_dir(job.dir, "work_rerender")
    try:
        def _log(msg, progress=None):
            job.log(msg)
            if progress is not None:
                job.update(progress=round(70 + 28 * min(1.0, progress), 1))
        render_output(job, info, opts, job.dir / "source.mp4", job.dir / "dub.wav", st["end_t"], work, _log)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    with open(job.dir / "render_state.pkl", "wb") as f:
        pickle.dump(st, f)
    job.log(f"  ⏱ Xuất lại: {time.time() - t0:.0f} giây")
    job.update(progress=100, screen_items=screen_items(job, cand),
               screen_texts=[{"zh": t["text"], "vi": t.get("vi", "")} for t in cand if not t.get("skip") and t.get("vi")])
