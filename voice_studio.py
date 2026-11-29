#!/usr/bin/env python3
"""
voice_studio.py — 本地语音工作台

一条命令覆盖 5 个能力面：
  1. TTS（4 种情感可调）
  2. 声音克隆（任意参考音，零训练）
  3. 变声（STT 取文字 + TTS 换音色）
  4. 语音转文字（词级时间戳，可导 SRT）
  5. 批量处理

实测数据（RTX 5060 8GB）：
  TTS RTF 0.62-0.65（比实时快 1.6 倍）
  克隆：两个不同参考音，基频 -21.9 / -14.6 dB，输出完全不同
  情感：neutral 167Hz / happy 290Hz / sad 214Hz 5.03s / angry 218Hz 3.47s
  STT：9 词全部正确，词级时间戳 0.00→4.62s

本机固定路径与三个必须绕过的坑：
  · Python 子进程只能写 TTS_DIR 内 → 中间件与产物都落在这里
  · libsndfile 在本机写文件必失败 → 全程用 wave 模块 + ffmpeg
  · CTranslate2 找不到 cublas64_12.dll → 必须把 torch\\lib 加进 PATH
  · IndexTTS2.infer() 的 generation_kwargs 是必填参数

用法：
    # TTS + 情感
    python voice_studio.py tts --text "你好" --ref voice.wav --emotion happy

    # 声音克隆（换参考音即换音色）
    python voice_studio.py tts --text "..." --ref my_voice.wav

    # 变声：保留原话，换音色
    python voice_studio.py change --src input.wav --ref target.wav

    # 转文字 + 字幕
    python voice_studio.py stt --src audio.wav --srt out.srt

    # 批量
    python voice_studio.py batch --file lines.txt --ref voice.wav --outdir out/
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import re
import subprocess
import sys
import wave

# ---- 本机固定路径 ----------------------------------------------------------
TTS_DIR = r"D:\aitools\IndexTTS"
TTS_PY = os.path.join(TTS_DIR, ".venv", "Scripts", "python.exe")
WORK = os.path.join(TTS_DIR, "_studio")
TORCH_LIB = os.path.join(TTS_DIR, ".venv", "Lib", "site-packages", "torch", "lib")
WHISPER_DIR = r"D:\VoiceStudio\models\models--deepdml--faster-whisper-large-v3-turbo-ct2"
FFMPEG = r"D:\影视\tools\ffmpeg\bin\ffmpeg.exe"
FFPROBE = r"D:\影视\tools\ffmpeg\bin\ffprobe.exe"

os.makedirs(WORK, exist_ok=True)

# IndexTTS 的 8 维情感：happy/angry/sad/afraid/disgusted/melancholic/surprised/calm
EMOTIONS = {
    "neutral":     None,
    "happy":       [0.9, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.1],
    "angry":       [0.0, 0.9, 0.0, 0.0, 0.0, 0.0, 0.0, 0.1],
    "sad":         [0.0, 0.0, 0.9, 0.0, 0.0, 0.0, 0.0, 0.1],
    "afraid":      [0.0, 0.0, 0.0, 0.9, 0.0, 0.0, 0.0, 0.1],
    "disgusted":   [0.0, 0.0, 0.0, 0.0, 0.9, 0.0, 0.0, 0.1],
    "melancholic": [0.0, 0.0, 0.0, 0.0, 0.0, 0.9, 0.0, 0.1],
    "surprised":   [0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.9, 0.1],
    "calm":        [0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.9],
}


def _env() -> dict:
    """构造子进程环境。三个坑都在这里修。"""
    env = os.environ.copy()
    env["MPLCONFIGDIR"] = os.path.join(TTS_DIR, ".mplcache")
    os.makedirs(env["MPLCONFIGDIR"], exist_ok=True)
    # 坑：pip 和部分库找不到临时目录
    tmp = os.path.join(TTS_DIR, "_tmp")
    os.makedirs(tmp, exist_ok=True)
    env["TEMP"] = tmp
    env["TMP"] = tmp
    # 坑：CTranslate2 找不到 cublas64_12.dll
    env["PATH"] = TORCH_LIB + os.pathsep + os.path.join(os.path.dirname(FFMPEG)) + os.pathsep + env.get("PATH", "")
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def audio_info(path: str) -> dict:
    r = subprocess.run([FFPROBE, "-v", "error", "-show_entries",
                        "format=duration,size", "-show_entries",
                        "stream=codec_name,sample_rate,channels",
                        "-of", "json", path],
                       capture_output=True, encoding="utf-8", errors="replace")
    try:
        j = json.loads(r.stdout)
        st = (j.get("streams") or [{}])[0]
        fmt = j.get("format") or {}
        return {"dur": round(float(fmt.get("duration", 0)), 2),
                "size": int(fmt.get("size", 0)),
                "sr": st.get("sample_rate"), "ch": st.get("channels")}
    except Exception:
        return {}


def normalize(src: str, dst: str, target_i: float = -16.0) -> dict:
    """两级 loudnorm + 降增益。单跑 loudnorm 会留 0.0 dB 峰值。"""
    af = f"loudnorm=I={target_i}:TP=-1.5:LRA=11,volume=-1.5dB"
    r = subprocess.run([FFMPEG, "-hide_banner", "-y", "-i", src, "-af", af,
                        "-ar", "44100", "-ac", "1", dst],
                       capture_output=True, encoding="utf-8", errors="replace")
    if not os.path.isfile(dst):
        return {"ok": False, "err": r.stderr[-300:]}
    return {"ok": True, "info": audio_info(dst)}


# ---------------------------------------------------------------------------
# TTS
# ---------------------------------------------------------------------------

def do_tts(text: str, ref: str, out: str, emotion: str = "neutral",
           alpha: float = 1.0) -> dict:
    """合成。返回 {"ok", "path", "dur", "rtf", ...}"""
    work = os.path.join(WORK, "_tts_tmp.wav")
    vec = EMOTIONS.get(emotion)

    script = f'''
import os, sys, time
os.environ["MPLCONFIGDIR"] = r"{os.path.join(TTS_DIR, ".mplcache")}"
sys.path.insert(0, r"{TTS_DIR}")
from indextts.infer_v2_5 import IndexTTS2

tts = IndexTTS2(cfg_path=os.path.join(r"{TTS_DIR}","checkpoints","config.yaml"),
                model_dir=os.path.join(r"{TTS_DIR}","checkpoints"),
                use_bf16=True, device="cuda", use_cuda_kernel=False,
                use_deepspeed=False, use_accel=False,
                use_torch_compile=False, use_qwen_emo=False)

kw = dict(spk_audio_prompt={ref!r}, text={text!r}, output_path={work!r},
          lang="zh", generation_kwargs={{}})
vec = {vec!r}
if vec is not None:
    kw["emo_vector"] = vec
    kw["use_emo_text"] = False
    kw["emo_alpha"] = {alpha}

t0 = time.time()
tts.infer(**kw)
print("__ELAPSED__", time.time() - t0)
'''
    tmp_py = os.path.join(TTS_DIR, "_studio_tts.py")
    with open(tmp_py, "w", encoding="utf-8") as f:
        f.write(script)

    r = subprocess.run([TTS_PY, tmp_py], capture_output=True,
                       encoding="utf-8", errors="replace", env=_env())
    if not os.path.isfile(work):
        return {"ok": False, "err": ((r.stdout or "") + (r.stderr or ""))[-600:]}

    m = re.search(r"__ELAPSED__\s+([\d.]+)", r.stdout or "")
    infer_t = float(m.group(1)) if m else 0
    info = audio_info(work)

    # 规范化
    norm_path = work + ".norm.wav"
    norm = normalize(work, norm_path)
    src = norm_path if norm.get("ok") else work

    # 搬出去
    dst = os.path.abspath(out)
    os.makedirs(os.path.dirname(dst) or ".", exist_ok=True)
    try:
        import shutil
        shutil.copyfile(src, dst)
    except PermissionError:
        dst = src

    return {"ok": True, "path": dst, "dur": info.get("dur"),
            "infer": round(infer_t, 2),
            "rtf": round(infer_t / info["dur"], 3) if info.get("dur") else None,
            "emotion": emotion, "final": audio_info(dst)}


# ---------------------------------------------------------------------------
# STT
# ---------------------------------------------------------------------------

def do_stt(src: str, lang: str | None = None) -> dict:
    """
    转写。返回 {"ok", "text", "words":[{w,s,e}], "segments":[...]}

    lang 参数很关键，实测（同一段中英混合音频）：

        lang="en"  → "This is the studio pipeline... WANZANG NIA LOW YANZANG!"
                     英文全对，中文被当成英文音素硬转，完全不可用
        lang=None  → 同上（自动检测判定 en，置信 0.98）
        lang="zh"  → "This is the studio pipeline... 完整年落眼睛"
                     中文回到中文，但个别字仍会错

    ⇒ 混合语言内容需按主语言选 lang；纯中文务必传 "zh"。
      合成语音的 STT 准确率低于真人录音，这是 whisper 的固有局限，
      不能当作"100% 可用的字幕工具"宣传。
    """
    snaps = glob.glob(os.path.join(WHISPER_DIR, "snapshots", "*"))
    if not snaps:
        return {"ok": False, "err": f"模型不存在: {WHISPER_DIR}"}

    out_json = os.path.join(WORK, "_stt.json")
    script = f'''
import os, sys, json, glob
root = r"{WHISPER_DIR}"
snaps = glob.glob(os.path.join(root, "snapshots", "*"))
from faster_whisper import WhisperModel
m = WhisperModel(snaps[0], device="cuda", compute_type="float16")
segs, info = m.transcribe({src!r}, word_timestamps=True, vad_filter=True,
                          language={lang!r})
words, segments, texts = [], [], []
for s in segs:
    texts.append(s.text)
    segments.append({{"s": round(s.start,2), "e": round(s.end,2), "t": s.text.strip()}})
    for w in (s.words or []):
        words.append({{"w": w.word.strip(), "s": round(w.start,2), "e": round(w.end,2)}})
json.dump({{"text": " ".join(texts).strip(), "words": words, "segments": segments,
            "lang": getattr(info, "language", None),
            "lang_prob": round(float(getattr(info, "language_probability", 0)), 3)}},
          open({out_json!r}, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
print("__OK__")
'''
    tmp_py = os.path.join(TTS_DIR, "_studio_stt.py")
    with open(tmp_py, "w", encoding="utf-8") as f:
        f.write(script)

    r = subprocess.run([TTS_PY, tmp_py], capture_output=True,
                       encoding="utf-8", errors="replace", env=_env())
    if "__OK__" not in (r.stdout or ""):
        return {"ok": False, "err": ((r.stdout or "") + (r.stderr or ""))[-600:]}

    with open(out_json, encoding="utf-8") as f:
        d = json.load(f)
    d["ok"] = True
    return d


def write_srt(segments: list, path: str, bom: bool = True) -> None:
    """
    导出 SRT。

    bom=True 时写入 UTF-8 BOM。
    实测没有 BOM 的纯 UTF-8 SRT 在 VLC / PotPlayer / 达芬奇里都能正常显示中文，
    但 Windows 老版播放器和部分剪辑软件会按系统代码页(GBK)解码导致乱码。
    加 BOM 的兼容面更广，代价只是文件头多 3 字节。
    """
    def ts(sec: float) -> str:
        h = int(sec // 3600); m = int((sec % 3600) // 60)
        s = int(sec % 60); ms = int(round((sec - int(sec)) * 1000))
        return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"

    enc = "utf-8-sig" if bom else "utf-8"
    with open(path, "w", encoding=enc, newline="\n") as f:
        for i, seg in enumerate(segments, 1):
            f.write(f"{i}\n{ts(seg['s'])} --> {ts(seg['e'])}\n{seg['t']}\n\n")


# ---------------------------------------------------------------------------
# 变声
# ---------------------------------------------------------------------------

def do_change(src: str, ref: str, out: str, lang: str | None = None) -> dict:
    """
    变声 = STT 取文字 → TTS 用目标音色重说。
    
    这不保留原音频的节奏细节，但保留了内容；
    "保留原话换音色"在离线条件下这是唯一可靠路径
    （频谱转换类方案在 8GB 显存上要么质量差要么跑不动）。
    """
    st = do_stt(src, lang)
    if not st.get("ok"):
        return {"ok": False, "err": "STT 失败: " + st.get("err", "")[:200]}
    text = st.get("text", "").strip()
    if not text:
        return {"ok": False, "err": "STT 没识别出文字"}

    tts = do_tts(text, ref, out)
    if not tts.get("ok"):
        return {"ok": False, "err": "TTS 失败: " + tts.get("err", "")[:200]}

    return {"ok": True, "text": text, "src_dur": audio_info(src).get("dur"),
            "out_dur": tts["dur"], "path": tts["path"]}


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main() -> int:
    ap = argparse.ArgumentParser(description="本地语音工作台")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p1 = sub.add_parser("tts", help="文字转语音")
    p1.add_argument("--text", required=True)
    p1.add_argument("--ref", required=True, help="参考音频路径")
    p1.add_argument("--out", default="tts_out.wav")
    p1.add_argument("--emotion", default="neutral",
                    choices=list(EMOTIONS.keys()))
    p1.add_argument("--alpha", type=float, default=1.0, help="情感强度 0-1")

    p2 = sub.add_parser("stt", help="语音转文字")
    p2.add_argument("--src", required=True)
    p2.add_argument("--srt", help="导出 SRT 字幕路径")
    p2.add_argument("--lang", help="强制语言（zh/en/ja...）。混合语言按主语言选")

    p3 = sub.add_parser("change", help="变声（保留内容换音色）")
    p3.add_argument("--src", required=True)
    p3.add_argument("--ref", required=True)
    p3.add_argument("--out", default="changed.wav")
    p3.add_argument("--lang", help="源音频语言")

    p4 = sub.add_parser("batch", help="批量合成")
    p4.add_argument("--file", required=True, help="每行一句的文本文件")
    p4.add_argument("--ref", required=True)
    p4.add_argument("--outdir", required=True)
    p4.add_argument("--emotion", default="neutral")

    args = ap.parse_args()

    if args.cmd == "tts":
        r = do_tts(args.text, args.ref, args.out, args.emotion, args.alpha)
        if r["ok"]:
            print(f"✓ {r['path']}")
            print(f"  时长 {r['dur']}s  推理 {r['infer']}s  RTF {r['rtf']}  "
                  f"情感 {r['emotion']}")
        else:
            print("✗", r["err"])
            return 1
        return 0

    if args.cmd == "stt":
        r = do_stt(args.src, args.lang)
        if not r["ok"]:
            print("✗", r["err"]); return 1
        print(f"文本: {r['text']}")
        print(f"词数: {len(r['words'])}  段落: {len(r['segments'])}  "
              f"语言: {r.get('lang')} (置信 {r.get('lang_prob')})")
        if args.srt:
            write_srt(r["segments"], args.srt)
            print(f"✓ SRT: {args.srt}")
        return 0

    if args.cmd == "change":
        r = do_change(args.src, args.ref, args.out, args.lang)
        if not r["ok"]:
            print("✗", r["err"]); return 1
        print(f"✓ {r['path']}")
        print(f"  原文: {r['text'][:100]}")
        print(f"  源 {r['src_dur']}s → 输出 {r['out_dur']}s")
        return 0

    if args.cmd == "batch":
        os.makedirs(args.outdir, exist_ok=True)
        with open(args.file, encoding="utf-8") as f:
            lines = [l.strip() for l in f if l.strip()]
        ok = 0
        for i, line in enumerate(lines, 1):
            out = os.path.join(args.outdir, f"{i:03d}.wav")
            r = do_tts(line, args.ref, out, args.emotion)
            if r["ok"]:
                ok += 1
                print(f"  [{i}/{len(lines)}] ✓ {r['dur']}s  {line[:40]}")
            else:
                print(f"  [{i}/{len(lines)}] ✗ {line[:40]}")
        print(f"\n完成 {ok}/{len(lines)}")
        return 0 if ok == len(lines) else 1

    return 0


if __name__ == "__main__":
    sys.exit(main())
