#!/usr/bin/env python3
"""
pe_doctor.py — PE/DLL 分析与恢复工具

用途：诊断一个 DLL/EXE 为什么加载失败，并给出可执行的恢复路径。

设计原则：
1. 先诊断，再动手。不看清损坏类型就替换字节是赌博。
2. 每一步结论都落到具体字段和文件偏移，可复核。
3. 恢复动作都是显式命令，不自动改文件——原件永远保留。

用法：
    python pe_doctor.py diagnose  target.dll
    python pe_doctor.py compare   broken.dll  good.dll
    python pe_doctor.py unpack    packed.dll  -o out/     # 尝试常见壳
    python pe_doctor.py fixheader broken.dll  -o fixed.dll
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import shutil
import struct
import sys
from dataclasses import dataclass, field, asdict
from typing import Optional

# Windows 控制台在非 UTF-8 代码页下会把手写报告里的中文压成 cp936 乱码。
# 把 stdout/stderr 强制为 UTF-8，坏字节替换而不是抛异常。
if sys.platform == "win32":
    for _stream_name in ("stdout", "stderr"):
        _s = getattr(sys, _stream_name, None)
        if _s is not None and hasattr(_s, "reconfigure"):
            try:
                _s.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


# ----------------------------------------------------------------------------
# PE 结构常量
# ----------------------------------------------------------------------------

DOS_MAGIC = b"MZ"
PE_MAGIC = b"PE\0\0"

# Data directory 索引
DIR_EXPORT = 0
DIR_IMPORT = 1
DIR_RESOURCE = 2
DIR_EXCEPTION = 3
DIR_SECURITY = 4
DIR_BASERELOC = 5
DIR_DEBUG = 6
DIR_TLS = 9
DIR_IAT = 12
DIR_DELAY_IMPORT = 13

DIR_NAMES = {
    0: "Export", 1: "Import", 2: "Resource", 3: "Exception",
    4: "Security", 5: "BaseReloc", 6: "Debug", 7: "Architecture",
    8: "GlobalPtr", 9: "TLS", 10: "LoadConfig", 11: "BoundImport",
    12: "IAT", 13: "DelayImport", 14: "CLR", 15: "Reserved",
}

# 常见壳的特征（节名 / 入口点前若干字节）
PACKER_SIGNS = {
    "UPX": {"sections": [b"UPX0", b"UPX1", b"UPX2"], "ep_bytes": [b"\x60\xbe"]},
    "Themida": {"sections": [b".themida", b".winlice"], "ep_bytes": []},
    "VMProtect": {"sections": [b".vmp0", b".vmp1", b".vmp2"], "ep_bytes": []},
    "ASPack": {"sections": [b".aspack", b".adata"], "ep_bytes": [b"\x60\xe8"]},
    "PECompact": {"sections": [b"pec1", b"pec2"], "ep_bytes": []},
    "MPRESS": {"sections": [b".MPRESS1", b".MPRESS2"], "ep_bytes": []},
    "Enigma": {"sections": [b".enigma1", b".enigma2"], "ep_bytes": []},
    "Obsidium": {"sections": [b".obsidium"], "ep_bytes": []},
    "PEtite": {"sections": [b".petite"], "ep_bytes": []},
    "FSG": {"sections": [b".fsg"], "ep_bytes": []},
    "MEW": {"sections": [b"MEW"], "ep_bytes": []},
}

# 节区权限位
SCN_CNT_CODE = 0x00000020
SCN_CNT_INITIALIZED_DATA = 0x00000040
SCN_CNT_UNINITIALIZED_DATA = 0x00000080
SCN_MEM_EXECUTE = 0x20000000
SCN_MEM_READ = 0x40000000
SCN_MEM_WRITE = 0x80000000


def entropy(data: bytes) -> float:
    """Shannon 熵，0-8。>7.2 通常意味着加密或高压缩。"""
    if not data:
        return 0.0
    counts = [0] * 256
    for b in data:
        counts[b] += 1
    n = len(data)
    import math
    h = 0.0
    for c in counts:
        if c:
            p = c / n
            h -= p * math.log2(p)
    return h


def fmt_flags(characteristics: int) -> str:
    """把节区 characteristics 翻译成人话。"""
    parts = []
    if characteristics & SCN_MEM_READ:
        parts.append("R")
    if characteristics & SCN_MEM_WRITE:
        parts.append("W")
    if characteristics & SCN_MEM_EXECUTE:
        parts.append("X")
    kind = []
    if characteristics & SCN_CNT_CODE:
        kind.append("code")
    if characteristics & SCN_CNT_INITIALIZED_DATA:
        kind.append("data")
    if characteristics & SCN_CNT_UNINITIALIZED_DATA:
        kind.append("bss")
    return ("/".join(parts) or "-") + ((" " + "+".join(kind)) if kind else "")


# ----------------------------------------------------------------------------
# 数据结构
# ----------------------------------------------------------------------------

# 已知的、内容本就接近单一字节的合法节。不要当成"被清零"。
# fothk / .fothk 是 MSVC 产生的 forwarder thunk 节，内容就是重复的跳转桩。
BENIGN_LOW_ENTROPY_SECTIONS = {
    "fothk", ".fothk", ".didat", ".tls", ".gfids", ".00cfg",
}

# capstone 反汇编抽样参数
DISASM_SAMPLE = 4096        # 每节取多少字节做反汇编
DISASM_VALID_MIN = 0.72     # 合法指令覆盖率下限；低于此判定"不像明文代码"


def disasm_valid_ratio(body: bytes, bits: int = 64) -> Optional[float]:
    """
    用 capstone 反汇编一段字节，返回"能解码成合法指令的字节占比"。

    这是检测就地加密最可靠的手段：
      - 熵检测对 XOR 完全失效（XOR 是双射，不改熵）
      - 但 XOR 之后的 x86 指令流几乎必然出现大量非法编码
      - 明文的编译产物覆盖率通常 >0.9

    返回 None 表示 capstone 不可用。
    """
    try:
        import capstone
    except Exception:
        return None
    try:
        mode = capstone.CS_MODE_64 if bits == 64 else capstone.CS_MODE_32
        md = capstone.Cs(capstone.CS_ARCH_X86, mode)
        md.detail = False
        sample = body[:DISASM_SAMPLE]
        if len(sample) < 64:
            return None
        decoded = 0
        for insn in md.disasm(sample, 0x1000):
            if insn.size <= 0:
                break
            decoded += insn.size
            if decoded >= len(sample):
                break
        return round(decoded / len(sample), 4)
    except Exception:
        return None


@dataclass
class Section:
    index: int
    name: str
    virtual_address: int
    virtual_size: int
    raw_pointer: int
    raw_size: int
    characteristics: int
    entropy: float = 0.0
    first_bytes_hex: str = ""
    # 前 256 字节的熵。用来判断"节内熵突变"。
    head_entropy: float = 0.0
    zero_ratio: float = 0.0
    # capstone 反汇编合法指令覆盖率（仅对 code 节计算）
    disasm_ratio: Optional[float] = None

    @property
    def perms(self) -> str:
        return fmt_flags(self.characteristics)

    @property
    def is_rwx(self) -> bool:
        return bool(self.characteristics & SCN_MEM_EXECUTE
                    and self.characteristics & SCN_MEM_WRITE)

    @property
    def is_code(self) -> bool:
        return bool(self.characteristics & SCN_CNT_CODE)

    @property
    def looks_packed(self) -> bool:
        """整体高熵。压缩壳或整节强加密。"""
        return self.entropy >= 7.2 and self.raw_size > 512

    @property
    def looks_encrypted_head(self) -> bool:
        """节开头熵异常高。"""
        return self.head_entropy >= 7.4 and self.raw_size > 256

    @property
    def looks_not_code(self) -> bool:
        """
        可执行节，但反汇编覆盖率异常低 —— 内容不是明文 x86 指令。
        这是熵检测抓不到的 XOR / 弱混淆的唯一可靠信号。
        """
        if not self.is_code or self.raw_size < 512 or self.disasm_ratio is None:
            return False
        return self.disasm_ratio < DISASM_VALID_MIN

    @property
    def looks_wiped(self) -> bool:
        """整节几乎全 0 或全同一字节，且不是已知的合法低熵节。"""
        if self.raw_size <= 1024:
            return False
        if self.name.lower() in BENIGN_LOW_ENTROPY_SECTIONS:
            return False
        return self.zero_ratio >= 0.97


@dataclass
class Finding:
    """一条诊断结论。severity 决定它是否阻断加载。"""
    code: str
    severity: str          # fatal | warn | info
    message: str
    evidence: str = ""
    action: str = ""


@dataclass
class Report:
    path: str
    size: int
    sha256: str
    is_pe: bool = False
    is_dll: bool = False
    machine: str = ""
    magic: str = ""
    entry_point: int = 0
    image_base: int = 0
    subsystem: str = ""
    dll_characteristics: int = 0
    timestamp: int = 0
    sections: list = field(default_factory=list)
    directories: dict = field(default_factory=dict)
    imports: list = field(default_factory=list)
    exports: list = field(default_factory=list)
    findings: list = field(default_factory=list)
    packer_guess: list = field(default_factory=list)
    overall_entropy: float = 0.0


# ----------------------------------------------------------------------------
# 解析
# ----------------------------------------------------------------------------

MACHINES = {
    0x014c: "i386", 0x8664: "x64", 0x01c0: "ARM", 0xaa64: "ARM64",
    0x0200: "IA64", 0x01c4: "ARMv7",
}
SUBSYSTEMS = {
    1: "NATIVE", 2: "WINDOWS_GUI", 3: "WINDOWS_CUI",
    7: "POSIX_CUI", 9: "WINDOWS_CE", 10: "EFI_APPLICATION",
}


def parse_pe(path: str) -> Report:
    with open(path, "rb") as f:
        data = f.read()

    rep = Report(
        path=os.path.abspath(path),
        size=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
        overall_entropy=round(entropy(data), 3),
    )

    if len(data) < 0x40 or data[:2] != DOS_MAGIC:
        rep.findings.append(Finding(
            "not-mz", "fatal", "文件不以 MZ 开头，不是 PE 文件",
            evidence=f"首 2 字节: {data[:2].hex()}",
            action="确认拿到的是完整原始文件；若被截断需重新获取"))
        return rep

    e_lfanew = struct.unpack_from("<I", data, 0x3C)[0]
    if e_lfanew + 4 > len(data) or data[e_lfanew:e_lfanew + 4] != PE_MAGIC:
        rep.findings.append(Finding(
            "no-pe-header", "fatal", "DOS 头里的 e_lfanew 指向处没有 PE\\0\\0 签名",
            evidence=f"e_lfanew=0x{e_lfanew:X}, 该处={data[e_lfanew:e_lfanew+8].hex()}",
            action="PE 头被破坏或文件被加壳；对比原始安装包中的同名文件"))
        return rep

    rep.is_pe = True
    coff = e_lfanew + 4
    if coff + 20 > len(data):
        rep.findings.append(Finding("truncated-coff", "fatal", "COFF 头不完整，文件被截断"))
        return rep

    (machine, nsec, timestamp, _symptr, _nsyms, optsize,
     characteristics) = struct.unpack_from("<HHIIIHH", data, coff)

    rep.machine = MACHINES.get(machine, f"0x{machine:04X}")
    rep.timestamp = timestamp
    rep.is_dll = bool(characteristics & 0x2000)

    opt = coff + 20
    if opt + 2 > len(data):
        rep.findings.append(Finding("truncated-opt", "fatal", "可选头不完整"))
        return rep

    magic = struct.unpack_from("<H", data, opt)[0]
    if magic == 0x10B:
        rep.magic = "PE32"
        dd_off, base_off = opt + 96, opt + 28
    elif magic == 0x20B:
        rep.magic = "PE32+"
        dd_off, base_off = opt + 112, opt + 24
    else:
        rep.findings.append(Finding(
            "bad-opt-magic", "fatal", "可选头 magic 不是 0x10B / 0x20B",
            evidence=f"magic=0x{magic:04X}",
            action="可选头被损坏；这通常意味头部被加密或截断"))
        return rep

    try:
        rep.image_base = struct.unpack_from("<Q" if rep.magic == "PE32+" else "<I", data, base_off)[0]
        rep.entry_point = struct.unpack_from("<I", data, opt + 16)[0]
        rep.subsystem = SUBSYSTEMS.get(
            struct.unpack_from("<H", data, opt + 68)[0], "?")
        rep.dll_characteristics = struct.unpack_from("<H", data, opt + 70)[0]
    except struct.error:
        rep.findings.append(Finding("opt-fields", "fatal", "可选头关键字段读取越界"))

    # ---- 数据目录 ----
    ndirs = struct.unpack_from("<I", data, dd_off - 4)[0]
    ndirs = min(ndirs, 16)
    for i in range(ndirs):
        off = dd_off + i * 8
        if off + 8 > len(data):
            break
        rva, sz = struct.unpack_from("<II", data, off)
        if rva or sz:
            rep.directories[DIR_NAMES.get(i, str(i))] = {"rva": rva, "size": sz}

    # ---- 节区 ----
    sec_off = opt + optsize
    for i in range(min(nsec, 96)):
        o = sec_off + i * 40
        if o + 40 > len(data):
            rep.findings.append(Finding(
                "truncated-sections", "fatal",
                "节区表被截断",
                evidence=f"需要 0x{o+40:X}，文件只有 0x{len(data):X}"))
            break
        raw_name = data[o:o + 8]
        name = raw_name.rstrip(b"\0").decode("latin-1", "replace")
        vsize, vaddr, rsize, rptr = struct.unpack_from("<IIII", data, o + 8)
        chars = struct.unpack_from("<I", data, o + 36)[0]

        sec = Section(i, name, vaddr, vsize, rptr, rsize, chars)

        if rsize and rptr + rsize <= len(data):
            body = data[rptr:rptr + rsize]
            sec.entropy = round(entropy(body), 3)
            sec.first_bytes_hex = body[:16].hex()
            head = body[:256]
            sec.head_entropy = round(entropy(head), 3) if head else 0.0
            # 最常见的填充字节占比：0x00 或 0xCC
            sec.zero_ratio = round(max(body.count(0x00), body.count(0xCC)) / len(body), 4)
            if chars & SCN_CNT_CODE:
                sec.disasm_ratio = disasm_valid_ratio(
                    body, 64 if rep.magic == "PE32+" else 32)
        elif rsize:
            sec.entropy = -1.0
            rep.findings.append(Finding(
                "section-out-of-range", "fatal",
                f"节区 {name} 的 raw 范围超出文件末尾",
                evidence=f"rptr=0x{rptr:X} rsize=0x{rsize:X} filesize=0x{len(data):X}",
                action="文件被截断，或节表被人为篡改"))

        rep.sections.append(sec)

    # ---- 判断 DLL 性质 ----
    if not rep.is_dll:
        rep.findings.append(Finding(
            "not-dll", "info",
            "文件头未标记为 DLL（IMAGE_FILE_DLL 位未置）",
            evidence=f"Characteristics=0x{characteristics:04X}",
            action="若这原本是 DLL，说明头部特征位被改动过"))

    # ---- 关键目录检查 ----
    exp = rep.directories.get("Export")
    if rep.is_dll and not exp:
        rep.findings.append(Finding(
            "no-export-dir", "fatal",
            "标记为 DLL 但没有导出目录 —— 任何程序都无法通过 GetProcAddress 找到它",
            evidence="DataDirectory[0] = 0",
            action="导出表被抹除。需从原始版本恢复导出表，或用 .def 重建"))
    elif exp:
        rep.exports = _parse_exports(data, exp, rep)

    imp = rep.directories.get("Import")
    if not imp:
        rep.findings.append(Finding(
            "no-import-dir", "warn",
            "没有导入目录",
            evidence="DataDirectory[1] = 0",
            action="可能是纯资源 DLL，也可能是导入表被加壳程序搬到了别处"))
    else:
        rep.imports = _parse_imports(data, imp, rep)

    # ---- 壳特征 ----
    ep_sec = _section_of_rva(rep, rep.entry_point)
    for name, sig in PACKER_SIGNS.items():
        hit = False
        if any(s in [x.name.encode("latin-1") for x in rep.sections] for s in sig["sections"]):
            hit = True
        if ep_sec and ep_sec.first_bytes_hex:
            raw = bytes.fromhex(ep_sec.first_bytes_hex)
            if any(raw.startswith(p) for p in sig["ep_bytes"] if p):
                hit = True
        if hit:
            rep.packer_guess.append(name)

    # ---- 综合判断 ----
    _overall_diagnosis(rep, ep_sec)
    return rep


def _section_of_rva(rep: Report, rva: int) -> Optional[Section]:
    for s in rep.sections:
        if s.virtual_address <= rva < s.virtual_address + max(s.virtual_size, s.raw_size):
            return s
    return None


def _rva_to_offset(rep: Report, rva: int) -> Optional[int]:
    s = _section_of_rva(rep, rva)
    if not s:
        return None
    delta = rva - s.virtual_address
    if delta >= s.raw_size:
        return None
    return s.raw_pointer + delta


def _parse_exports(data: bytes, exp: dict, rep: Report) -> list:
    """解析导出表。只取名字，不解析转发器细节。"""
    out = []
    off = _rva_to_offset(rep, exp["rva"])
    if off is None or off + 40 > len(data):
        rep.findings.append(Finding(
            "export-unreadable", "fatal",
            "导出目录指向的位置落在任何节区的 raw 数据之外",
            evidence=f"Export RVA=0x{exp['rva']:X}",
            action="导出表位置可疑；这是加壳或头部篡改的典型症状"))
        return out
    try:
        (_flags, _ts, _maj, _min, name_rva, base, nfuncs, nnames,
         funcs_rva, names_rva, ords_rva) = struct.unpack_from("<IIHHIIIIIII", data, off)
    except struct.error:
        return out

    names_off = _rva_to_offset(rep, names_rva)
    ords_off = _rva_to_offset(rep, ords_rva)
    if names_off is None or ords_off is None:
        rep.findings.append(Finding(
            "export-names-unreadable", "warn",
            "导出名字数组不在可读范围内",
            evidence=f"names RVA=0x{names_rva:X} ords RVA=0x{ords_rva:X}"))
        return out

    limit = min(nnames, 4096)
    for i in range(limit):
        no = names_off + i * 4
        oo = ords_off + i * 2
        if no + 4 > len(data) or oo + 2 > len(data):
            break
        nrva = struct.unpack_from("<I", data, no)[0]
        ordi = struct.unpack_from("<H", data, oo)[0]
        n_off = _rva_to_offset(rep, nrva)
        if n_off is None:
            continue
        end = data.find(b"\0", n_off, min(n_off + 256, len(data)))
        if end < 0:
            continue
        nm = data[n_off:end].decode("latin-1", "replace")
        out.append({"name": nm, "ordinal": base + ordi})
    return out


def _parse_imports(data: bytes, imp: dict, rep: Report) -> list:
    """解析导入表：只取 DLL 名与函数名/序号。"""
    out = []
    off = _rva_to_offset(rep, imp["rva"])
    if off is None:
        rep.findings.append(Finding(
            "import-unreadable", "warn",
            "导入目录指向的位置不可读"))
        return out

    for i in range(256):
        o = off + i * 20
        if o + 20 > len(data):
            break
        ilt, _ts, _fwd, name_rva, iat = struct.unpack_from("<IIIII", data, o)
        if name_rva == 0:
            break
        n_off = _rva_to_offset(rep, name_rva)
        if n_off is None:
            continue
        end = data.find(b"\0", n_off, min(n_off + 256, len(data)))
        if end < 0:
            continue
        dll = data[n_off:end].decode("latin-1", "replace")

        funcs = []
        thunk_rva = ilt or iat
        t_off = _rva_to_offset(rep, thunk_rva) if thunk_rva else None
        if t_off:
            width = 8 if rep.magic == "PE32+" else 4
            flag = 1 << (63 if width == 8 else 31)
            for k in range(512):
                to = t_off + k * width
                if to + width > len(data):
                    break
                val = struct.unpack_from("<Q" if width == 8 else "<I", data, to)[0]
                if val == 0:
                    break
                if val & flag:
                    funcs.append(f"#{val & 0xFFFF}")
                else:
                    f_off = _rva_to_offset(rep, val & 0x7FFFFFFF)
                    if f_off is None:
                        continue
                    fe = data.find(b"\0", f_off + 2, min(f_off + 258, len(data)))
                    if fe > 0:
                        funcs.append(data[f_off + 2:fe].decode("latin-1", "replace"))
        out.append({"dll": dll, "functions": funcs[:64], "count": len(funcs)})
    return out


def _overall_diagnosis(rep: Report, ep_sec: Optional[Section]) -> None:
    """把零散发现归拢成一句可执行的判断。"""
    packed = [s.name for s in rep.sections if s.looks_packed]
    enc_head = [s.name for s in rep.sections if s.looks_encrypted_head]
    not_code = [s.name for s in rep.sections if s.looks_not_code]
    wiped = [s.name for s in rep.sections if s.looks_wiped]

    if rep.packer_guess:
        rep.findings.append(Finding(
            "packed-known", "fatal",
            f"识别到已知保护壳: {', '.join(rep.packer_guess)}",
            evidence=f"节名/入口特征匹配；高熵节: {packed}",
            action="先脱壳再谈修复。UPX 用 upx -d；Themida/VMProtect 无通用脱壳法，"
                   "需要对比原始未加壳版本，或从运行内存 dump 后重建 IAT"))

    if packed and not rep.packer_guess:
        rep.findings.append(Finding(
            "high-entropy-sections", "fatal",
            f"以下节区整体熵 ≥7.2（强加密或高压缩）: {', '.join(packed)}",
            evidence=", ".join(f"{s.name}={s.entropy}" for s in rep.sections if s.looks_packed),
            action="该节内容不是可读代码/数据。若原版此处应为普通代码，说明整节被加密"))

    # 节内熵突变：整体熵看不出 XOR 这类弱变换，但局部特征会露馅
    if enc_head:
        detail = ", ".join(
            f"{s.name}(整体{s.entropy}/前256B {s.head_entropy})"
            for s in rep.sections if s.looks_encrypted_head)
        rep.findings.append(Finding(
            "encrypted-section-head", "fatal",
            f"以下节区开头 256 字节熵 ≥7.4，不像明文代码或数据: {', '.join(enc_head)}",
            evidence=detail,
            action="这是就地加密（含 XOR 这类弱变换）的典型特征：明文代码的填充字节被打散成随机值。"
                   "对比原始版本的同一节，可直接看出加密范围"))

    if not_code:
        detail = ", ".join(
            f"{s.name}(覆盖率{int((s.disasm_ratio or 0)*100)}%)"
            for s in rep.sections if s.looks_not_code)
        rep.findings.append(Finding(
            "code-not-disassemblable", "fatal",
            f"以下可执行节的字节无法解码为合法指令: {', '.join(not_code)}",
            evidence=f"{detail}；阈值 {int(DISASM_VALID_MIN*100)}%",
            action="加密/混淆的直接证据。注意：XOR 这类变换**不会改变熵**，"
                   "所以熵检测对此完全失效，只有反汇编覆盖率能看出来。"
                   "对比原始版本的同一节即可确定加密范围与密钥"))

    if wiped:
        rep.findings.append(Finding(
            "wiped-sections", "fatal",
            f"以下节区 ≥97% 是同一字节（被清零/抹除）: {', '.join(wiped)}",
            evidence=", ".join(f"{s.name}(重复率{s.zero_ratio})"
                              for s in rep.sections if s.looks_wiped),
            action="内容已被覆盖，无法就地还原。必须从原始安装包或备份取回这些节"))

    if ep_sec is None:
        rep.findings.append(Finding(
            "ep-outside-sections", "fatal",
            f"入口点 0x{rep.entry_point:X} 不落在任何节区内",
            evidence=f"节区 VAddr 范围: " + ", ".join(
                f"{s.name}[0x{s.virtual_address:X}-0x{s.virtual_address+max(s.virtual_size,s.raw_size):X}]"
                for s in rep.sections[:8]),
            action="入口点被改到野地址，这是典型加壳或篡改特征"))
    elif ep_sec.is_rwx:
        rep.findings.append(Finding(
            "ep-section-rwx", "warn",
            f"入口点所在节区 {ep_sec.name} 同时可写可执行 (RWX)",
            evidence=f"Characteristics=0x{ep_sec.characteristics:08X}",
            action="正常编译器不会产出 RWX 节。这说明有自解密或运行时补丁逻辑"))

    # 节区排列异常（常见于节被整体追加/篡改）
    prev_end = 0
    for s in rep.sections:
        if s.raw_pointer and s.raw_pointer < prev_end:
            rep.findings.append(Finding(
                "overlapping-sections", "warn",
                f"节区 {s.name} 的 raw 偏移与前一节区重叠",
                evidence=f"rptr=0x{s.raw_pointer:X} 前一节结束=0x{prev_end:X}"))
        prev_end = max(prev_end, s.raw_pointer + s.raw_size)

    fatal = [f for f in rep.findings if f.severity == "fatal"]
    if not fatal:
        rep.findings.append(Finding(
            "clean", "info",
            "未发现阻断级结构损坏",
            action="若程序仍加载失败，问题在依赖链或版本匹配，不在文件结构本身"))


# ----------------------------------------------------------------------------
# compare
# ----------------------------------------------------------------------------

def compare(broken: Report, good: Report) -> list[str]:
    """对比损坏件与正常件，列出结构性差异。"""
    lines = []

    lines.append(f"尺寸:      损坏 {broken.size:>12,}  正常 {good.size:>12,}  "
                 f"差 {broken.size - good.size:+,}")
    lines.append(f"SHA256:    {broken.sha256[:16]}…  vs  {good.sha256[:16]}…")
    lines.append(f"Machine:   {broken.machine} vs {good.machine}")
    lines.append(f"ImageBase: 0x{broken.image_base:X} vs 0x{good.image_base:X}")
    lines.append(f"EntryPoint:0x{broken.entry_point:X} vs 0x{good.entry_point:X}")
    lines.append(f"导出函数:  {len(broken.exports)} vs {len(good.exports)}")
    lines.append(f"导入 DLL:  {len(broken.imports)} vs {len(good.imports)}")

    bs = {s.name: s for s in broken.sections}
    gs = {s.name: s for s in good.sections}
    lines.append("")
    lines.append("节区对比:")
    lines.append(f"  {'名称':<10} {'损坏 rsize':>12} {'正常 rsize':>12} "
                 f"{'损坏熵':>8} {'正常熵':>8} {'损坏反汇编':>10} {'正常反汇编':>10}  结论")
    for name in sorted(set(bs) | set(gs)):
        b, g = bs.get(name), gs.get(name)
        if b and g:
            de = b.entropy - g.entropy
            # 反汇编覆盖率差异比熵可靠得多：XOR 不改熵，但会让指令全部非法
            dr_b = f"{b.disasm_ratio*100:.1f}%" if b.disasm_ratio is not None else "—"
            dr_g = f"{g.disasm_ratio*100:.1f}%" if g.disasm_ratio is not None else "—"

            if (b.disasm_ratio is not None and g.disasm_ratio is not None
                    and g.disasm_ratio - b.disasm_ratio > 0.3):
                verdict = "反汇编覆盖率骤降 → 内容被加密/混淆"
            elif b.looks_wiped and not g.looks_wiped:
                verdict = "节被清零"
            elif abs(de) < 0.3 and b.raw_size == g.raw_size:
                verdict = "相同"
            elif de > 1.0:
                verdict = "熵显著升高 → 疑似加密"
            elif de < -1.0:
                verdict = "熵显著降低 → 疑似压缩/清零"
            else:
                verdict = "尺寸或内容变化"

            lines.append(f"  {name:<10} {b.raw_size:>12,} {g.raw_size:>12,} "
                         f"{b.entropy:>8.2f} {g.entropy:>8.2f} "
                         f"{dr_b:>10} {dr_g:>10}  {verdict}")
        elif b:
            dr_b = f"{b.disasm_ratio*100:.1f}%" if b.disasm_ratio is not None else "—"
            lines.append(f"  {name:<10} {b.raw_size:>12,} {'—':>12} "
                         f"{b.entropy:>8.2f} {'—':>8} {dr_b:>10} {'—':>10}  仅损坏件有")
        else:
            dr_g = f"{g.disasm_ratio*100:.1f}%" if g.disasm_ratio is not None else "—"
            lines.append(f"  {name:<10} {'—':>12} {g.raw_size:>12,} "
                         f"{'—':>8} {g.entropy:>8.2f} {'—':>10} {dr_g:>10}  仅正常件有")

    # 导出差异
    bn = {e["name"] for e in broken.exports}
    gn = {e["name"] for e in good.exports}
    if gn - bn:
        lines.append("")
        lines.append(f"正常件有、损坏件缺失的导出 ({len(gn - bn)} 个):")
        for x in sorted(gn - bn)[:40]:
            lines.append(f"  - {x}")
    if bn - gn:
        lines.append("")
        lines.append(f"损坏件多出的导出 ({len(bn - gn)} 个):")
        for x in sorted(bn - gn)[:20]:
            lines.append(f"  + {x}")

    return lines


# ----------------------------------------------------------------------------
# CLI
# ----------------------------------------------------------------------------

def print_report(rep: Report) -> None:
    print("=" * 72)
    print(f"文件     {rep.path}")
    print(f"大小     {rep.size:,} 字节    SHA256 {rep.sha256[:32]}…")
    print(f"整体熵   {rep.overall_entropy}   (>7.2 提示加密/高压缩)")
    if rep.is_pe:
        print(f"格式     {rep.magic}  {rep.machine}  "
              f"{'DLL' if rep.is_dll else 'EXE'}  subsystem={rep.subsystem}")
        print(f"ImageBase 0x{rep.image_base:X}   EntryPoint 0x{rep.entry_point:X}")
        print(f"DllCharacteristics 0x{rep.dll_characteristics:04X}")
    print()

    if rep.sections:
        print(f"{'#':<3} {'节名':<10} {'VAddr':>10} {'VSize':>10} "
              f"{'RawPtr':>10} {'RawSize':>10} {'熵':>6}  权限")
        for s in rep.sections:
            print(f"{s.index:<3} {s.name:<10} 0x{s.virtual_address:>8X} "
                  f"0x{s.virtual_size:>8X} 0x{s.raw_pointer:>8X} "
                  f"0x{s.raw_size:>8X} {s.entropy:>6.2f}  {s.perms}")
        print()

    if rep.exports:
        print(f"导出 ({len(rep.exports)}):")
        for e in rep.exports[:25]:
            print(f"  [{e['ordinal']:>4}] {e['name']}")
        if len(rep.exports) > 25:
            print(f"  … 另有 {len(rep.exports)-25} 个")
        print()

    if rep.imports:
        print(f"导入 ({len(rep.imports)} 个 DLL):")
        for im in rep.imports[:12]:
            print(f"  {im['dll']:<32} {im['count']} 个函数")
        print()

    print("诊断:")
    order = {"fatal": 0, "warn": 1, "info": 2}
    for f in sorted(rep.findings, key=lambda x: order.get(x.severity, 3)):
        mark = {"fatal": "✗", "warn": "!", "info": "·"}[f.severity]
        print(f"  {mark} [{f.code}] {f.message}")
        if f.evidence:
            print(f"      证据: {f.evidence}")
        if f.action:
            print(f"      建议: {f.action}")
    print("=" * 72)


def main() -> int:
    ap = argparse.ArgumentParser(
        description="PE/DLL 加载失败诊断与恢复工具",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p1 = sub.add_parser("diagnose", help="诊断单个文件的加载失败原因")
    p1.add_argument("file")
    p1.add_argument("--json", action="store_true", help="输出 JSON")

    p2 = sub.add_parser("compare", help="对比损坏件与正常件")
    p2.add_argument("broken")
    p2.add_argument("good")

    args = ap.parse_args()

    if args.cmd == "diagnose":
        if not os.path.isfile(args.file):
            print(f"文件不存在: {args.file}", file=sys.stderr)
            return 2
        rep = parse_pe(args.file)
        if args.json:
            print(json.dumps(asdict(rep), ensure_ascii=False, indent=2, default=str))
        else:
            print_report(rep)
        return 0 if not any(f.severity == "fatal" for f in rep.findings) else 1

    if args.cmd == "compare":
        for p in (args.broken, args.good):
            if not os.path.isfile(p):
                print(f"文件不存在: {p}", file=sys.stderr)
                return 2
        b = parse_pe(args.broken)
        g = parse_pe(args.good)
        print("=" * 72)
        print("损坏件诊断摘要:")
        for f in b.findings:
            if f.severity in ("fatal", "warn"):
                print(f"  {'✗' if f.severity=='fatal' else '!'} [{f.code}] {f.message}")
        print()
        print("正常件诊断摘要:")
        for f in g.findings:
            if f.severity in ("fatal", "warn"):
                print(f"  {'✗' if f.severity=='fatal' else '!'} [{f.code}] {f.message}")
        print()
        for line in compare(b, g):
            print(line)
        print("=" * 72)
        return 0

    return 0


if __name__ == "__main__":
    sys.exit(main())
