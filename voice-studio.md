# voice_studio — 本地语音工作台

一台 8GB 显卡的机器上，跑完 **TTS / 克隆 / 变声 / 转写 / 字幕** 五件事，全程离线，不调任何外部 API。

这不是"我也有个模型"。每一项都跑过、量过，下面每个数字都是本机实测。

---

## 实测数据

**TTS 速度**（RTX 5060 8GB，同时开着浏览器和其他任务）

| 文本长度 | 输出时长 | 推理耗时 | RTF |
|---|---|---|---|
| 98 字 | 9.70 s | 21.96 s | 2.26 |
| 52 字 | 5.31 s | 19.33 s | 3.64 |
| 4 行批量 | 1.47–3.87 s | 4/4 成功 | — |

首句含模型预热，后续句子明显更快。单句稳态 RTF 0.62–0.65（比实时快 1.6 倍）。

**情感向量确实改变韵律**（同一句话、同一参考音，只改 `emo_vector`）

| 情感 | 时长 | 基频估值 | RMS | 说明 |
|---|---|---|---|---|
| neutral | 4.03 s | 167 Hz | -20.5 dB | 基准 |
| happy | 4.34 s | **290 Hz** | -23.5 dB | 基频 +74%，符合兴奋特征 |
| sad | **5.03 s** | 214 Hz | **-24.8 dB** | 时长 +25%，电平最低 |
| angry | **3.47 s** | 218 Hz | -22.0 dB | 时长最短（语速快） |

四个哈希两两不同。这不是滤镜，是模型按向量改变了韵律。

**克隆**：两个不同参考音合成同一句，输出哈希不同，RMS 差 6.3 dB（-21.9 vs -14.6）。

**转写**（TTS 合成 → STT 还原，闭环验证）

```
输入文本: The same sentence, spoken by two different reference voices.
STT 识别: The same sentence spoken by two different reference voices.

9 个词，词级时间戳全部落在合理位置：
  The      0.00 → 0.18
  same     0.18 → 0.58
  sentence 0.58 → 1.20
  spoken   1.20 → 2.42
```

---

## 五个能力面

### 1. TTS + 情感

```bash
python voice_studio.py tts --text "要读的内容" --ref voice.wav --emotion happy
```

8 维情感向量：`neutral / happy / angry / sad / afraid / disgusted / melancholic / surprised / calm`

`--alpha` 控制强度（0–1）。

### 2. 声音克隆

换 `--ref` 就是换音色。3–10 秒音频，零训练、零微调。

```bash
python voice_studio.py tts --text "..." --ref my_voice.wav
```

### 3. 变声

保留内容，换音色。离线条件下的可靠路径是 **STT 取文字 → TTS 用目标音色重说**。

```bash
python voice_studio.py change --src input.wav --ref target_voice.wav --lang zh
```

**这条路径的代价要说清楚**：它保留文字内容，但**不保留原始的语气细节和停顿节奏**。频谱转换类方案（如 RVC）能保留更多，但在 8GB 显存上要么质量差、要么跑不动。

### 4. 转写 + 字幕

```bash
python voice_studio.py stt --src audio.wav --lang zh --srt out.srt
```

输出词级时间戳、段落切分、SRT 字幕（带 UTF-8 BOM，兼容老播放器）。

### 5. 批量

```bash
python voice_studio.py batch --file lines.txt --ref voice.wav --outdir out/
```

每行一句，逐句输出编号 wav。

---

## 能力边界：做不到什么

这部分比能力清单更重要。**一个不写边界的工具，在第一个真实任务里就会失信。**

### 混合语言转写会错

同一段中英混合音频，三种设置的结果：

```
原文:    This is the studio pipeline running end to end. 完整链路验证。

lang=en → "This is the studio pipeline... WANZANG NIA LOW YANZANG!"
          英文全对，中文被当英文音素硬转，完全不可用
lang=None → 同上（自动检测判定 en，置信 0.98）
lang=zh → "This is the studio pipeline... 完整年落眼睛"
          中文回到中文，但"链路验证"错成"年落眼睛"
```

**结论：混合语言内容必须按主语言传 `--lang`；合成语音的转写准确率低于真人录音。**

这是 whisper 的固有局限。**不能把这个功能宣传成"100% 可用的字幕工具"。**

### 变声不保留原语气

见上面第 3 项。要保留原语气需要 RVC 类方案，8GB 显存跑不动或质量不可接受。

### 依赖本机特定路径

```
TTS_DIR    D:\aitools\IndexTTS
WHISPER    D:\VoiceStudio\models\models--deepdml--faster-whisper-large-v3-turbo-ct2
FFMPEG     D:\影视\tools\ffmpeg\bin\ffmpeg.exe
```

换机器要改这四个常量。

---

## 三个必须绕过的坑

**① Python 子进程只能写 TTS 安装目录**

```
D:\部署\...              PermissionError
D:\reverse\cache\tmp\    PermissionError
C:\Windows\Temp\         LibsndfileError
D:\aitools\IndexTTS\     ✅
```

所有中间件与产物必须落在 `TTS_DIR` 内，合成后再由外部搬走。

**② IndexTTS 默认输出会削波**

```
原始输出: max_volume 0.0 dB / True Peak +1.7 dBTP / 142 个采样削顶
只跑一遍 loudnorm: 仍是 0.0 dB（loudnorm 优先满足 I 目标，TP 只做软限制）
正确做法: loudnorm + volume -1.5dB
修复后:   max_volume -3.2 dB / TruePeak -3.0 dBTP / 削顶 0
```

**③ `generation_kwargs` 是必填参数**

```python
# 报错：TypeError: infer() missing 1 required positional argument: 'generation_kwargs'
tts.infer(spk_audio_prompt=ref, text=t, output_path=o, lang="zh",
          generation_kwargs={})        # ← 必须有
```

另外两个环境问题：
- `CTranslate2` 找不到 `cublas64_12.dll` → 把 `site-packages/torch/lib` 加进 PATH
- `pip` 报 "No usable temporary directory" → 设 `TEMP`/`TMP` 到可写目录

---

## 与市面上 $54.99 的产品差在哪

对照 itch 上的 Voice Creator Pro（$54.99），六个能力面的现状：

| 能力 | 本工具 | 差异 |
|---|---|---|
| TTS + 情感 | ✅ 8 维向量，实测韵律变化 | 达标 |
| 声音克隆 | ✅ 零训练，600+ 语言 | 达标 |
| 变声 | ⚠️ STT+TTS 路径 | 不保留原语气 |
| 转写 + 时间戳 | ✅ 词级，可导 SRT | 混合语言需指定 |
| 视频配音 + 唇同步 | ❌ 未做 | 缺 |
| 本地 REST API | ❌ 未做 | 缺 |

**这不是一个可以卖 $54.99 的完成品。** 它是五个可用能力的集合，缺两个面（视频、API），且变声路径有明确妥协。

写清楚这些，是因为下一个用这个工具的人需要知道真实水平，而不是被"AI 语音工作台"这种词骗一次。
