// SPDX-License-Identifier: GPL-3.0-only
// SMK-37 Browser Hardware-Crash & Flash-Safety Checker by Andrew Rasta (andrewrasta)
// Runs 100% locally in the browser:
//   1. .fwsc CRC-16, product ID, SMK-37 vs FM-1 model check, size bounds & SHA-256
//   2. Live WASM pi32v2 CPU boot test (using /fm1-emu/smk37/fm1_web.wasm) + 240x240 LCD preview
//   3. Optional ELF32 SRAM headroom & unaligned-buffer check (JIANT V10 EMU 00000001 bug class)

import { Package, productOf } from "./fm1pkg.js";

const FWSC_MAX_BYTES = 800000;
const SRAM_BASE = 0x01C00000;
const SRAM_TOP = 0x01C80000;
const EMU_BASE = "./sim/";

let cachedWasmBytes = null;
let cachedJitImports = null;

async function sha256Hex(u8) {
  if (!crypto || !crypto.subtle) return "(unavailable)";
  const digest = await crypto.subtle.digest("SHA-256", u8);
  return [...new Uint8Array(digest)].map((b) => b.toString(16).padStart(2, "0")).join("");
}

export async function auditFwscBytes(u8, fileName = "firmware.fwsc") {
  const checks = [];
  const meta = { fileName, bytes: u8.length, product: "unknown", boardGuess: "unknown", sha256: "" };
  meta.sha256 = await sha256Hex(u8);

  if (u8.length < 20 * 0x30) {
    checks.push({ sev: "err", title: "File size", detail: `Too small (${u8.length} B) to be a valid .fwsc package.` });
    return { status: "FAIL", meta, checks };
  }

  // 1. Parse UFW / JLFS via fm1pkg.js (verifies UFW header CRC, entry CRC, JLFS CRCs & AC791N chip key)
  let pkg = null;
  try {
    pkg = new Package(u8);
    const keyHex = "0x" + pkg.chipKey.toString(16).toUpperCase().padStart(4, "0");
    checks.push({ sev: "ok", title: "FWSC / UFW & JLFS CRCs", detail: `Valid container (${pkg.entries ? pkg.entries.length : "?"} UFW entries, flash image ${(pkg.flash ? pkg.flash.length / 1024 : 0).toFixed(1)} KiB).` });
    if (pkg.chipKey === 0x980F) {
      checks.push({ sev: "ok", title: "AC791N Chip Key", detail: `Chip key ${keyHex} matches real M-Vave SMK-37 hardware.` });
    } else {
      checks.push({ sev: "err", title: "WRONG Chip Key!", detail: `Package is encrypted with chip key ${keyHex} instead of 0x980F — M-Flasher and SMK-37 OTA will refuse to decrypt/flash this file!` });
    }
  } catch (e) {
    checks.push({ sev: "err", title: "FWSC / UFW CRC", detail: `Corrupt or unsupported .fwsc package: ${e.message}` });
  }

  // 2. Product ID & SMK-37 vs FM-1 safety check
  const prod = productOf(u8);
  meta.product = prod || "(empty)";
  const pLow = prod.toLowerCase();
  if (pLow.includes("smk-37") || pLow.includes("smk37") || pLow.includes("mke-p37") || pLow.includes("mke")) {
    meta.boardGuess = pLow.includes("elite") ? "SMK-37 Elite" : pLow.includes("mke") ? "MKE-P37" : "SMK-37 Pro";
    checks.push({ sev: "ok", title: "Target hardware identity", detail: `Identified as ${meta.boardGuess} (${prod}). Safe SMK-37 target.` });
  } else if (pLow.includes("fm-1") || pLow.includes("fm1")) {
    meta.boardGuess = "M-VAVE FM-1 (NOT SMK-37!)";
    checks.push({ sev: "err", title: "DANGER: FM-1 package detected!", detail: `Identity is "${prod}". Flashing an FM-1 image onto an SMK-37 will overwrite BTIF / trimdat keybed calibration (0xC0000–0xC1FFF)! Do NOT flash this on an SMK-37.` });
  } else {
    checks.push({ sev: "warn", title: "Unknown product identity", detail: `Encoded product string is "${prod || "(none)"}". Verify this package was built for your exact SMK-37 model.` });
  }

  // 3. Container size sanity check
  if (u8.length > FWSC_MAX_BYTES) {
    checks.push({ sev: "err", title: "Package size", detail: `${u8.length.toLocaleString()} B exceeds safe 1 MiB .fwsc bound (${FWSC_MAX_BYTES.toLocaleString()} B).` });
  } else {
    checks.push({ sev: "ok", title: "Package size", detail: `${(u8.length / 1024).toFixed(1)} KiB (${u8.length.toLocaleString()} B) — within safe SMK-37 bounds.` });
  }

  const hasErr = checks.some((c) => c.sev === "err");
  const hasWarn = checks.some((c) => c.sev === "warn");
  return { status: hasErr ? "FAIL" : hasWarn ? "WARN" : "PASS", meta, checks };
}

function isRedCrashScreen(lcd) {
  let redish = 0;
  for (let i = 0; i < lcd.length; i++) {
    const px = lcd[i];
    const r = (px >> 11) & 0x1F;
    const g = (px >> 5) & 0x3F;
    const b = px & 0x1F;
    if (r >= 24 && g <= 16 && b <= 6) redish++;
  }
  return redish > lcd.length * 0.65;
}

export async function runLiveEmuTest(u8, canvasEl, onStatus) {
  if (onStatus) onStatus("Loading SMK-37 pi32v2 WASM emulator...");
  if (!cachedWasmBytes) {
    const res = await fetch(EMU_BASE + "fm1_web.wasm");
    if (!res.ok) throw new Error(`Could not load fm1_web.wasm (HTTP ${res.status})`);
    cachedWasmBytes = new Uint8Array(await res.arrayBuffer());
  }
  if (!cachedJitImports) {
    const mod = await import(EMU_BASE + "jit.js");
    cachedJitImports = mod.jitImports;
  }

  if (onStatus) onStatus("Booting firmware on emulated AC791N CPU...");
  let x;
  const { instance } = await WebAssembly.instantiate(cachedWasmBytes, {
    env: cachedJitImports(() => x),
  });
  x = instance.exports;
  x.fm1_jit(1, 16);

  const p = x.fm1_alloc(u8.length);
  new Uint8Array(x.memory.buffer, p, u8.length).set(u8);
  if (x.fm1_boot_fwsc(p, u8.length, 0, 0, 100) !== 0) {
    return { status: "FAIL", checks: [{ sev: "err", title: "CPU boot", detail: "Emulator rejected .fwsc image (invalid flash layout or unsupported format)." }] };
  }

  const runSec = (sec) => {
    let sum = 0, n = 0;
    const total = Math.floor(sec * 44100);
    for (let i = 0; i < total; i += 128) {
      x.fm1_render(128, 50_000_000);
      if (x.fm1_halted()) return { halted: true, rms: 0 };
      const out = new Float32Array(x.memory.buffer, x.fm1_out_l(), 128);
      for (let j = 0; j < 128; j++) { sum += out[j] * out[j]; n++; }
    }
    return { halted: false, rms: n ? Math.sqrt(sum / n) : 0 };
  };

  const t0 = performance.now();
  const boot = runSec(1.8);
  const checks = [];
  const board = x.fm1_board();

  if (board === 1) {
    checks.push({ sev: "ok", title: "Emulated board detection", detail: "Booted as SMK-37 (board=1)." });
  } else {
    checks.push({ sev: "err", title: "Emulated board detection", detail: `Booted as board=${board} (NOT SMK-37!).` });
  }

  if (boot.halted) {
    checks.push({ sev: "err", title: "CPU boot stability", detail: "CPU halted / crashed during boot!" });
  } else {
    checks.push({ sev: "ok", title: "CPU boot stability", detail: `Survived 1.8s boot without CPU halt (${Math.round(performance.now() - t0)} ms).` });
  }

  if (onStatus) onStatus("Testing keybed input & LCD framebuffer...");
  if (!boot.halted) {
    if (x.fm1_velocity) x.fm1_velocity(4000);
    x.fm1_key(12, 1);
    x.fm1_key(16, 1);
    const note = runSec(0.35);
    x.fm1_key(12, 0);
    x.fm1_key(16, 0);
    if (note.halted) {
      checks.push({ sev: "err", title: "Keybed input test", detail: "CPU halted when pressing keys (C4 + E4)!" });
    } else {
      checks.push({ sev: "ok", title: "Keybed input & audio", detail: `Survived C4+E4 key press (audio RMS ${note.rms.toFixed(4)}).` });
    }
  }

  const lcd = new Uint16Array(x.memory.buffer, x.fm1_lcd(), 240 * 240);
  let lit = 0;
  for (let i = 0; i < lcd.length; i++) if (lcd[i]) lit++;
  const redCrash = isRedCrashScreen(lcd);
  if (redCrash) {
    checks.push({ sev: "err", title: "LCD crash-screen detector", detail: "RED CRASH SCREEN detected in 240×240 framebuffer!" });
  } else if (lit < 500) {
    checks.push({ sev: "warn", title: "LCD framebuffer", detail: `Screen looks blank (${lit} lit pixels).` });
  } else {
    checks.push({ sev: "ok", title: "LCD framebuffer", detail: `Live UI rendered (${lit.toLocaleString()} / 57,600 lit pixels, no crash screen).` });
  }

  // Draw live 240x240 RGB565 snapshot to canvas
  if (canvasEl) {
    const ctx = canvasEl.getContext("2d");
    const img = ctx.createImageData(240, 240);
    const d = img.data;
    for (let i = 0; i < 240 * 240; i++) {
      const px = lcd[i];
      const r = ((px >> 11) & 0x1F) * 255 / 31;
      const g = ((px >> 5) & 0x3F) * 255 / 63;
      const b = (px & 0x1F) * 255 / 31;
      const o = i * 4;
      d[o] = r; d[o + 1] = g; d[o + 2] = b; d[o + 3] = 255;
    }
    ctx.putImageData(img, 0, 0);
  }

  const hasErr = checks.some((c) => c.sev === "err");
  const hasWarn = checks.some((c) => c.sev === "warn");
  return { status: hasErr ? "FAIL" : hasWarn ? "WARN" : "PASS", checks };
}

export function auditElfBytes(u8, fileName = "firmware.elf") {
  const checks = [];
  const dv = new DataView(u8.buffer, u8.byteOffset, u8.byteLength);
  if (u8.length < 52 || u8[0] !== 0x7F || u8[1] !== 0x45 || u8[2] !== 0x4C || u8[3] !== 0x46 || u8[4] !== 1 || u8[5] !== 1) {
    return { status: "FAIL", checks: [{ sev: "err", title: "ELF header", detail: `${fileName} is not a 32-bit little-endian ELF.` }], unaligned: [] };
  }

  const eShoff = dv.getUint32(32, true);
  const eShentsize = dv.getUint16(46, true);
  const eShnum = dv.getUint16(48, true);
  const eShstrndx = dv.getUint16(50, true);
  const dec = new TextDecoder();

  const sections = [];
  for (let i = 0; i < eShnum; i++) {
    const off = eShoff + i * eShentsize;
    sections.push({
      nameOff: dv.getUint32(off, true),
      type: dv.getUint32(off + 4, true),
      flags: dv.getUint32(off + 8, true),
      addr: dv.getUint32(off + 12, true),
      offset: dv.getUint32(off + 16, true),
      size: dv.getUint32(off + 20, true),
      link: dv.getUint32(off + 24, true),
      entsize: dv.getUint32(off + 36, true),
    });
  }

  // SRAM usage & headroom
  let sramEnd = SRAM_BASE;
  for (const s of sections) {
    if ((s.flags & 0x2) && s.addr >= SRAM_BASE && s.addr < SRAM_TOP) {
      const end = s.addr + s.size;
      if (end > sramEnd) sramEnd = end;
    }
  }
  const used = sramEnd - SRAM_BASE;
  const free = SRAM_TOP - sramEnd;
  if (free < 0) {
    checks.push({ sev: "err", title: "SRAM overflow", detail: `Sections end at 0x${sramEnd.toString(16).toUpperCase()} (> 0x01C80000).` });
  } else {
    checks.push({ sev: "ok", title: "SRAM footprint", detail: `${(used / 1024).toFixed(1)} KiB used (${(free / 1024).toFixed(1)} KiB below 0x01C80000).` });
  }

  // Unaligned SRAM object symbols (JIANT V10 EMU 00000001 crash bug class)
  const unaligned = [];
  for (const s of sections) {
    if (s.type === 2 && s.entsize >= 16) {
      const strSec = sections[s.link];
      const count = Math.floor(s.size / s.entsize);
      for (let idx = 0; idx < count; idx++) {
        const o = s.offset + idx * s.entsize;
        const stName = dv.getUint32(o, true);
        const stVal = dv.getUint32(o + 4, true);
        const stSize = dv.getUint32(o + 8, true);
        const stInfo = u8[o + 12];
        if (!stName || (stInfo & 0xF) !== 1) continue;
        if (stVal >= SRAM_BASE && stVal < SRAM_TOP && (stVal & 3) !== 0 && stSize >= 256) {
          let end = strSec.offset + stName;
          while (end < strSec.offset + strSec.size && u8[end] !== 0) end++;
          const name = dec.decode(u8.subarray(strSec.offset + stName, end));
          unaligned.push({ name, addr: stVal, size: stSize, mod: stVal & 3 });
        }
      }
    }
  }

  if (unaligned.length === 0) {
    checks.push({ sev: "ok", title: "4-byte SRAM buffer alignment", detail: "No large (>=256 B) unaligned SRAM buffers found." });
  } else {
    checks.push({
      sev: "warn",
      title: `Unaligned SRAM buffers (${unaligned.length})`,
      detail: `Found ${unaligned.length} buffer(s) at addr%4 != 0. Add __attribute__((aligned(4))) if cast to 32-bit/struct or used by DMA (prevents EMU 00000001 crash on real AC791N hardware).`,
    });
  }

  const hasErr = checks.some((c) => c.sev === "err");
  const hasWarn = checks.some((c) => c.sev === "warn");
  return { status: hasErr ? "FAIL" : hasWarn ? "WARN" : "PASS", checks, unaligned };
}
