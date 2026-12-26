#!/usr/bin/env python3
"""Nightly SMK-37 Upstream Release Watcher & Live GitHub Pulse Updater.

Reads catalog.json, checks each unique upstream GitHub repo for newer releases,
queries GitHub Search API for recently active SMK-37 community repos, and writes:
  - updates.json  (upstream release & star metadata per firmware id)
  - pulse.json    (freshest active SMK-37 GitHub repositories)

Uses only Python standard library so GitHub Actions needs zero pip installs.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CATALOG_PATH = ROOT / "catalog.json"
UPDATES_PATH = ROOT / "updates.json"
PULSE_PATH = ROOT / "pulse.json"

TOKEN = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or ""


def api_get(url: str):
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "andrewrasta-smk37-radar/1.0",
    }
    if TOKEN:
        headers["Authorization"] = f"Bearer {TOKEN}"
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return json.loads(resp.read().decode("utf-8")), resp.status
    except urllib.error.HTTPError as e:
        return None, e.code
    except Exception:
        return None, 0


def parse_gh_slug(url: str) -> str | None:
    m = re.match(r"^https?://github\.com/([^/]+/[^/#?]+)", (url or "").strip(), re.I)
    if not m:
        return None
    return m.group(1).removesuffix(".git")


def parse_ver_tuple(s: str) -> tuple[tuple[int, ...] | None, bool]:
    if not s:
        return None, False
    raw = s.strip()
    is_pre = bool(re.search(r"(?:^|[-_.])(alpha|beta|rc|pre|dev)(?:[-_.]?\d*)?$", raw, re.I))
    # Strip known prefixes like 'smk37-', 'fumi-', 'release-', 'ver-', 'v'
    cleaned = re.sub(r"^(?:smk37[-_]?|fm1[-_]?|release[-_]?|ver[-_]?|fumi[-_]?)+", "", raw, flags=re.I)
    cleaned = re.sub(r"^v(?=\d)", "", cleaned, flags=re.I)
    # Strip trailing port or prerelease suffixes before extracting numeric components
    cleaned = re.split(r"[-+](?:smk37|alpha|beta|rc|pre|dev)", cleaned, maxsplit=1, flags=re.I)[0]
    nums = re.findall(r"\d+", cleaned)
    if not nums:
        return None, is_pre
    return tuple(int(n) for n in nums[:4]), is_pre


def is_newer_version(latest_tag: str, current_ver: str) -> bool:
    if not latest_tag or not current_ver:
        return False
    lt, lt_pre = parse_ver_tuple(latest_tag)
    cv, cv_pre = parse_ver_tuple(current_ver)
    if not lt or not cv:
        return False
    # Ignore unrelated date-stamped tags (e.g. 20261220) or single-integer build numbers (e.g. quest-43 vs 0.9)
    if lt[0] >= 2000 and cv[0] < 100:
        return False
    if len(lt) == 1 and len(cv) >= 2 and lt[0] > 10:
        return False
    # Pad tuples to same length
    n = max(len(lt), len(cv))
    lt_p = lt + (0,) * (n - len(lt))
    cv_p = cv + (0,) * (n - len(cv))
    if lt_p > cv_p:
        return True
    if lt_p == cv_p and cv_pre and not lt_pre:
        return True
    return False


def load_existing(path: Path) -> dict:
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {}


def main() -> int:
    now_iso = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    today = now_iso[:10]
    cat = json.loads(CATALOG_PATH.read_text(encoding="utf-8"))
    fws = cat.get("firmwares", [])

    prev_updates = load_existing(UPDATES_PATH).get("firmwares", {})
    repo_cache: dict[str, dict] = {}
    out_fw: dict[str, dict] = {}
    updates_found = 0
    checked_repos = 0

    for fw in fws:
        fid = fw["id"]
        slug = parse_gh_slug(fw.get("upstream", ""))
        if not slug:
            continue
        if slug not in repo_cache:
            repo_info, status = api_get(f"https://api.github.com/repos/{slug}")
            if status == 403 or status == 429:
                print(f"Rate-limited at {slug} (HTTP {status}); keeping remaining cached entries.", file=sys.stderr)
                break
            rel_info = None
            if repo_info:
                checked_repos += 1
                rel_info, _ = api_get(f"https://api.github.com/repos/{slug}/releases/latest")
            repo_cache[slug] = {
                "repo": repo_info,
                "release": rel_info,
            }

        entry = repo_cache.get(slug)
        if not entry or not entry.get("repo"):
            if fid in prev_updates:
                out_fw[fid] = prev_updates[fid]
            continue

        rinfo = entry["repo"]
        rel = entry.get("release") or {}
        latest_tag = rel.get("tag_name") or ""
        latest_url = rel.get("html_url") or rinfo.get("html_url") or ""
        latest_date = (rel.get("published_at") or "")[:10]
        cur_ver = fw.get("version") or ""
        newer = is_newer_version(latest_tag, cur_ver)
        if newer:
            updates_found += 1

        out_fw[fid] = {
            "repo": slug,
            "stars": int(rinfo.get("stargazers_count") or 0),
            "pushedAt": (rinfo.get("pushed_at") or "")[:10],
            "currentVersion": cur_ver,
            "latestTag": latest_tag,
            "latestDate": latest_date,
            "latestUrl": latest_url,
            "hasUpdate": newer,
        }

    # Preserve any unvisited entries if we hit rate limit partway
    for fid, val in prev_updates.items():
        if fid not in out_fw:
            out_fw[fid] = val

    updates_doc = {
        "updated": today,
        "generatedAt": now_iso,
        "checkedRepos": checked_repos,
        "updatesAvailable": sum(1 for v in out_fw.values() if v.get("hasUpdate")),
        "firmwares": out_fw,
    }
    UPDATES_PATH.write_text(json.dumps(updates_doc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"Wrote updates.json: {len(out_fw)} tracked ({checked_repos} unique repos checked, {updates_doc['updatesAvailable']} upstream updates detected)")

    # 2. Fetch Live GitHub Pulse for SMK-37 community repos
    q = urllib.parse.quote("smk37 OR smk-37")
    pulse_raw, p_status = api_get(f"https://api.github.com/search/repositories?q={q}&sort=updated&order=desc&per_page=18")
    if pulse_raw and "items" in pulse_raw:
        seen = set()
        pulse_items = []
        for item in pulse_raw["items"]:
            fn = item.get("full_name") or ""
            if not fn or item.get("archived") or fn in seen:
                continue
            seen.add(fn)
            pulse_items.append({
                "full_name": fn,
                "html_url": item.get("html_url") or f"https://github.com/{fn}",
                "description": (item.get("description") or "")[:200],
                "stargazers_count": int(item.get("stargazers_count") or 0),
                "language": item.get("language") or "",
                "pushed_at": item.get("pushed_at") or item.get("updated_at") or "",
            })
            if len(pulse_items) >= 9:
                break
        pulse_doc = {
            "updated": today,
            "generatedAt": now_iso,
            "items": pulse_items,
        }
        PULSE_PATH.write_text(json.dumps(pulse_doc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"Wrote pulse.json: {len(pulse_items)} freshest SMK-37 GitHub repos")
    else:
        print(f"Skipping pulse.json refresh (GitHub search HTTP {p_status})")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
