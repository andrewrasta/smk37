#!/usr/bin/env python3
"""
Weekly SMK-37 Community Radar & Upstream Update Scanner
Runs in GitHub Actions (or locally) to find:
  1. Newer upstream releases for ports in catalog.json
  2. Newly created or recently pushed SMK-37 repositories on GitHub not yet in feed.json / tools.json
Outputs a Markdown report for a GitHub Issue.
"""

import json
import os
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

TOKEN = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or ""
HUB_DIR = Path(__file__).resolve().parent.parent


def gh_get(url: str):
    req = urllib.request.Request(url, headers={
        "Accept": "application/vnd.github+json",
        "User-Agent": "smk37-radar-scanner",
        **({"Authorization": f"Bearer {TOKEN}"} if TOKEN else {}),
    })
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read().decode("utf-8"))


def main():
    cat = json.loads((HUB_DIR / "catalog.json").read_text(encoding="utf-8"))
    feed = json.loads((HUB_DIR / "feed.json").read_text(encoding="utf-8"))
    tools = json.loads((HUB_DIR / "tools.json").read_text(encoding="utf-8"))

    known_urls = set()
    for f in cat.get("firmwares", []):
        for k in ("upstream", "fork"):
            if f.get(k):
                known_urls.add(f[k].lower().rstrip("/").split("/tree/")[0])
    for it in feed.get("items", []):
        if it.get("url"):
            known_urls.add(it["url"].lower().rstrip("/"))
    for c in tools.get("categories", []):
        for t in c.get("items", []):
            if t.get("url"):
                known_urls.add(t["url"].lower().rstrip("/"))

    now = datetime.now(timezone.utc)
    since = (now - timedelta(days=14)).strftime("%Y-%m-%d")

    lines = [
        f"# Weekly SMK-37 Radar Report ({now.strftime('%Y-%m-%d')})",
        "",
        "## 1. Upstream Release Check (Rasta Ports & Community Picks)",
        "",
        "| Firmware | Origin | Hub Version | Upstream Latest | Repo |",
        "|---|---|---|---|---|",
    ]

    updates_found = 0
    seen_up = set()
    for fw in cat.get("firmwares", []):
        up = (fw.get("upstream") or "").replace("https://github.com/", "").strip("/")
        if not up or up in seen_up:
            continue
        seen_up.add(up)
        tag = ""
        try:
            rel = gh_get(f"https://api.github.com/repos/{up}/releases/latest")
            tag = rel.get("tag_name") or ""
        except Exception:
            try:
                rels = gh_get(f"https://api.github.com/repos/{up}/releases?per_page=1")
                if rels:
                    tag = rels[0].get("tag_name") or ""
            except Exception:
                pass
        cur = str(fw.get("version") or "").lstrip("vV")
        lat = tag.lstrip("vV")
        if lat and cur not in lat and lat not in cur:
            updates_found += 1
            origin_lbl = "🌐 Community" if fw.get("origin") == "community" else "⚡ Rasta Port"
            lines.append(f"| **{fw['name']}** | {origin_lbl} | `{fw['version']}` | **{tag}** | [{up}](https://github.com/{up}/releases) |")
    if updates_found == 0:
        lines.append("| *(all checked ports & community picks up to date)* | — | — | — | — |")

    lines.extend([
        "",
        f"## 2. New / Active SMK-37 GitHub Repos (pushed since {since})",
        "",
    ])

    new_repos = []
    for q in (f"smk37+pushed:>={since}", f"smk-37+pushed:>={since}"):
        try:
            res = gh_get(f"https://api.github.com/search/repositories?q={q}&sort=updated&per_page=15")
            for r in res.get("items", []):
                url = (r.get("html_url") or "").lower().rstrip("/")
                if not url or url in known_urls or r.get("fork"):
                    continue
                if any(x[0] == url for x in new_repos):
                    continue
                new_repos.append((
                    url,
                    r.get("full_name", "?"),
                    r.get("stargazers_count", 0),
                    (r.get("pushed_at") or "")[:10],
                    (r.get("description") or "").replace("|", "/"),
                ))
        except Exception:
            pass

    if new_repos:
        lines.append("| Repo | Stars | Pushed | Description |")
        lines.append("|---|---:|---|---|")
        for url, full, stars, pushed, desc in sorted(new_repos, key=lambda x: (-x[2], x[3]))[:15]:
            lines.append(f"| [{full}]({url}) | {stars} | {pushed} | {desc[:90]} |")
    else:
        lines.append("_No brand-new untracked SMK-37 repos found in the last 14 days._")

    print("\n".join(lines))


if __name__ == "__main__":
    main()
