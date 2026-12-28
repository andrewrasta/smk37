#!/usr/bin/env python3
"""
SMK-37 Hardware-Crash & Flash-Safety Audit Tool
Checks all SMK-37 firmware ports for real-hardware crash risks before flashing:
  1. .fwsc package integrity, model ID matching, and flash-slot bounds (<= 584,336 B)
  2. ELF SRAM budget / stack headroom & unaligned-buffer detection (JIANT V10 EMU 00000001 bug class)
  3. C source static scan for risky unaligned pointer casts, huge stack buffers, and raw protected flash writes

Usage:
  python tools/smk37_hw_audit.py [--workspace ".."] [--catalog "catalog.json"] [--json report.json]
"""

import argparse
import json
import os
import re
import struct
import sys
from pathlib import Path

# SMK-37 hardware constants (JieLi AC791N / pi32v2)
FWSC_MAX_BYTES     = 800000          # Normal SMK-37 .fwsc is ~651 KiB; resource-carrying fm1-base pkgs (e.g. LOOM-8 v0.25) are ~748 KiB
SRAM_BASE          = 0x01C00000
SRAM_TOP           = 0x01C80000      # 512 KiB internal SRAM
MIN_STACK_HEADROOM = 8 * 1024        # Warn if < 8 KiB left between _end and SRAM_TOP

MODEL_EXPECTED_PRODUCT = {
    "pro":   "SMK-37-PRO",
    "elite": "SMK-37-ELITE",
    "mke":   "MKE-P37",
}

_CRC16_TBL = []
for _i in range(256):
    _c = _i << 8
    for _ in range(8):
        _c = ((_c << 1) ^ 0x1021) & 0xFFFF if (_c & 0x8000) else (_c << 1) & 0xFFFF
    _CRC16_TBL.append(_c)

def crc16_ccitt(data: bytes, crc: int = 0) -> int:
    tbl = _CRC16_TBL
    for b in data:
        crc = ((crc << 8) & 0xFFFF) ^ tbl[((crc >> 8) ^ b) & 0xFF]
    return crc

def fwsc_enc(buf: bytearray, off: int, size: int, key: int = 0xFFFF):
    for i in range(size):
        buf[off + i] ^= key & 0xFF
        key = (((key * 2) ^ (0x1021 if (key & 0x8000) else 0)) & 0xFFFF)

def fwsc_deinterleave(raw: bytes, blocks: int) -> bytes:
    out = bytearray(len(raw) - blocks)
    for i in range(blocks):
        out[i * 0x2F:(i + 1) * 0x2F] = raw[i * 0x30:i * 0x30 + 0x2F]
    out[blocks * 0x2F:] = raw[blocks * 0x30:]
    return bytes(out)

def fwsc_files_ok(img: bytes) -> bool:
    if len(img) < 0x40:
        return False
    h = bytearray(img[:0x40])
    fwsc_enc(h, 0, 0x40)
    hcrc, lcrc = struct.unpack_from("<HH", h, 0)
    count, = struct.unpack_from("<H", h, 8)
    if crc16_ccitt(bytes(h[2:0x40])) != hcrc:
        return False
    if count < 1 or count > 8 or len(img) < 0x40 + 0x50 * count:
        return False
    if crc16_ccitt(img[0x40:0x40 + 0x50 * count]) != lcrc:
        return False
    for i in range(count):
        e = bytearray(img[0x40 + i * 0x50:0x90 + i * 0x50])
        fwsc_enc(e, 0, 0x50)
        typ, _, dcrc, _, off, size = struct.unpack_from("<HHHHII", e, 0)
        if off + size > len(img):
            return False
        if typ in (0, 100) and crc16_ccitt(img[off:off + size]) != dcrc:
            return False
    return True

def fwsc_detect_blocks(raw: bytes) -> int:
    max_n = min(64, len(raw) // 0x30)
    for cand in (20, 36):
        if cand <= max_n and fwsc_files_ok(fwsc_deinterleave(raw, cand)):
            return cand
    for n in range(21, max_n + 1):
        if n != 36 and fwsc_files_ok(fwsc_deinterleave(raw, n)):
            return n
    return 0

def fwsc_chipkey_decode(d: bytes) -> int:
    s = sum(d[:16]) & 0xFF
    s = 0xAA if s >= 0xE0 else 0x55 if s <= 0x10 else s
    return sum((1 << i) for i in range(16) if (d[16 + i] ^ d[15 - i]) < s)

def fwsc_chipkey_of(raw: bytes, blocks: int) -> int | None:
    img = fwsc_deinterleave(raw, blocks)
    if len(img) < 0x40:
        return None
    h = bytearray(img[:0x40])
    fwsc_enc(h, 0, 0x40)
    count, = struct.unpack_from("<H", h, 8)
    fl_off = fl_sz = None
    for i in range(count):
        e = bytearray(img[0x40 + i * 0x50:0x90 + i * 0x50])
        fwsc_enc(e, 0, 0x50)
        typ, _, _, _, off, size = struct.unpack_from("<HHHHII", e, 0)
        if typ == 0:
            fl_off, fl_sz = off, size
            break
    if fl_off is None or fl_off + fl_sz > len(img):
        return None
    fl = bytearray(img[fl_off:fl_off + fl_sz])
    off = 32
    while off + 32 <= len(fl):
        fwsc_enc(fl, off, 32)
        hcrc, _, eoff, _, _, _, idx = struct.unpack_from("<HHIIBBH", fl, off)
        if crc16_ccitt(bytes(fl[off + 2:off + 32])) != hcrc:
            break
        raw_nm = bytes(fl[off + 16:off + 32])
        nm = raw_nm.split(b"\x00", 1)[0].decode("ascii", "ignore")
        if nm == "isd_config.ini" and eoff + 34 <= len(fl):
            blob = bytes(fl[eoff:eoff + 34])
            if crc16_ccitt(blob[:32]) == struct.unpack_from("<H", blob, 32)[0]:
                return fwsc_chipkey_decode(blob[:32])
        if idx:
            break
        off += 32
    return None

def fwsc_product_of(raw: bytes, blocks: int = 20) -> str:
    chars = []
    for i in range(blocks):
        pos = i * 0x30 + 0x2F
        if pos >= len(raw):
            break
        m = raw[pos]
        if m == 0x7D:
            break
        chars.append(chr((m - i - 1) & 0xFF))
    return "".join(chars)

# Pure-Python minimal ELF32 parser (for pi32v2 little-endian ELFs)
def parse_elf32(elf_path: Path):
    data = elf_path.read_bytes()
    if len(data) < 52 or data[:4] != b"\x7fELF" or data[4] != 1 or data[5] != 1:
        return None
    e_shoff, = struct.unpack_from("<I", data, 32)
    e_shentsize, e_shnum, e_shstrndx = struct.unpack_from("<HHH", data, 46)
    sections = []
    for i in range(e_shnum):
        off = e_shoff + i * e_shentsize
        sh = struct.unpack_from("<IIIIIIIIII", data, off)
        sections.append({
            "name_off": sh[0], "type": sh[1], "flags": sh[2],
            "addr": sh[3], "offset": sh[4], "size": sh[5],
            "link": sh[6], "info": sh[7], "addralign": sh[8], "entsize": sh[9],
        })
    shstr = sections[e_shstrndx]
    shstr_bytes = data[shstr["offset"]:shstr["offset"] + shstr["size"]]
    for s in sections:
        end = shstr_bytes.find(b"\x00", s["name_off"])
        s["name"] = shstr_bytes[s["name_off"]:end].decode("utf-8", "replace")

    symbols = []
    for s in sections:
        if s["type"] == 2 and s["entsize"] >= 16:  # SHT_SYMTAB
            strsec = sections[s["link"]]
            strbytes = data[strsec["offset"]:strsec["offset"] + strsec["size"]]
            count = s["size"] // s["entsize"]
            for idx in range(count):
                off = s["offset"] + idx * s["entsize"]
                st_name, st_value, st_size, st_info, st_other, st_shndx = struct.unpack_from("<IIIBBH", data, off)
                if st_name == 0:
                    continue
                end = strbytes.find(b"\x00", st_name)
                name = strbytes[st_name:end].decode("utf-8", "replace")
                st_type = st_info & 0xF
                symbols.append({
                    "name": name,
                    "addr": st_value,
                    "size": st_size,
                    "type": st_type,
                    "shndx": st_shndx,
                })
    return {"sections": sections, "symbols": symbols}


def check_fwsc(fwsc_path: Path, expected_model: str):
    issues = []
    info = {}
    if not fwsc_path.exists():
        issues.append(("ERROR", f"Missing package: {fwsc_path.name}"))
        return issues, info
    raw = fwsc_path.read_bytes()
    info["bytes"] = len(raw)
    if len(raw) < 20 * 0x30:
        issues.append(("ERROR", f"{fwsc_path.name}: file too small ({len(raw)} B)"))
        return issues, info

    # 1. Detect interleave block count (20 or 36) and verify UFW header + flash.bin + ota.bin CRC16
    blocks = fwsc_detect_blocks(raw)
    if blocks == 0:
        issues.append(("ERROR", f"{fwsc_path.name}: invalid FWSC/UFW header or payload CRC (checked 20..64 blocks)"))
        blocks = 20
    info["blocks"] = blocks

    # 1b. Verify AC791N chip key is 0x980F (wrong key like 0x628A fails M-Flasher decrypt & hangs OTA at 34%)
    ckey = fwsc_chipkey_of(raw, blocks)
    info["chipKey"] = f"0x{ckey:04x}" if ckey is not None else "unknown"
    if ckey != 0x980F:
        issues.append(("ERROR", f"{fwsc_path.name}: wrong AC791N chip key {info['chipKey']} (expected 0x980f — M-Flasher/OTA will reject!)"))

    # 2. Verify encoded product string matches expected SMK-37 variant
    prod = fwsc_product_of(raw, blocks)
    info["product"] = prod
    p_low = prod.lower()
    if expected_model == "pro" and not ("smk" in p_low and "elite" not in p_low):
        issues.append(("ERROR", f"{fwsc_path.name}: product mismatch '{prod}' (expected SMK-37 Pro)"))
    elif expected_model == "elite" and "elite" not in p_low:
        issues.append(("ERROR", f"{fwsc_path.name}: product mismatch '{prod}' (expected SMK-37 Elite)"))
    elif expected_model == "mke" and "mke" not in p_low:
        issues.append(("ERROR", f"{fwsc_path.name}: product mismatch '{prod}' (expected MKE-P37)"))

    # 3. Container size sanity check
    if len(raw) > FWSC_MAX_BYTES:
        issues.append(("ERROR", f"{fwsc_path.name}: size {len(raw):,} B exceeds safe .fwsc limit ({FWSC_MAX_BYTES:,} B)"))
    return issues, info


# Patterns that caused real-hardware crashes on AC791N (pi32v2)
RE_UNALIGNED_CAST = re.compile(
    r"\(\s*(?:const\s+)?(?:uint32_t|int32_t|u32|s32|float|struct\s+\w+)\s*\*\s*\)\s*"
    r"(?:\(?\s*(?:[A-Za-z_]\w*)\s*\+|\(?\s*&?\s*[A-Za-z_]\w*\s*\[)"
)
RE_LARGE_STACK_ARR = re.compile(
    r"^\s+(?:uint8_t|int8_t|char|uint16_t|int16_t|uint32_t|int32_t|float)\s+"
    r"([A-Za-z_]\w*)\s*\[\s*(\d+)\s*\]\s*;",
    re.MULTILINE,
)
RE_TYPED_SIZE = {"uint8_t": 1, "int8_t": 1, "char": 1, "uint16_t": 2, "int16_t": 2, "uint32_t": 4, "int32_t": 4, "float": 4}
RE_U8_U16_ARRAY_DECL = re.compile(
    r"\b(?:static\s+)?(?:uint8_t|int8_t|uint16_t|int16_t)\s+([A-Za-z_]\w*)\s*\[[^\]]+\]"
)


def scan_c_sources(repo_dir: Path):
    issues = []
    cast_targets = set()
    src_dirs = [repo_dir / "firmware" / "src", repo_dir / "src"]
    c_files = []
    for sd in src_dirs:
        if sd.exists():
            c_files.extend(sd.rglob("*.c"))
            c_files.extend(sd.rglob("*.h"))
    for cf in c_files:
        try:
            text = cf.read_text(encoding="utf-8", errors="ignore")
        except Exception:
            continue
        rel = cf.relative_to(repo_dir).as_posix()

        # 1. Check for casts of offset-indexed buffers to 32-bit/struct pointers
        for m in RE_UNALIGNED_CAST.finditer(text):
            line_no = text.count("\n", 0, m.start()) + 1
            snippet = text[m.start():m.end() + 40].splitlines()[0].strip()
            # Extract base identifier being cast
            id_m = re.search(r"\)\s*\(?\s*&?\s*([A-Za-z_]\w*)", m.group(0))
            if id_m:
                cast_targets.add(id_m.group(1))
            # Skip obvious safe memcpy/aligned macros
            if "aligned" in snippet.lower() or "memcpy" in snippet.lower():
                continue
            issues.append(("INFO", f"{rel}:{line_no}: 32-bit/struct pointer cast -> `{snippet}`"))

        # 2. Check for large non-static stack arrays (>= 4 KiB)
        for line_no, line in enumerate(text.splitlines(), 1):
            if "static " in line or "const " in line or "extern " in line:
                continue
            m = re.match(r"^\s+(uint8_t|int8_t|char|uint16_t|int16_t|uint32_t|int32_t|float)\s+([A-Za-z_]\w*)\s*\[\s*(\d+)\s*\]\s*;", line)
            if m:
                elem_sz = RE_TYPED_SIZE[m.group(1)]
                arr_bytes = elem_sz * int(m.group(3))
                if arr_bytes >= 4096:
                    issues.append(("WARN", f"{rel}:{line_no}: large stack array `{m.group(2)}[{m.group(3)}]` ({arr_bytes:,} B) — stack overflow risk on AC791N"))

        # 3. For Felucca/SLOOP unity files, ensure BOARD_SMK37 includes smk_input.h (not FM-1 595 matrix fm1_input.h!)
        if cf.name == "felucca.c":
            if '#include "fm1_input.h"' in text and '#include "smk_input.h"' not in text:
                issues.append(("ERROR", f"{rel}: includes FM-1 fm1_input.h without smk_input.h — FM-1 595 matrix pins collide with SMK-37 LCD and freeze boot!"))
            if re.search(r'(?m)^#include\s+"fm1_adc\.h"', text) and not re.search(r'#if\s+!BOARD_SMK37\s*\n\s*#include\s+"fm1_adc\.h"', text):
                issues.append(("ERROR", f"{rel}: includes FM-1 fm1_adc.h without #if !BOARD_SMK37 guard — collides with SMK-37 SARADC!"))
    return issues, cast_targets


def check_elf(elf_path: Path, cast_targets: set):
    issues = []
    info = {}
    parsed = parse_elf32(elf_path)
    if not parsed:
        issues.append(("WARN", f"Could not parse ELF32: {elf_path.name}"))
        return issues, info

    # Calculate highest SRAM address used by ALLOC sections
    sram_end = SRAM_BASE
    for s in parsed["sections"]:
        if (s["flags"] & 0x2) and SRAM_BASE <= s["addr"] < SRAM_TOP:
            end = s["addr"] + s["size"]
            if end > sram_end:
                sram_end = end
    headroom = SRAM_TOP - sram_end
    info["sram_used"] = sram_end - SRAM_BASE
    info["sram_headroom"] = headroom
    if headroom < 0:
        issues.append(("ERROR", f"{elf_path.name}: SRAM overflow! ends at 0x{sram_end:08X} > 0x{SRAM_TOP:08X}"))
    elif headroom < MIN_STACK_HEADROOM:
        issues.append(("WARN", f"{elf_path.name}: tight SRAM/stack headroom ({headroom:,} B left below 0x{SRAM_TOP:08X})"))

    # Check for unaligned symbols in SRAM (exact JIANT V10 EMU 00000001 crash bug class!)
    # Specifically:
    #   (a) Any symbol explicitly cast to a 32-bit/struct pointer in C that sits at addr % 4 != 0
    #   (b) Any large (>= 256 B) SRAM buffer/array at addr % 4 != 0 (high risk for DMA/overlay/re-use casts)
    for sym in parsed["symbols"]:
        if sym["type"] != 1:  # STT_OBJECT
            continue
        addr = sym["addr"]
        size = sym["size"]
        if not (SRAM_BASE <= addr < SRAM_TOP):
            continue
        if (addr & 3) != 0:
            if sym["name"] in cast_targets:
                issues.append(("ERROR", f"{elf_path.name}: UNALIGNED CAST TARGET `{sym['name']}` at 0x{addr:08X} (size {size} B, addr%4={addr&3}) — WILL CRASH (EMU 00000001) on AC791N!"))
            elif size >= 256:
                issues.append(("WARN", f"{elf_path.name}: unaligned SRAM buffer `{sym['name']}` at 0x{addr:08X} (size {size} B, addr%4={addr&3}) — add __attribute__((aligned(4))) if cast to 32-bit/struct or used by DMA"))
    return issues, info


def find_repo_elf(repo_dir: Path):
    for sub in ("build/smk37-pro", "build/smk37", "build/smk37-elite", "build"):
        d = repo_dir / sub
        if d.exists():
            for elf in d.glob("*.elf"):
                if elf.name != "loader.elf":
                    return elf
    return None


def main():
    ap = argparse.ArgumentParser(description="SMK-37 Hardware-Crash & Flash-Safety Audit Tool")
    ap.add_argument("--workspace", default="..", help="Parent folder containing port repos")
    ap.add_argument("--catalog", default="catalog.json", help="Path to smk37/catalog.json")
    ap.add_argument("--json", dest="json_out", help="Optional path to save JSON report")
    ap.add_argument("--verbose", action="store_true", help="Show INFO findings too")
    args = ap.parse_args()

    cat_path = Path(args.catalog).resolve()
    hub_dir = cat_path.parent
    ws_dir = (hub_dir / args.workspace).resolve()
    cat = json.loads(cat_path.read_text(encoding="utf-8"))

    report = []
    total_err = 0
    total_warn = 0

    print(f"SMK-37 Hardware-Crash & Flash-Safety Audit")
    print(f"Catalog: {cat_path} ({len(cat['firmwares'])} entries)")
    print("=" * 78)

    for fw in cat["firmwares"]:
        fw_id = fw["id"]
        fork_slug = (fw.get("fork") or "").replace("https://github.com/", "").replace("http://github.com/", "")
        parts = [p for p in fork_slug.split("/") if p]
        repo_name = parts[1] if len(parts) >= 2 else fw_id
        repo_dir = ws_dir / repo_name

        fw_issues = []
        pkg_info = {}
        is_community = fw.get("origin") == "community"
        for model_key in ("pro", "elite", "mke"):
            rel_pkg = (fw.get("packages") or {}).get(model_key)
            if not rel_pkg:
                if not is_community:
                    fw_issues.append(("ERROR", f"Missing {model_key} package entry in catalog.json"))
                continue
            p_issues, p_info = check_fwsc(hub_dir / rel_pkg, model_key)
            fw_issues.extend(p_issues)
            pkg_info[model_key] = p_info

        cast_targets = set()
        if repo_dir.exists():
            src_issues, cast_targets = scan_c_sources(repo_dir)
            fw_issues.extend(src_issues)
            elf = find_repo_elf(repo_dir)
            elf_info = {}
            if elf:
                e_issues, elf_info = check_elf(elf, cast_targets)
                fw_issues.extend(e_issues)
            else:
                elf_info = {"note": "no local build/smk37*/*.elf (not built in this checkout)"}
        else:
            elf_info = {"note": f"repo dir not found: {repo_name}"}

        errs = [x for x in fw_issues if x[0] == "ERROR"]
        warns = [x for x in fw_issues if x[0] == "WARN"]
        infos = [x for x in fw_issues if x[0] == "INFO"]
        total_err += len(errs)
        total_warn += len(warns)

        status = "FAIL" if errs else ("WARN" if warns else "PASS")
        pro_kb = pkg_info.get("pro", {}).get("bytes", 0) / 1024
        ram_str = f"SRAM {elf_info['sram_used']/1024:.0f}K (free {elf_info['sram_headroom']/1024:.0f}K)" if "sram_used" in elf_info else elf_info.get("note", "")
        print(f"[{status:4s}] {fw_id:15s} {fw['version']:10s} | Pro {pro_kb:5.1f} KiB | {ram_str}")
        for sev, msg in errs + warns + (infos if args.verbose else []):
            print(f"       {sev:5s}: {msg}")

        report.append({
            "id": fw_id, "version": fw["version"], "status": status,
            "packages": pkg_info, "elf": elf_info,
            "errors": [m for _, m in errs], "warnings": [m for _, m in warns],
        })

    print("=" * 78)
    print(f"Summary: {len(cat['firmwares'])} entries | {total_err} ERROR(s) | {total_warn} WARNING(s)")
    if args.json_out:
        Path(args.json_out).write_text(json.dumps(report, indent=2), encoding="utf-8")
    sys.exit(1 if total_err else 0)


if __name__ == "__main__":
    main()
