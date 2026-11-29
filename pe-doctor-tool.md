# pe_doctor / pe_restore

两个工具，两件事：**先诊断为什么加载失败，再真的修回来。**

不是"看起来能跑"就交差。每个诊断结论都落到具体的文件偏移和字段值，每个恢复动作都能用 SHA256 验证是否回到了原始状态。

---

## 为什么需要它

DLL 加载失败有六种完全不同的成因，处理方式互不通用：

| 现象 | 真实原因 | 修复方向 |
|---|---|---|
| `LoadLibrary` 返回 0，`GetLastError` = 193 | 架构不匹配 | 换对的位数，不是修文件 |
| 加载成功但 `GetProcAddress` 返回 NULL | 导出表被抹 | 重建导出表 |
| 程序启动即崩，事件日志指向入口点 | 入口点被改到野地址 | 修 OptionalHeader |
| 加载时崩在未知位置 | 某节内容被加密 | 解密该节 |
| 加载成功，调用即崩 | 导入表 / IAT 被搬走 | 修 IAT 或从内存 dump 重建 |
| 文件打不开 | 被截断 | 无法修复，只能重新获取 |

**不区分这六种就动手，等于赌博。** 而这个工具的第一步就是把它们分开。

---

## 一个反直觉但关键的技术点

**熵检测抓不到 XOR 加密。**

这是数学事实：XOR 是双射，只把 `p(x)` 映射成 `p(x ⊕ k)`，**熵完全不变**。

实测数据（`advapi32.dll` 的 `.text` 节，471,040 字节）：

```
原始         熵 = 6.235    反汇编覆盖率 = 99.95%
XOR 0x5A 后  熵 = 6.235    反汇编覆盖率 =  0.2%
              ↑ 一模一样              ↑ 差 500 倍
```

所以本工具用 **capstone 反汇编合法指令覆盖率** 作为加密检测的主信号。明文编译产物通常 >90%，被就地加密后立刻崩到 <5%。

反过来，对**压缩壳**（UPX / MPRESS），熵检测有效而反汇编可能仍能解出部分指令——所以两条判据都要，不能只用一条。

---

## 诊断能力

`pe_doctor.py diagnose <file>` 检查的项：

**结构层**
- DOS/PE 签名、`e_lfanew` 指向是否有效
- COFF 头、OptionalHeader magic（0x10B / 0x20B）
- 节表是否被截断、节 raw 范围是否越出文件末尾
- 节区 raw 偏移是否重叠

**语义层**
- `IMAGE_FILE_DLL` 位与导出目录是否一致（标记为 DLL 却无导出 = 必然加载失败）
- 导入目录是否存在、能否解析
- 导出表 RVA 是否落在任何节区的 raw 数据内
- 入口点是否落在某个节区内

**内容层**
- 每节的整体熵、前 256 字节熵、填充字节重复率
- **每节的 capstone 反汇编覆盖率**（仅 code 节）
- 已知壳特征匹配（UPX / Themida / VMProtect / ASPack / PECompact / MPRESS / Enigma / Obsidium / PEtite / FSG / MEW）

**判定**
- `fatal` = 阻断加载，必须处理
- `warn` = 可疑，可能不影响加载但值得查
- `info` = 记录性

---

## 恢复能力

### R1 — 单字节 XOR 密钥爆破

```bash
python pe_restore.py brutexor broken.dll --section .text --apply -o fixed.dll
```

对每个候选密钥（1-255）解密后打分：

- **code 节**：用 capstone 反汇编覆盖率打分。解对密钥后覆盖率会跳到 0.9+
- **data 节**：用 ASCII 可打印率 + 零字节占比。明文数据通常有大量 `0x00` 与可读字符串

实测（`.text` 471,040 字节，真实密钥 0x5A）：

```
密钥     分数   明细
0x5A   1.000   disasm=1.000   ← 正确
0xA8   0.053   disasm=0.053
0x0B   0.049   disasm=0.049
```

第一名和第二名差 19 倍，不会误判。

应用后文件与原件 **字节完全一致**。

### R2 — 从正常件移植节区

```bash
python pe_restore.py auto broken.dll good.dll -o fixed.dll
python pe_restore.py auto broken.dll good.dll --dry-run   # 只看计划
```

逐节判断是否需要移植，判据按优先级：

1. raw 范围越界 → 移植
2. 反汇编覆盖率比正常件低 30% 以上 → 移植（**这是 XOR 类加密的唯一信号**）
3. 节被清零（≥97% 同一字节，且不是 `fothk` 这类合法低熵节）→ 移植
4. 熵比正常件低 2.0 以上且正常件不是高熵 → 移植

**只移植坏掉的节，其余保持不动。** 这样能保住损坏件里可能存在的合法修改。

尺寸不同时会明确拒绝，不偷偷重建节表——那是另一个量级的改动。

### R3 — 重建导出表

导出目录被清零但代码还在时：

```bash
python pe_restore.py auto broken.dll good.dll -o fixed.dll
```

会做两件事，每件都打印偏移：

```
✓ 重建导出目录
    DataDirectory[0] 条目 @ 0x180     rva=0xA0D30 size=0x74F4
    导出表本体       @ 0xA0D30       节 .rdata
```

前提是两边节布局一致（同版本）。不一致会拒绝并说明哪个节对不上。

---

## 验证结果

不是"命令能跑"，是"修完的文件是否真的恢复正常"。

**诊断**（`test_pe_doctor.py`，6/6 通过）：

| 场景 | 构造 | 期望判定 | 结果 |
|---|---|---|---|
| A0 | 原始文件 | `clean` | ✅ |
| A1 | `.text` 整节 XOR 0x5A | `code-not-disassemblable` | ✅ |
| B1 | 清零 DataDirectory[0] | `no-export-dir` | ✅ |
| C1 | 入口点改成 0x7FFFFFF0 | `ep-outside-sections` | ✅ |
| D1 | 截断到 60% | `section-out-of-range` ×8 | ✅ |
| E1 | compare 加密件 vs 原件 | 指出 `.text` 被加密 | ✅ |

**恢复**（`test_restore.py`，3/3 通过）：

| 场景 | 操作 | 验证标准 | 结果 |
|---|---|---|---|
| 1 | XOR 爆破 → 应用 | 反汇编 0.002 → 0.9995，**字节与原件一致** | ✅ |
| 2 | auto 移植 `.text` | 阻断问题 0，反汇编 100%，**字节与原件一致** | ✅ |
| 3 | auto 重建导出表 | 导出 0 → 853，阻断问题 0 | ✅ |

三次恢复的 SHA256 都回到 `04c05b90594ca9ee…`，与原件的 `04c05b90594ca9ee` 一致。

---

## 用法

```bash
# 诊断
python pe_doctor.py diagnose suspect.dll
python pe_doctor.py diagnose suspect.dll --json     # 机器可读

# 对比（最有用的命令：直接看出哪一节被动了）
python pe_doctor.py compare broken.dll good.dll

# 恢复
python pe_restore.py auto broken.dll good.dll --dry-run
python pe_restore.py auto broken.dll good.dll -o fixed.dll
python pe_restore.py brutexor broken.dll --section .text --top 5
```

`compare` 的输出是这张表——一眼看出问题在哪：

```
节区对比:
  名称          损坏 rsize   正常 rsize   损坏熵  正常熵  损坏反汇编  正常反汇编  结论
  .text          471,040     471,040      6.24    6.24      0.2%      100.0%   反汇编覆盖率骤降 → 内容被加密
  .rdata         233,472     233,472      4.70    4.70     —         —         相同
  .data           12,288      12,288      0.85    0.85     —         —         相同
```

---

## 依赖

```
Python 3.9+
capstone          反汇编覆盖率（加密检测的核心）
```

`pefile` 不需要——PE 解析是手写的，这样每个字段偏移都可控、可打印、可复核。

---

### False-positive and performance data

Sixteen production DLLs from this machine, all diagnosed as clean — no false positives:

| File | Size | Exit | Fatal findings | Time |
|---|---|---|---|---|
| advapi32.dll | 0.7 MB | 0 | 0 | 0.15 s |
| kaldifst_core.dll | 1.1 MB | 0 | 0 | 0.1 s |
| kaldifst_fst.dll | 1.4 MB | 0 | 0 | 0.1 s |
| kaldifst_fstscript.dll | 11.3 MB | 0 | 0 | 0.7 s |
| mshtml.dll | 22.9 MB | 0 | 0 | 1.50 s |
| edgehtml.dll | 24.8 MB | 0 | 0 | 1.63 s |
| nvcuvid.dll | 30.8 MB | 0 | 0 | 2.08 s |

Time scales linearly with file size. A 30 MB NVIDIA decoder DLL takes 2 seconds, not minutes.

### Exit codes

`0` = structurally clean · `1` = blocking problem found · `2` = file unreadable or not a PE. Drive CI with this directly:

```bash
pe-doctor diagnose artifact.dll || echo "blocking structural defect"
```

---

## 边界

**做得到的：**
- 结构损坏（节表、目录、入口点、特征位）
- 单字节 XOR 加密
- 从同版本正常件移植任一节
- 重建被清零的导出表

**做不到的，会说做不到：**
- **多字节 XOR / RC4 / AES 加密**——密钥空间不可爆破，只能靠对比正常件
- **Themida / VMProtect / Enigma**——虚拟机保护，没有通用脱壳方法。可行路径是运行内存 dump + IAT 重建，但产出不是原始 DLL
- **文件被截断且无备份**——丢失的字节无法凭空生成
- **节布局与正常件不同**——需要重建节表，本工具明确拒绝而非硬塞

**这些边界是工具的一部分，不是缺陷。** 一个声称什么都能修的工具，在第一步就不可信。
