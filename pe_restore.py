#!/usr/bin/env python3
"""
pe_restore.py — 从"诊断"到"真的修好"

pe_doctor 回答"哪里坏了"；这个工具负责"怎么修回来"。

三条恢复路径，按代价从低到高：

  R1  XOR 单字节爆破 + 从正常件移植
      有原始文件时最省事：直接拿正常件的对应节覆盖回去。
      没有原始件但有加密节时：爆破单字节 XOR 密钥，用反汇编覆盖率打分。

  R2  从正常件移植节区
      逐节比对，只把"坏掉"的节从正常件搬过来，其余保持不动。
      好处：能保住损坏件里可能存在的合法修改。

  R3  重建导出表
      导出目录被清零但代码还在时，用正常件的导出表结构重建。

每个动作都：
  - 先 dry-run 打印将要改什么
  - 输出新文件，绝不覆盖输入
  - 记下每处改动的文件偏移，可复核
"""
from __future__ import annotations

import argparse
import hashlib
import os
import struct
import sys

if sys.platform == "win32":
    for _n in ("stdout", "stderr"):
        _s = getattr(sys, _n, None)
        if _s is not None and hasattr(_s, "reconfigure"):
            try:
                _s.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from pe_doctor import parse_pe, Report, Section  # noqa: E402


# ----------------------------------------------------------------------------
# 工具函数
# ----------------------------------------------------------------------------

def disasm_ratio(body: bytes, bits: int) -> float:
    """capstone 反汇编合法指令覆盖率。用于给 XOR 候选密钥打分。"""
    try:
        import capstone
    except Exception:
        return 0.0
    try:
        mode = capstone.CS_MODE_64 if bits == 64 else capstone.CS_MODE_32
        md = capstone.Cs(capstone.CS_ARCH_X86, mode)
        sample = body[:8192]
        if len(sample) < 64:
            return 0.0
        decoded = 0
        for insn in md.disasm(sample, 0x1000):
            if insn.size <= 0:
                break
            decoded += insn.size
            if decoded >= len(sample):
                break
        return decoded / len(sample)
    except Exception:
        return 0.0


def printability_ratio(body: bytes) -> float:
    """
    ASCII 可打印字符占比。用作 XOR 密钥的次要打分信号：
    文本/字符串密集的数据区在解对密钥后会明显提高可打印率。
    """
    if not body:
        return 0.0
    sample = body[:8192]
    printable = sum(1 for b in sample if 0x20 <= b <= 0x7E or b in (0x09, 0x0A, 0x0D))
    return printable / len(sample)


def section_bytes(data: bytes, sec: Section) -> bytes:
    end = min(sec.raw_pointer + sec.raw_size, len(data))
    if sec.raw_pointer >= len(data):
        return b""
    return data[sec.raw_pointer:end]


# ----------------------------------------------------------------------------
# R1a: 单字节 XOR 爆破
# ----------------------------------------------------------------------------

def brute_xor_single(data: bytes, sec: Section, bits: int, top: int = 5):
    """
    假设整节用同一个单字节密钥 XOR。

    评分策略按节类型分开：
      - code 节：用反汇编覆盖率，解对的密钥会让覆盖率跳到 0.9 以上
      - data 节：用可打印率 + 零字节占比，明文数据通常有大量 0x00 与 ASCII

    返回 [(key, score, detail), ...] 按分数降序。
    """
    body = section_bytes(data, sec)
    if len(body) < 256:
        return []

    is_code = bool(sec.characteristics & 0x20)
    results = []

    for k in range(1, 256):  # 0 表示未加密，跳过
        probe = bytes(b ^ k for b in body[:8192])
        if is_code:
            score = disasm_ratio(probe, bits)
            detail = f"disasm={score:.3f}"
        else:
            pr = printability_ratio(probe)
            zr = probe.count(0) / len(probe)
            # 明文数据：可打印率高 或 零字节多，两者取其强
            score = max(pr, zr * 2.0)
            detail = f"printable={pr:.3f} zero={zr:.3f}"
        results.append((k, score, detail))

    results.sort(key=lambda x: -x[1])
    return results[:top]


def apply_xor(data: bytearray, sec: Section, key: int) -> int:
    """就地 XOR 整节，返回改动字节数。"""
    end = min(sec.raw_pointer + sec.raw_size, len(data))
    n = 0
    for i in range(sec.raw_pointer, end):
        data[i] ^= key
        n += 1
    return n


# ----------------------------------------------------------------------------
# R2: 从正常件移植节区
# ----------------------------------------------------------------------------

def transplant_section(broken: bytearray, broken_rep: Report,
                       good_data: bytes, good_rep: Report,
                       sec_name: str) -> dict:
    """
    把正常件的某一节按原偏移写入损坏件。

    只在两边 raw_size 相同、且偏移可容纳时才做 —— 尺寸不同需要重建节表，
    那是另一个量级的改动，不在这里偷偷做。
    """
    bs = next((s for s in broken_rep.sections if s.name == sec_name), None)
    gs = next((s for s in good_rep.sections if s.name == sec_name), None)

    if not bs or not gs:
        return {"ok": False, "reason": f"节 {sec_name} 在某一侧不存在"}
    if bs.raw_size != gs.raw_size:
        return {"ok": False,
                "reason": f"raw_size 不同 ({bs.raw_size} vs {gs.raw_size})，"
                          f"需要重建节表，不在本工具范围内"}
    if bs.raw_pointer + bs.raw_size > len(broken):
        return {"ok": False, "reason": "损坏件里该节超出文件末尾，无法就地写入"}

    src = section_bytes(good_data, gs)
    if len(src) != bs.raw_size:
        return {"ok": False, "reason": f"正常件该节读取长度不符 ({len(src)})"}

    dst_off = bs.raw_pointer
    broken[dst_off:dst_off + bs.raw_size] = src
    return {"ok": True, "offset": dst_off, "size": bs.raw_size,
            "sha256": hashlib.sha256(src).hexdigest()[:16]}


# ----------------------------------------------------------------------------
# R3: 重建导出表
# ----------------------------------------------------------------------------

def find_export_table_in_good(good_data: bytes, good_rep: Report):
    """在正常件里定位导出目录的真实位置与大小。"""
    exp = good_rep.directories.get("Export")
    if not exp:
        return None
    # RVA -> file offset
    for s in good_rep.sections:
        size = max(s.virtual_size, s.raw_size)
        if s.virtual_address <= exp["rva"] < s.virtual_address + size:
            delta = exp["rva"] - s.virtual_address
            if delta >= s.raw_size:
                return None
            return {"offset": s.raw_pointer + delta,
                    "size": exp["size"],
                    "section": s.name,
                    "rva": exp["rva"]}
    return None


def rebuild_export_directory(broken: bytearray, broken_rep: Report,
                             good_data: bytes, good_rep: Report,
                             dry_run: bool) -> dict:
    """
    导出目录被清零时，从正常件把整个导出目录条目 + 导出表数据搬回来。

    前提：两边的节布局一致（同一版本）。版本不同就需要重定位导出表，
    这里会明确拒绝而不是硬塞。
    """
    b_dir = broken_rep.directories.get("Export")
    g_dir = good_rep.directories.get("Export")
    if b_dir:
        return {"ok": False, "reason": "损坏件已有导出目录，本步骤不适用"}
    if not g_dir:
        return {"ok": False, "reason": "正常件也没有导出目录"}

    # 找 DataDirectory[0] 的文件偏移
    e_lfanew = struct.unpack_from("<I", bytes(broken), 0x3C)[0]
    coff = e_lfanew + 4
    opt = coff + 20
    magic = struct.unpack_from("<H", bytes(broken), opt)[0]
    dd_off = opt + (112 if magic == 0x20B else 96)

    # 两边节布局是否一致
    bmap = {s.name: (s.virtual_address, s.raw_pointer, s.raw_size)
            for s in broken_rep.sections}
    gmap = {s.name: (s.virtual_address, s.raw_pointer, s.raw_size)
            for s in good_rep.sections}
    if bmap != gmap:
        diff = [n for n in set(bmap) | set(gmap) if bmap.get(n) != gmap.get(n)]
        return {"ok": False,
                "reason": f"节布局不一致 ({', '.join(sorted(diff)[:5])})，"
                          f"不能直接搬运导出表"}

    # 导出表数据本体
    tbl = find_export_table_in_good(good_data, good_rep)
    if not tbl:
        return {"ok": False, "reason": "无法在正常件中定位导出表数据"}

    actions = [
        {"what": "DataDirectory[0] 条目",
         "offset": dd_off, "size": 8,
         "value": f"rva=0x{g_dir['rva']:X} size=0x{g_dir['size']:X}"},
        {"what": "导出表本体",
         "offset": tbl["offset"], "size": tbl["size"],
         "value": f"节 {tbl['section']}"},
    ]

    if not dry_run:
        struct.pack_into("<II", broken, dd_off, g_dir["rva"], g_dir["size"])
        src_end = tbl["offset"] + tbl["size"]
        broken[tbl["offset"]:src_end] = good_data[tbl["offset"]:src_end]

    return {"ok": True, "dry_run": dry_run, "actions": actions}


# ----------------------------------------------------------------------------
# 自动恢复
# ----------------------------------------------------------------------------

def auto_restore(broken_path: str, good_path: str, out_path: str,
                 dry_run: bool) -> int:
    broken_data = open(broken_path, "rb").read()
    good_data = open(good_path, "rb").read()

    br = parse_pe(broken_path)
    gr = parse_pe(good_path)

    print("=" * 72)
    print(f"损坏件  {broken_path}")
    print(f"        {br.size:,} 字节  {br.magic} {br.machine}  "
          f"导出 {len(br.exports)}")
    print(f"正常件  {good_path}")
    print(f"        {gr.size:,} 字节  {gr.magic} {gr.machine}  "
          f"导出 {len(gr.exports)}")
    print()

    if br.magic != gr.magic or br.machine != gr.machine:
        print("✗ 两边架构不同，不做自动恢复")
        return 2

    bad_fatal = [f for f in br.findings if f.severity == "fatal"]
    if not bad_fatal:
        print("损坏件未发现阻断级问题，无需恢复")
        return 0

    print(f"损坏件有 {len(bad_fatal)} 个阻断级问题：")
    for f in bad_fatal:
        print(f"  - {f.code}: {f.message[:90]}")
    print()

    work = bytearray(broken_data)
    plan = []

    # 逐节判断是否需要移植
    for bs in br.sections:
        gs = next((s for s in gr.sections if s.name == bs.name), None)
        if not gs:
            continue

        need = False
        why = ""

        if bs.entropy < 0 or bs.raw_pointer + bs.raw_size > len(broken_data):
            need, why = True, "raw 范围越界"
        elif bs.disasm_ratio is not None and gs.disasm_ratio is not None:
            if gs.disasm_ratio - bs.disasm_ratio > 0.3:
                need = True
                why = (f"反汇编覆盖率 {bs.disasm_ratio*100:.1f}% → "
                       f"应为 {gs.disasm_ratio*100:.1f}%")
        elif bs.looks_wiped and not gs.looks_wiped:
            need, why = True, "节被清零"
        elif gs.entropy - bs.entropy > 2.0 and gs.entropy < 7.0:
            need, why = True, f"熵 {bs.entropy} → 应为 {gs.entropy}"

        if need:
            plan.append((bs.name, why))

    print("恢复计划：")
    if not plan:
        print("  无需移植任何节")
    for name, why in plan:
        print(f"  移植节 {name}: {why}")
    print()

    if dry_run:
        print("[dry-run] 不写文件")
        print("=" * 72)
        return 0

    # 执行
    done = []
    for name, why in plan:
        r = transplant_section(work, br, good_data, gr, name)
        if r["ok"]:
            done.append((name, r))
            print(f"  ✓ {name}  偏移 0x{r['offset']:X}  "
                  f"{r['size']:,} 字节  {r['sha256']}")
        else:
            print(f"  ✗ {name}  {r['reason']}")

    # 导出目录
    if not br.directories.get("Export") and gr.directories.get("Export"):
        r = rebuild_export_directory(work, br, good_data, gr, False)
        if r["ok"]:
            print(f"  ✓ 重建导出目录")
            for a in r["actions"]:
                print(f"      {a['what']} @ 0x{a['offset']:X}  {a['value']}")
        else:
            print(f"  ✗ 重建导出目录失败: {r['reason']}")

    with open(out_path, "wb") as f:
        f.write(bytes(work))

    print()
    print(f"已写出: {out_path}  ({len(work):,} 字节)")
    print(f"SHA256: {hashlib.sha256(bytes(work)).hexdigest()[:32]}…")

    # 复检
    print()
    print("复检恢复后的文件：")
    after = parse_pe(out_path)
    after_fatal = [f for f in after.findings if f.severity == "fatal"]
    if after_fatal:
        print(f"  仍有 {len(after_fatal)} 个阻断问题：")
        for f in after_fatal:
            print(f"    - {f.code}: {f.message[:80]}")
    else:
        print("  ✓ 无阻断级问题")
    print(f"  导出函数: {len(br.exports)} → {len(after.exports)}")
    print("=" * 72)
    return 0 if not after_fatal else 1


# ----------------------------------------------------------------------------
# CLI
# ----------------------------------------------------------------------------

def cmd_brutexor(args) -> int:
    data = open(args.file, "rb").read()
    rep = parse_pe(args.file)
    bits = 64 if rep.magic == "PE32+" else 32

    targets = [s for s in rep.sections if s.name == args.section] \
        if args.section else \
        [s for s in rep.sections if s.looks_not_code or s.looks_wiped or s.looks_packed]

    if not targets:
        print("没有需要爆破的节。用 --section 指定节名，或该文件本身正常。")
        return 0

    for sec in targets:
        print(f"\n=== 节 {sec.name}  (raw_size={sec.raw_size:,}, "
              f"熵={sec.entropy}, 反汇编={sec.disasm_ratio}) ===")
        cands = brute_xor_single(data, sec, bits, top=args.top)
        if not cands:
            print("  样本太小或无候选")
            continue
        print(f"  {'密钥':>6}  {'分数':>8}  明细")
        for k, sc, det in cands:
            flag = "  ←" if sc >= (0.7 if sec.characteristics & 0x20 else 0.5) else ""
            print(f"  0x{k:02X}  {sc:>8.3f}  {det}{flag}")

        best_k, best_sc, _ = cands[0]
        print(f"\n  最佳猜测: 0x{best_k:02X} (分数 {best_sc:.3f})")
        if args.apply and best_sc > 0.5:
            work = bytearray(data)
            n = apply_xor(work, sec, best_k)
            out = args.output or (args.file + ".xorfix")
            open(out, "wb").write(bytes(work))
            print(f"  已应用 0x{best_k:02X} 到 {n:,} 字节 → {out}")
            after = parse_pe(out)
            af = [f for f in after.findings if f.severity == "fatal"]
            sd = next((s for s in after.sections if s.name == sec.name), None)
            print(f"  复检: 反汇编={sd.disasm_ratio if sd else '?'}  "
                  f"阻断问题 {len(af)} 个")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(
        description="DLL/PE 恢复工具：从诊断到真的修好",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("auto", help="自动恢复：有正常件时逐节比对并移植")
    p.add_argument("broken")
    p.add_argument("good")
    p.add_argument("-o", "--output", required=False,
                   help="输出路径，默认 <broken>.restored")
    p.add_argument("--dry-run", action="store_true", help="只打印计划，不写文件")

    p2 = sub.add_parser("brutexor", help="单字节 XOR 密钥爆破")
    p2.add_argument("file")
    p2.add_argument("--section", help="指定节名，默认自动挑可疑节")
    p2.add_argument("--top", type=int, default=5)
    p2.add_argument("--apply", action="store_true", help="把最佳密钥应用到输出文件")
    p2.add_argument("-o", "--output")

    args = ap.parse_args()

    if args.cmd == "auto":
        for f in (args.broken, args.good):
            if not os.path.isfile(f):
                print(f"文件不存在: {f}", file=sys.stderr)
                return 2
        out = args.output or (args.broken + ".restored")
        return auto_restore(args.broken, args.good, out, args.dry_run)

    if args.cmd == "brutexor":
        if not os.path.isfile(args.file):
            print(f"文件不存在: {args.file}", file=sys.stderr)
            return 2
        return cmd_brutexor(args)

    return 0


if __name__ == "__main__":
    sys.exit(main())
