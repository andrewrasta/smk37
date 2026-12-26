// SPDX-License-Identifier: GPL-3.0-only
// RemoteFM1 v2 WebMIDI Host Bridge for SMK-37 Firmware Hub ("Remote Play — No Flash")
// Speaks the RemoteFM1 v2 wire protocol (docs/PROTOCOL.md, remote_proto.h) directly in JS:
//   - Discovers any connected SMK-37 or FM-1 running RemoteFM1 via HELLO (0x01) -> HELLO_R (0x41)
//   - Streams 240x240 RGB565 LCD diffs as compressed TILES (0x12: FILL / PAL / RLE / RAW)
//   - Streams LED updates (0x11) + keepalive
//   - Receives live hardware keys (with velocity via TOUCH 0x14), buttons, encoders, MASTER, and PANEL_R resyncs

export const RF_SX_ID = [0x7D, 0x52, 0x46];
export const CMD = {
  HELLO: 0x01, SESSION: 0x10, LEDS: 0x11, TILES: 0x12, PANEL_REQ: 0x13, TOUCH: 0x14,
  HELLO_R: 0x41, ACK: 0x46, FRAME_ACK: 0x52, PANEL_R: 0x53, MIDI_IN: 0x54,
};
export const ENC = { RAW: 0, FILL: 1, PAL: 2, RLE: 3 };
const SX_BODY_MAX = 960; // safely under RF_SX_BODY_MAX (1024)
const TILE_SZ = 16;

// FM-1 matrix button id (0..13) -> SMK-37 button index (0..17) matching smk_input.h / PANEL_DEFAULT
export const SMK_BTN_OF_FM1 = [4, 5, 14, 8, 9, 7, 13, 10, 12, 11, 6, 15, 16, 17];
// FM-1 matrix encoder id (0..6: SEL, ALGO, K1, K2, K3, K4, PRESET) -> SMK-37 encoder id (1..7: K2..K8; K1=0 is MASTER)
export const SMK_ENC_OF_FM1 = [1, 2, 4, 5, 6, 7, 3];

export function pack7(input) {
  const n = input.length;
  const out = new Uint8Array(n + Math.ceil(n / 7));
  let o = 0;
  for (let i = 0; i < n;) {
    const g = Math.min(7, n - i);
    let msb = 0;
    for (let k = 0; k < g; k++) msb |= (input[i + k] >> 7) << k;
    out[o++] = msb;
    for (let k = 0; k < g; k++) out[o++] = input[i + k] & 0x7F;
    i += g;
  }
  return out.subarray(0, o);
}

export function unpack7(input) {
  const out = new Uint8Array(input.length);
  let o = 0, g = 0, msb = 0;
  for (let i = 0; i < input.length; i++) {
    if (g === 0) { msb = input[i]; g = 1; continue; }
    out[o++] = (input[i] & 0x7F) | (((msb >> (g - 1)) & 1) << 7);
    if (++g === 8) g = 0;
  }
  return out.subarray(0, o);
}

export function buildSysex(cmd, body = new Uint8Array(0)) {
  const packed = pack7(body);
  const msg = new Uint8Array(6 + packed.length);
  msg[0] = 0xF0; msg[1] = 0x7D; msg[2] = 0x52; msg[3] = 0x46; msg[4] = cmd & 0x7F;
  msg.set(packed, 5);
  msg[5 + packed.length] = 0xF7;
  return msg;
}

export function parseSysex(data) {
  if (!data || data.length < 6 || data[0] !== 0xF0 || data[data.length - 1] !== 0xF7) return null;
  if (data[1] !== 0x7D || data[2] !== 0x52 || data[3] !== 0x46) return null;
  return { cmd: data[4], body: unpack7(data.subarray(5, data.length - 1)) };
}

export function parseHelloR(body) {
  if (!body || body.length < 51) return null;
  const rd16 = (o) => body[o] | (body[o + 1] << 8);
  const cstr = (o, len) => {
    let s = "";
    for (let i = 0; i < len && body[o + i]; i++) s += String.fromCharCode(body[o + i]);
    return s;
  };
  const name = cstr(0, 16);
  const proto = body[16];
  if (name !== "RemoteFM1" || proto !== 2) return null;
  const ver = cstr(17, 8);
  const transports = body[25];
  const sxq = rd16(29);
  const sxBodyMax = rd16(39) || 1024;
  const identity = cstr(43, 8);
  const screenW = body.length >= 55 ? rd16(51) : 240;
  const screenH = body.length >= 55 ? rd16(53) : 240;
  const caps = body.length >= 57 ? rd16(55) : 0;
  const maxInFlight = body.length >= 58 ? (body[57] || 2) : 2;
  const fwVer = body.length >= 67 ? cstr(59, 8) : ver;
  const ble = sxq <= 256 && !!(transports & 0x10);
  return { name, proto, ver: fwVer || ver, transports, sxq, sxBodyMax, identity, screenW, screenH, caps, maxInFlight, ble };
}

// Encode one w*h tile from a 240x240 native-endian RGB565 framebuffer into the smallest RemoteFM1 rect
export function encodeTile(fb, x, y, w, h) {
  const n = w * h;
  const first = fb[y * 240 + x];
  let same = true;
  const colors = [first];
  const colorMap = new Map([[first, 0]]);
  for (let r = 0; r < h; r++) {
    const row = (y + r) * 240 + x;
    for (let c = 0; c < w; c++) {
      const p = fb[row + c];
      if (p !== first) same = false;
      if (colors.length <= 16 && !colorMap.has(p)) {
        colorMap.set(p, colors.length);
        colors.push(p);
      }
    }
  }
  // 1. FILL (2 bytes payload)
  if (same) {
    return new Uint8Array([x, y, w, h, ENC.FILL, (first >> 8) & 0xFF, first & 0xFF]);
  }
  // 2. PAL (2..16 unique colors -> 1/2/4 bpp, row-aligned MSB-first)
  let best = null;
  if (colors.length <= 16) {
    const k = colors.length;
    const bpp = k <= 2 ? 1 : k <= 4 ? 2 : 4;
    const rowBytes = Math.ceil((w * bpp) / 8);
    const pal = new Uint8Array(5 + 1 + k * 2 + rowBytes * h);
    pal[0] = x; pal[1] = y; pal[2] = w; pal[3] = h; pal[4] = ENC.PAL; pal[5] = k;
    let o = 6;
    for (let i = 0; i < k; i++) { pal[o++] = (colors[i] >> 8) & 0xFF; pal[o++] = colors[i] & 0xFF; }
    for (let r = 0; r < h; r++) {
      const row = (y + r) * 240 + x;
      let cur = 0, bits = 0;
      for (let c = 0; c < w; c++) {
        const idx = colorMap.get(fb[row + c]);
        cur = (cur << bpp) | idx;
        bits += bpp;
        if (bits === 8) { pal[o++] = cur; cur = 0; bits = 0; }
      }
      if (bits > 0) pal[o++] = cur << (8 - bits);
    }
    best = pal;
  }
  // 3. RLE ((len-1) hi lo)
  const rleTmp = [];
  let runC = -1, runLen = 0;
  for (let r = 0; r < h; r++) {
    const row = (y + r) * 240 + x;
    for (let c = 0; c < w; c++) {
      const p = fb[row + c];
      if (p === runC && runLen < 256) {
        runLen++;
      } else {
        if (runLen > 0) rleTmp.push(runLen - 1, (runC >> 8) & 0xFF, runC & 0xFF);
        runC = p; runLen = 1;
      }
    }
  }
  if (runLen > 0) rleTmp.push(runLen - 1, (runC >> 8) & 0xFF, runC & 0xFF);
  if (!best || 5 + rleTmp.length < best.length) {
    const rle = new Uint8Array(5 + rleTmp.length);
    rle[0] = x; rle[1] = y; rle[2] = w; rle[3] = h; rle[4] = ENC.RLE;
    rle.set(rleTmp, 5);
    best = rle;
  }
  // 4. RAW fallback
  if (5 + n * 2 < best.length) {
    const raw = new Uint8Array(5 + n * 2);
    raw[0] = x; raw[1] = y; raw[2] = w; raw[3] = h; raw[4] = ENC.RAW;
    let o = 5;
    for (let r = 0; r < h; r++) {
      const row = (y + r) * 240 + x;
      for (let c = 0; c < w; c++) {
        const p = fb[row + c];
        raw[o++] = (p >> 8) & 0xFF; raw[o++] = p & 0xFF;
      }
    }
    best = raw;
  }
  return best;
}

export function isRemoteCandidatePort(name) {
  const n = String(name || "");
  return (/FM-1|SMK-37|MKE-P37|RemoteFM1/i.test(n)) && !/update|ota-/i.test(n);
}

function randomHostId() {
  const a = new Uint32Array(1);
  if (globalThis.crypto?.getRandomValues) globalThis.crypto.getRandomValues(a);
  else a[0] = (Math.random() * 0xFFFFFFFF) >>> 0;
  return a[0] || 1;
}

export class RemoteBridge {
  constructor(callbacks = {}) {
    this.cb = callbacks; // { onStatus, onKey, onButton, onEnc, onMaster, onMidiIn }
    this.access = null;
    this.input = null;
    this.output = null;
    this.unit = null;
    this.state = "idle"; // idle | searching | active | taken | error
    this.hostId = randomHostId();
    this.shadow = new Uint16Array(240 * 240);
    this.latestFb = null;
    this.fbDirty = false;
    this.frameSeq = 1;
    this.inFlight = 0;
    this.lastSendAt = 0;
    this.lastLedAt = 0;
    this.lastPanelAt = 0;
    this.lastAckAt = 0;
    this.ackCount = 0;
    this.fps = 0;
    this.fpsT = 0;
    this.fpsAcks = 0;
    this.timer = null;
    this.lastKeys = 0;
    this.lastBtns = 0;
    this.lastEnc = null;
    this.masterMsb = 0;
    this.lastMaster = -1;
    this.probeListeners = [];
    this.onMidiBound = (e) => this._onMidi(e);
  }

  _emitStatus(state, detail = "") {
    this.state = state;
    this.cb.onStatus?.({ state, detail, unit: this.unit, fps: this.fps });
  }

  async connect() {
    if (this.state === "active" || this.state === "searching") return true;
    if (!navigator.requestMIDIAccess) {
      this._emitStatus("error", "Web MIDI not supported in this browser (use Chrome, Edge, or Brave).");
      return false;
    }
    this._emitStatus("searching", "Requesting Web MIDI (SysEx) access…");
    try {
      this.access = await navigator.requestMIDIAccess({ sysex: true });
    } catch (err) {
      this._emitStatus("error", "Web MIDI SysEx permission denied.");
      return false;
    }
    this.unit = null;
    this._emitStatus("searching", "Scanning MIDI ports for RemoteFM1…");
    return new Promise((resolve) => {
      const ins = [...this.access.inputs.values()].filter((p) => p.state === "connected");
      const outs = [...this.access.outputs.values()].filter((p) => p.state === "connected");
      // Prefer candidate ports first, fallback to all connected pairs
      const candOuts = outs.filter((o) => isRemoteCandidatePort(o.name));
      const scanOuts = candOuts.length ? candOuts : outs;
      if (!ins.length || !scanOuts.length) {
        this._emitStatus("error", "No MIDI ports detected. Connect your SMK-37 running RemoteFM1 over USB or BLE.");
        resolve(false);
        return;
      }
      let settled = false;
      const cleanupProbes = () => {
        for (const { inp, fn } of this.probeListeners) inp.removeEventListener("midimessage", fn);
        this.probeListeners = [];
      };
      const done = (ok, msg) => {
        if (settled) return;
        settled = true;
        clearTimeout(timeout);
        cleanupProbes();
        if (!ok) this._emitStatus("error", msg);
        resolve(ok);
      };
      for (const inp of ins) {
        const fn = (e) => {
          const sx = parseSysex(e.data);
          if (!sx || sx.cmd !== CMD.HELLO_R) return;
          const info = parseHelloR(sx.body);
          if (!info) return;
          const out = scanOuts.find((o) => o.name === inp.name) || outs.find((o) => o.name === inp.name) || scanOuts[0];
          if (!out) return;
          this.unit = info;
          this.input = inp;
          this.output = out;
          done(true, "");
          this._startSession();
        };
        inp.addEventListener("midimessage", fn);
        this.probeListeners.push({ inp, fn });
      }
      const helloName = new TextEncoder().encode("SMK37Hub");
      const helloMsg = buildSysex(CMD.HELLO, helloName);
      for (const out of scanOuts) {
        try { out.send(helloMsg); } catch {}
      }
      const timeout = setTimeout(() => {
        done(false, "No RemoteFM1 unit answered HELLO. Flash RemoteFM1 0.4.1 onto your SMK-37 first, then reconnect.");
      }, 2200);
    });
  }

  _startSession() {
    this.input.addEventListener("midimessage", this.onMidiBound);
    this.shadow.fill(0);
    this.fbDirty = true;
    this.inFlight = 0;
    this.frameSeq = 1;
    this.lastEnc = null;
    this.lastKeys = 0;
    this.lastBtns = 0;
    this.lastPanelAt = performance.now();
    this.fpsT = performance.now();
    this.fpsAcks = 0;
    // SESSION start=1, keepalive=3000ms, hostId
    const body = new Uint8Array((this.unit.caps & 0x8000) ? 7 : 3);
    body[0] = 1;
    body[1] = 3000 & 0xFF; body[2] = (3000 >> 8) & 0xFF;
    if (body.length === 7) {
      body[3] = this.hostId & 0xFF; body[4] = (this.hostId >> 8) & 0xFF;
      body[5] = (this.hostId >> 16) & 0xFF; body[6] = (this.hostId >>> 24) & 0xFF;
    }
    this._send(CMD.SESSION, body);
    if (this.unit.caps & 0x0400) {
      // Enable real key velocity (TOUCH bit0)
      this._send(CMD.TOUCH, new Uint8Array([0x01]));
    }
    const tr = this.unit.ble ? "BLE MIDI" : "USB MIDI";
    this._emitStatus("active", `Connected to ${this.unit.identity || "RemoteFM1"} v${this.unit.ver} (${tr})`);
    clearInterval(this.timer);
    this.timer = setInterval(() => this._tick(), this.unit.ble ? 80 : 33);
  }

  disconnect() {
    clearInterval(this.timer);
    this.timer = null;
    if (this.output && this.state === "active") {
      const body = new Uint8Array((this.unit?.caps & 0x8000) ? 7 : 3);
      body[0] = 0;
      if (body.length === 7) {
        body[3] = this.hostId & 0xFF; body[4] = (this.hostId >> 8) & 0xFF;
        body[5] = (this.hostId >> 16) & 0xFF; body[6] = (this.hostId >>> 24) & 0xFF;
      }
      try { this._send(CMD.SESSION, body); } catch {}
    }
    if (this.input) this.input.removeEventListener("midimessage", this.onMidiBound);
    this.input = null;
    this.output = null;
    this.unit = null;
    this._emitStatus("idle", "Disconnected");
  }

  pushLcd(rgb565) {
    if (!rgb565 || rgb565.length !== 240 * 240) return;
    if (!this.latestFb) this.latestFb = new Uint16Array(240 * 240);
    this.latestFb.set(rgb565);
    this.fbDirty = true;
  }

  pushLeds(ledsFloat41) {
    if (this.state !== "active" || !ledsFloat41) return;
    const now = performance.now();
    if (now - this.lastLedAt < 80) return;
    this.lastLedAt = now;
    // Pack a lightweight keepalive / LEDs frame (45 bytes)
    const body = new Uint8Array(45);
    // Map PLAY LED if lit
    if (ledsFloat41[12] > 0.3) body[44] = 1;
    this._send(CMD.LEDS, body);
  }

  _send(cmd, body) {
    if (!this.output) return;
    try { this.output.send(buildSysex(cmd, body)); } catch {}
  }

  _tick() {
    if (this.state !== "active") return;
    const now = performance.now();
    if (now - this.lastPanelAt > 2500) {
      this._emitStatus("error", "RemoteFM1 heartbeat lost — reconnect USB/BLE.");
      this.disconnect();
      return;
    }
    if (now - this.lastLedAt > 900) {
      this.lastLedAt = now;
      this._send(CMD.LEDS, new Uint8Array(45));
    }
    if (this.inFlight > 0 && now - this.lastAckAt > 1500) this.inFlight = 0;
    if (!this.fbDirty || !this.latestFb) return;
    const maxFlight = this.unit?.ble ? 1 : (this.unit?.maxInFlight || 2);
    if (this.inFlight >= maxFlight) return;
    this._sendDiffFrame();
  }

  _sendDiffFrame() {
    const fb = this.latestFb;
    const sh = this.shadow;
    const rects = [];
    const maxBody = Math.min(SX_BODY_MAX, (this.unit?.sxBodyMax || 1024) - 16);
    const maxTilesPerFrame = this.unit?.ble ? 18 : 225;
    let changed = 0;
    outer:
    for (let ty = 0; ty < 240; ty += TILE_SZ) {
      for (let tx = 0; tx < 240; tx += TILE_SZ) {
        let diff = false;
        for (let r = 0; r < TILE_SZ && !diff; r++) {
          const row = (ty + r) * 240 + tx;
          for (let c = 0; c < TILE_SZ; c++) {
            if (fb[row + c] !== sh[row + c]) { diff = true; break; }
          }
        }
        if (!diff) continue;
        rects.push({ tx, ty, bytes: encodeTile(fb, tx, ty, TILE_SZ, TILE_SZ) });
        for (let r = 0; r < TILE_SZ; r++) {
          const row = (ty + r) * 240 + tx;
          for (let c = 0; c < TILE_SZ; c++) sh[row + c] = fb[row + c];
        }
        if (++changed >= maxTilesPerFrame) break outer;
      }
    }
    if (changed < maxTilesPerFrame) this.fbDirty = false;
    if (!rects.length) return;
    const frameId = this.frameSeq = (this.frameSeq + 1) & 0xFFFF || 1;
    let idx = 0;
    while (idx < rects.length) {
      const chunk = [];
      let sz = 4; // frame16 + flags8 + nrects8
      while (idx < rects.length && chunk.length < 255 && (chunk.length === 0 || sz + rects[idx].bytes.length <= maxBody)) {
        chunk.push(rects[idx].bytes);
        sz += rects[idx].bytes.length;
        idx++;
      }
      const isEnd = idx >= rects.length;
      const body = new Uint8Array(sz);
      body[0] = frameId & 0xFF; body[1] = (frameId >> 8) & 0xFF;
      body[2] = isEnd ? 0x01 : 0x00;
      body[3] = chunk.length;
      let o = 4;
      for (const r of chunk) { body.set(r, o); o += r.length; }
      this._send(CMD.TILES, body);
    }
    this.inFlight++;
    this.lastAckAt = performance.now();
  }

  _onMidi(e) {
    const d = e.data;
    if (!d || !d.length) return;
    if (d[0] === 0xF0) {
      const sx = parseSysex(d);
      if (!sx) return;
      if (sx.cmd === CMD.FRAME_ACK && sx.body.length >= 12) {
        if (this.inFlight > 0) this.inFlight--;
        this.lastAckAt = performance.now();
        this.fpsAcks++;
        const dt = this.lastAckAt - this.fpsT;
        if (dt >= 1000) {
          this.fps = Math.round((this.fpsAcks * 1000) / dt);
          this.fpsAcks = 0;
          this.fpsT = this.lastAckAt;
          this._emitStatus("active", `Live on ${this.unit?.identity || "RemoteFM1"} · ${this.fps} fps`);
        }
        if (sx.body[2] & 0x02) { // shadow was reset on device
          this.shadow.fill(0);
          this.fbDirty = true;
        }
      } else if (sx.cmd === CMD.PANEL_R && sx.body.length >= 25) {
        this._handlePanelR(sx.body);
      } else if (sx.cmd === CMD.MIDI_IN && sx.body.length > 0) {
        this.cb.onMidiIn?.(sx.body);
      }
      return;
    }
    if (this.state !== "active") return;
    const st = d[0];
    // Panel keys: ch 16 (9F/8F), note 53..79 -> key 0..26 (F3..G5)
    if ((st === 0x9F || st === 0x8F) && d.length >= 3) {
      const k = d[1] - 53;
      if (k >= 0 && k < 27) {
        const on = st === 0x9F && d[2] > 0;
        if (on) this.lastKeys |= (1 << k); else this.lastKeys &= ~(1 << k);
        this.cb.onKey?.(k, on, d[2]);
      }
    // Panel buttons: ch 15 (9E/8E), note 0..13
    } else if ((st === 0x9E || st === 0x8E) && d.length >= 3) {
      const b = d[1];
      if (b < 14) {
        const on = st === 0x9E && d[2] > 0;
        if (on) this.lastBtns |= (1 << b); else this.lastBtns &= ~(1 << b);
        this.cb.onButton?.(b, on);
      }
    // Encoders & MASTER: ch 15 (BE)
    } else if (st === 0xBE && d.length >= 3) {
      const cc = d[1], val = d[2];
      if (cc >= 16 && cc < 23) {
        const delta = val - 64;
        if (delta !== 0) this.cb.onEnc?.(cc - 16, delta);
      } else if (cc === 7) {
        this.masterMsb = val;
      } else if (cc === 39) {
        const adc = ((this.masterMsb << 7) | val) >> 4;
        this.lastMaster = adc;
        this.cb.onMaster?.(adc);
      }
    }
  }

  _handlePanelR(b) {
    this.lastPanelAt = performance.now();
    const rd16 = (o) => b[o] | (b[o + 1] << 8);
    const rd32 = (o) => (b[o] | (b[o + 1] << 8) | (b[o + 2] << 16) | (b[o + 3] << 24)) >>> 0;
    const flags = b[24];
    if (b.length >= 29) {
      const owner = rd32(25);
      if ((flags & 1) && owner && owner !== this.hostId) {
        this._emitStatus("taken", "Another host took control of this RemoteFM1 unit. Click Reconnect to take it back.");
        return;
      }
    }
    const keys = rd32(0), btns = rd16(4), master = rd16(20);
    if (keys !== this.lastKeys) {
      for (let k = 0; k < 27; k++) {
        const was = (this.lastKeys >>> k) & 1, now = (keys >>> k) & 1;
        if (was !== now) this.cb.onKey?.(k, !!now, 100);
      }
      this.lastKeys = keys;
    }
    if (btns !== this.lastBtns) {
      for (let i = 0; i < 14; i++) {
        const was = (this.lastBtns >>> i) & 1, now = (btns >>> i) & 1;
        if (was !== now) this.cb.onButton?.(i, !!now);
      }
      this.lastBtns = btns;
    }
    if (master !== this.lastMaster && master <= 1023) {
      this.lastMaster = master;
      this.cb.onMaster?.(master);
    }
  }
}
