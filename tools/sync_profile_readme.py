#!/usr/bin/env python3
"""Sync SMK-37 Hub updates & firmware catalog to:
  1. smk37/feed.xml (Atom 1.0 feed for RSS readers)
  2. smk37/README.md (SMK-37 Hub repository frontpage)
  3. ../andrewrasta/README.md (GitHub profile frontpage with Updates Feed above Firmwares list)

Usage:
  python tools/sync_profile_readme.py
  python tools/sync_profile_readme.py --profile-readme ../andrewrasta/README.md
"""
from __future__ import annotations

import argparse
import html
import json
import re
from pathlib import Path
from urllib.parse import urlparse

HUB_URL = "https://andrewrasta.github.io/smk37/"
SIM_URL = "https://andrewrasta.github.io/smk37/sim/"


def md_escape(text: str) -> str:
    return text.replace("|", "\\|").replace("\r", " ").replace("\n", " ").strip()


def author_cell(fw: dict) -> str:
    upstream = (fw.get("upstream") or "").strip()
    if upstream:
        m = re.match(r"^https?://github\.com/([^/]+)", upstream, re.I)
        if m:
            handle = m.group(1)
            return f"[@{handle}]({upstream})"
        host = urlparse(upstream).netloc or "Upstream"
        return f"[{host}]({upstream})"
    author = (fw.get("author") or "community").strip()
    return md_escape(author)


def badge_tags(fw: dict) -> str:
    tags: list[str] = []
    if fw.get("testedOnHardware"):
        tags.append("HW Tested")
    if fw.get("trsMidi"):
        tags.append("TRS MIDI OUT")
    if fw.get("ramOnly"):
        tags.append("RAM-Only")
    return f" *({' · '.join(tags)})*" if tags else ""


def build_updates_md(feed: dict, max_items: int = 6) -> str:
    items = feed.get("items") or []
    # Prioritize Andrew Rasta's personal Hub & port updates
    mine = [
        it for it in items
        if it.get("tag") == "Hub" or "andrewrasta" in (it.get("author") or "").lower()
    ]
    chosen = (mine or items)[:max_items]
    lines: list[str] = []
    for it in chosen:
        date = it.get("date", "")
        tag = it.get("tag", "Hub")
        title = md_escape(it.get("title", ""))
        highlight = md_escape(it.get("highlight", ""))
        url = (it.get("url") or HUB_URL).strip()
        fw_id = (it.get("fwId") or "").strip()

        link_parts: list[str] = []
        fw_url = f"{HUB_URL}?fw={fw_id}" if fw_id else ""
        if fw_id:
            link_parts.append(f"[View on Hub]({fw_url})")
        if (
            url
            and url != HUB_URL
            and url != fw_url
            and not url.endswith("/smk37")
        ):
            lbl = "Open Simulator" if "/sim/" in url else "Details"
            link_parts.append(f"[{lbl}]({url})")
        if not link_parts:
            link_parts.append(f"[Open Hub]({HUB_URL})")

        icon = "⚡" if tag == "Hub" else "🔌" if tag == "Feature" else "🎹"
        lines.append(
            f"- **`{date}`** {icon} **{title}** — {highlight} ({' · '.join(link_parts)})"
        )
    lines.append("")
    lines.append(
        f"> 📰 **[View full Updates Changelog & Live SMK-37 Radar →]({HUB_URL}#feed)** "
        f"· 📡 **[Atom / RSS Feed]({HUB_URL}feed.xml)**"
    )
    return "\n".join(lines)


def build_ports_table(fws: list[dict]) -> str:
    lines = [
        "| Firmware | Version | Category | Upstream Author | Hub & Repo |",
        "|---|---|---|---|---|",
    ]
    for fw in fws:
        fw_id = fw["id"]
        name = md_escape(fw["name"])
        ver = md_escape(str(fw.get("version", "")))
        cat = md_escape(str(fw.get("category", "")))
        auth = author_cell(fw)
        links = [f"[Install]({HUB_URL}?fw={fw_id})"]
        if fw.get("fork"):
            links.append(f"[Repo]({fw['fork']})")
        elif fw.get("upstream"):
            links.append(f"[Repo]({fw['upstream']})")
        if fw.get("releaseUrl"):
            links.append(f"[Release]({fw['releaseUrl']})")
        lines.append(
            f"| **{name}**{badge_tags(fw)} | `{ver}` | {cat} | {auth} | {' · '.join(links)} |"
        )
    return "\n".join(lines)


def build_atom_xml(feed: dict) -> str:
    items = feed.get("items") or []
    updated = (feed.get("updated") or "2026-12-27") + "T12:00:00Z"
    out = [
        '<?xml version="1.0" encoding="utf-8"?>',
        '<feed xmlns="http://www.w3.org/2005/Atom">',
        "  <title>SMK-37 Firmware Hub — Updates &amp; Radar</title>",
        "  <subtitle>New FM-1 to SMK-37 firmware ports, WebMIDI flasher upgrades, simulator milestones, and M-Vave SMK-37 ecosystem news by Andrew Rasta.</subtitle>",
        f'  <id>{HUB_URL}feed.xml</id>',
        f'  <link href="{HUB_URL}feed.xml" rel="self" type="application/atom+xml"/>',
        f'  <link href="{HUB_URL}#feed" rel="alternate" type="text/html"/>',
        f"  <updated>{updated}</updated>",
        "  <author><name>Andrew Rasta (@andrewrasta)</name><uri>https://github.com/andrewrasta</uri></author>",
    ]
    for idx, it in enumerate(items):
        date = (it.get("date") or "2026-12-27") + "T12:00:00Z"
        title = html.escape(it.get("title", ""), quote=False)
        highlight = html.escape(it.get("highlight", ""), quote=False)
        tag = html.escape(it.get("tag", "Hub"), quote=True)
        author = html.escape(it.get("author", "andrewrasta"), quote=False)
        fw_id = (it.get("fwId") or "").strip()
        href = f"{HUB_URL}?fw={fw_id}" if fw_id else (it.get("url") or f"{HUB_URL}#feed")
        href_esc = html.escape(href, quote=True)
        slug = re.sub(r"[^a-z0-9]+", "-", (it.get("title") or str(idx)).lower()).strip("-")[:48]
        entry_id = f"urn:smk37-hub:{it.get('date', '2026')}:{slug}"
        out.extend([
            "  <entry>",
            f"    <id>{html.escape(entry_id, quote=False)}</id>",
            f"    <title>[{html.escape(it.get('tag', 'Hub'), quote=False)}] {title}</title>",
            f'    <link href="{href_esc}" rel="alternate" type="text/html"/>',
            f"    <updated>{date}</updated>",
            f"    <author><name>{author}</name></author>",
            f'    <category term="{tag}"/>',
            f"    <summary>{highlight}</summary>",
            "  </entry>",
        ])
    out.append("</feed>")
    return "\n".join(out) + "\n"


def render_profile_readme(catalog: dict, feed: dict) -> str:
    ready = [f for f in catalog.get("firmwares", []) if f.get("ready")]
    rasta = [f for f in ready if f.get("origin", "rasta") != "community"]
    comm = [f for f in ready if f.get("origin") == "community"]
    total = len(ready)
    rasta_n = len(rasta)
    comm_n = len(comm)
    audio_takes = sum(len(f.get("audioTakes") or ([1] if f.get("audio") else [])) for f in ready)
    trs_n = sum(1 for f in ready if f.get("trsMidi"))

    updates_md = build_updates_md(feed, max_items=6)
    ports_md = build_ports_table(rasta)
    comm_md = build_ports_table(comm)

    return f"""# M-Vave SMK-37 Custom Firmware Hub & FM-1 Ports

Open-source **M-Vave FM-1** custom firmwares ported to the **M-Vave SMK-37 Pro, SMK-37 Elite & MKE-P37** with full flash-guard protection (`trimdat`, BTIF, stock USR, `key_mac`), velocity keybed, 16 RGB pads, faders, encoders, pitch/mod wheels, and hardware 3.5mm TRS MIDI OUT (`PC7`).

[![Support on Ko-fi](https://img.shields.io/badge/Ko--fi-Support%20my%20SMK--37%20ports-FF5E5B?style=flat-square&logo=ko-fi&logoColor=white)](https://ko-fi.com/andriitsyhanok)

### Live Web Tools
<!-- HUB-STATS:START -->
- **🎹 [SMK-37 Firmware Hub]({HUB_URL})** — One-click WebMIDI installer for all **{total} live firmwares** (**{rasta_n} Rasta FM-1 ports + {comm_n} community picks**), **{audio_takes}+ real WASM audio previews**, **{trs_n} TRS MIDI OUT builds**, DX7 `.syx` sender, offline Gig Pack `.zip` builder & FAQ
- **📡 [Remote Play (No-Flash)]({SIM_URL}?remote=1)** — Flash `RemoteFM1` once and hot-swap all **{total}** Hub firmwares live on your real SMK-37 screen & controls with zero flash wear
- **▶ [SMK-37 Browser Simulator]({SIM_URL})** — Try all **{total}** firmwares live in your browser with WebAssembly AC791N CPU, stereo audio & controls
- **🛡 [In-Browser Hardware Checker]({HUB_URL}#checker)** & **🎛 [Live WebMIDI Tester]({HUB_URL}#tester)** — Verify `.fwsc` CRCs, calibration safety, live WASM CPU boot & `.elf` 4-byte SRAM alignment, plus test all 37 keys/16 pads with velocity heatmap
<!-- HUB-STATS:END -->

---

### 📡 Latest Hub Updates

<!-- HUB-UPDATES:START -->
{updates_md}
<!-- HUB-UPDATES:END -->

---

### ⚡ My FM-1 → SMK-37 Ports ({rasta_n} Live)

<!-- HUB-PORTS:START -->
{ports_md}
<!-- HUB-PORTS:END -->

---

### 🌐 Community Picks on the Hub ({comm_n} Live)

<!-- HUB-COMMUNITY:START -->
<details>
<summary>Show all <strong>{comm_n} verified native &amp; community SMK-37 firmwares</strong> installable on the Hub</summary>

<br>

{comm_md}

</details>
<!-- HUB-COMMUNITY:END -->

---

*All ports are GPL-3.0-only, credit their original FM-1 authors, and build on [Felucca](https://github.com/hugelton/Felucca), [genkigenki/fm1-to-smk37](https://github.com/genkigenki/fm1-to-smk37), [joakimeriksson/fm1-emu](https://github.com/joakimeriksson/fm1-emu), and [jvitkauskas/m-bootloader](https://github.com/jvitkauskas/m-bootloader).*
"""


def render_hub_readme(catalog: dict, feed: dict) -> str:
    ready = [f for f in catalog.get("firmwares", []) if f.get("ready")]
    rasta = [f for f in ready if f.get("origin", "rasta") != "community"]
    comm = [f for f in ready if f.get("origin") == "community"]
    total = len(ready)
    rasta_n = len(rasta)
    comm_n = len(comm)
    fwsc_n = sum(
        sum(1 for v in (f.get("packages") or {}).values() if v)
        for f in ready
    )
    audio_takes = sum(len(f.get("audioTakes") or ([1] if f.get("audio") else [])) for f in ready)
    trs_n = sum(1 for f in ready if f.get("trsMidi"))

    updates_md = build_updates_md(feed, max_items=6)
    ports_md = build_ports_table(rasta)
    comm_md = build_ports_table(comm)

    return f"""# SMK-37 Firmware Hub

One-click WebMIDI browser installer, live WebAssembly simulator, and **Remote Play (No-Flash)** hub for **{total} verified open-source firmwares** (**{rasta_n} FM-1 → SMK-37 ports + {comm_n} community picks**, **{fwsc_n} `.fwsc` packages**) for the **M-Vave SMK-37 Pro, SMK-37 Elite, and MKE-P37**.

[![SMK-37 Firmware Hub](./img/og-smk37.png)]({HUB_URL})

[![Open SMK-37 Hub](https://img.shields.io/badge/Live%20Hub-andrewrasta.github.io%2Fsmk37-42f5f5?style=flat-square)]({HUB_URL})
[![Support on Ko-fi](https://img.shields.io/badge/Ko--fi-Support%20my%20SMK--37%20ports-FF5E5B?style=flat-square&logo=ko-fi&logoColor=white)](https://ko-fi.com/andriitsyhanok)
[![License: GPL-3.0-only](https://img.shields.io/badge/License-GPL--3.0--only-a855f7?style=flat-square)](./LICENSE)

## Live Web Tools
- **🎹 [SMK-37 Firmware Hub]({HUB_URL})** — One-click Chrome/Edge WebMIDI flasher for all **{total} live firmwares**, **{audio_takes}+ real WASM audio previews**, **{trs_n} hardware 3.5mm TRS MIDI OUT builds**, DX7 `.syx` bank sender, offline Gig Pack `.zip` builder & interactive panel map
- **📡 [Remote Play (No-Flash)]({SIM_URL}?remote=1)** — Flash `RemoteFM1 0.4.1` once and run any of the **{total}** Hub firmwares live on your real SMK-37 screen & controls over USB/BLE with zero flash wear
- **▶ [SMK-37 Browser Simulator]({SIM_URL})** — Try all **{total}** firmwares right in your browser (AC791N COPEX WebAssembly CPU, stereo audio, 37 velocity keys, 16 RGB pads, faders, knobs & WebMIDI input)
- **🛡 [In-Browser Hardware Checker]({HUB_URL}#checker)** & **🎛 [Live WebMIDI Tester]({HUB_URL}#tester)** — Verify `.fwsc` CRCs, `0x980F` chip keys, calibration safety, live WASM CPU boot & `.elf` 4-byte SRAM alignment, plus test all keys/pads with a live velocity heatmap

## Safety First
Every `.fwsc` package hosted here is checked for `0x980F` SMK-37 chip-key encryption and preserves your unit's factory calibration (`trimdat`), Bluetooth pairings (`BTIF`), stock `USR` resources, and `key_mac`. Back up your full 1 MiB flash with [M-Flasher](https://github.com/jvitkauskas/m-flasher) and install [m-bootloader](https://github.com/jvitkauskas/m-bootloader) for effortless hardware recovery.

## Latest Hub Updates

{updates_md}

## My FM-1 → SMK-37 Ports ({rasta_n} Live)

{ports_md}

## Community Picks on the Hub ({comm_n} Live)

<details>
<summary>Show all <strong>{comm_n} verified native &amp; community SMK-37 firmwares</strong> installable on the Hub</summary>

<br>

{comm_md}

</details>

## Built On
- [Felucca](https://github.com/hugelton/Felucca) WebMIDI updater (`fm1pkg.js`, `fm1ota.js`)
- [fm1-to-smk37](https://github.com/genkigenki/fm1-to-smk37) hardware map & porting kit
- [fm1-emu](https://github.com/joakimeriksson/fm1-emu) WebAssembly AC791N hardware emulator
- [m-bootloader](https://github.com/jvitkauskas/m-bootloader) & [M-Flasher](https://github.com/jvitkauskas/m-flasher)

Licensed under **GPL-3.0-only**. Every firmware credits its original upstream author under its own open-source license.
"""


def main() -> None:
    parser = argparse.ArgumentParser(description="Sync Hub feed.xml, Hub README.md, and GitHub profile README.")
    root = Path(__file__).resolve().parent.parent
    parser.add_argument("--hub-dir", type=Path, default=root)
    parser.add_argument(
        "--profile-readme",
        type=Path,
        default=root.parent / "andrewrasta" / "README.md",
    )
    args = parser.parse_args()

    catalog = json.loads((args.hub_dir / "catalog.json").read_text(encoding="utf-8"))
    feed = json.loads((args.hub_dir / "feed.json").read_text(encoding="utf-8"))

    feed_xml_path = args.hub_dir / "feed.xml"
    feed_xml_path.write_text(build_atom_xml(feed), encoding="utf-8", newline="\n")
    print(f"Wrote {feed_xml_path} ({len(feed.get('items', []))} entries)")

    hub_readme_path = args.hub_dir / "README.md"
    hub_readme_text = render_hub_readme(catalog, feed)
    hub_readme_path.write_text(hub_readme_text, encoding="utf-8", newline="\n")
    print(f"Wrote {hub_readme_path} ({len(hub_readme_text.splitlines())} lines)")

    if args.profile_readme.parent.exists():
        readme_text = render_profile_readme(catalog, feed)
        args.profile_readme.write_text(readme_text, encoding="utf-8", newline="\n")
        print(f"Wrote {args.profile_readme} ({len(readme_text.splitlines())} lines)")
    else:
        print(f"Skipped profile README (directory not found: {args.profile_readme.parent})")


if __name__ == "__main__":
    main()
