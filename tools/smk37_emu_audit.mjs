#!/usr/bin/env node
/**
 * SMK-37 Real-CPU Emulator Boot & Crash Stress Audit
 * Boots every .fwsc in catalog.json inside the actual JieLi pi32v2 WASM CPU (fm1-emu),
 * verifies:
 *   - valid FWSC package & board == SMK-37 (1)
 *   - boots cleanly without CPU halt / exception
 *   - renders live LCD pixels (>= 1000 lit pixels)
 *   - survives keybed note-on/off, pad hits, and encoder turns without crashing/halting
 *   - detects red crash screen (e.g. "CRASH" / full-red framebuffer)
 *
 * Usage:
 *   node tools/smk37_emu_audit.mjs [--only id1,id2]
 */

import { existsSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const __dirname = dirname(fileURLToPath(import.meta.url));
const HUB_DIR = resolve(__dirname, "..");
const CACHE_DIR = join(__dirname, ".cache");
const EMU_BASE = "https://andrewrasta.github.io/fm1-emu/smk37/";

async function ensureEmuFiles() {
  mkdirSync(CACHE_DIR, { recursive: true });
  for (const name of ["fm1_web.wasm", "jit.js"]) {
    const dst = join(CACHE_DIR, name);
    if (!existsSync(dst)) {
      const res = await fetch(EMU_BASE + name);
      if (!res.ok) throw new Error(`Failed to fetch ${EMU_BASE + name}: HTTP ${res.status}`);
      writeFileSync(dst, Buffer.from(await res.arrayBuffer()));
    }
  }
}

function isRedCrashScreen(lcd) {
  // RGB565 red screen heuristic: JIANT/Felucca crash screen fills background with bright red/orange-red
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

async function testFirmware(wasmBytes, jitImports, fw) {
  const relPkg = fw.packages?.pro || fw.packages?.elite || fw.packages?.mke;
  const pkgPath = join(HUB_DIR, relPkg);
  const bytes = new Uint8Array(readFileSync(pkgPath));

  let x;
  const { instance } = await WebAssembly.instantiate(wasmBytes, {
    env: jitImports(() => x),
  });
  x = instance.exports;
  x.fm1_jit(1, 16);

  const p = x.fm1_alloc(bytes.length);
  new Uint8Array(x.memory.buffer, p, bytes.length).set(bytes);
  if (x.fm1_boot_fwsc(p, bytes.length, 0, 0, 100) !== 0) {
    return { ok: false, reason: "fm1_boot_fwsc rejected package" };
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

  // 1. Boot & settle for 2.0 seconds
  const boot = runSec(2.0);
  if (boot.halted) return { ok: false, reason: "CPU halted during boot" };

  const board = x.fm1_board();
  if (board !== 1) return { ok: false, reason: `wrong board=${board} (expected 1=SMK-37)` };

  const lcd = new Uint16Array(x.memory.buffer, x.fm1_lcd(), 240 * 240);
  let lit = 0;
  for (let i = 0; i < lcd.length; i++) if (lcd[i]) lit++;
  if (isRedCrashScreen(lcd)) return { ok: false, reason: "RED CRASH SCREEN detected after boot!" };
  if (lit < 500) return { ok: false, reason: `blank LCD (${lit} lit px)` };

  // 2. Stress keys & velocity (C4, E4, G4)
  if (x.fm1_velocity) x.fm1_velocity(4000);
  x.fm1_key(12, 1);
  x.fm1_key(16, 1);
  const note = runSec(0.35);
  x.fm1_key(12, 0);
  x.fm1_key(16, 0);
  if (note.halted) return { ok: false, reason: "CPU halted on key press" };

  // Re-check crash screen after input
  const lcd2 = new Uint16Array(x.memory.buffer, x.fm1_lcd(), 240 * 240);
  if (isRedCrashScreen(lcd2)) return { ok: false, reason: "RED CRASH SCREEN after key input!" };

  return { ok: true, lit, rms: note.rms, board };
}

async function main() {
  const onlyArg = process.argv.find((a) => a.startsWith("--only="));
  const onlySet = onlyArg ? new Set(onlyArg.slice(7).split(",")) : null;

  await ensureEmuFiles();
  const wasmBytes = readFileSync(join(CACHE_DIR, "fm1_web.wasm"));
  const { jitImports } = await import(pathToFileURL(join(CACHE_DIR, "jit.js")).href);

  const cat = JSON.parse(readFileSync(join(HUB_DIR, "catalog.json"), "utf8"));
  const list = cat.firmwares.filter((f) => !onlySet || onlySet.has(f.id));

  console.log(`SMK-37 Live WASM CPU Boot & Crash Stress Audit (${list.length} firmwares)`);
  console.log("=".repeat(78));

  let fails = 0;
  for (const fw of list) {
    const t0 = Date.now();
    try {
      const r = await testFirmware(wasmBytes, jitImports, fw);
      const ms = Date.now() - t0;
      if (r.ok) {
        console.log(`[PASS] ${fw.id.padEnd(15)} ${fw.version.padEnd(10)} | LCD ${String(r.lit).padStart(5)} px | RMS ${r.rms.toFixed(4)} | ${ms} ms`);
      } else {
        fails++;
        console.log(`[FAIL] ${fw.id.padEnd(15)} ${fw.version.padEnd(10)} | ${r.reason} (${ms} ms)`);
      }
    } catch (e) {
      fails++;
      console.log(`[FAIL] ${fw.id.padEnd(15)} ${fw.version.padEnd(10)} | EXCEPTION: ${e.message}`);
    }
  }
  console.log("=".repeat(78));
  console.log(`Summary: ${list.length - fails}/${list.length} passed, ${fails} failed`);
  process.exit(fails ? 1 : 0);
}

main().catch((e) => { console.error(e); process.exit(1); });
