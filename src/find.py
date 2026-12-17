"""Step 1: get jobs from Tsenta (newest first) and save each one's full description.

One Tsenta title search per title in config.json `groups` (Tsenta matches titles by meaning), with your
`filters`. Starts at the newest date window (24h); only when fewer than `want` jobs are waiting to be tailored
does it look further back (7d, 14d, 30d). Jobs Tsenta cannot apply to (isSupportedAts false) are not kept.
Known jobs are never added twice.
"""
import html
import json
import os
import re

import common


def html_to_text(s):
    s = re.sub(r"(?i)<\s*li[^>]*>", "\n- ", s or "")
    s = re.sub(r"(?i)<\s*(br|/p|/h\d|/ul|/ol|/div)[^>]*>", "\n", s)
    s = html.unescape(re.sub(r"<[^>]+>", "", s))
    s = re.sub(r"[ \t\u00a0]+", " ", s)
    return re.sub(r"\n\s*\n+", "\n\n", s).strip()


def skip_reason(cfg, title):
    """config.json `skip_titles`: regexes on the job title; a match is saved as 'skipped', never tailored.
    A pattern written all in capitals inside \\b...\\b (like \\bIT\\b) is case-sensitive; the rest ignore case."""
    for rx in cfg.get("skip_titles") or []:
        flags = 0 if re.fullmatch(r"\\b[A-Z]+\\b", rx) else re.I
        if re.search(rx, title or "", flags):
            return f"title rule: {rx}"
    return None


def held(cfg, company):
    """config.json `hold_companies`: companies you want to apply to yourself. Never tailored or applied."""
    words = cfg.get("hold_companies") or []
    return bool(words) and bool(re.search(r"\b(" + "|".join(map(re.escape, words)) + r")\b", company or "", re.I))


def search(client, store, cfg, window, log=print):
    """One title search per keyword (joined 'a|b' searches drift into unrelated jobs). A job found by several
    keywords is kept once: the store refuses an id it already has."""
    added = total = 0
    base = {k: v for k, v in cfg["filters"].items() if not k.startswith("_")}
    for grp, g in common.groups(cfg).items():
        for title in g["titles"]:
            seen = new = 0
            for page in range(1, cfg.get("max_pages_per_search", 5) + 1):
                r = client.call("get-job-recommendations", {**base, "search": title, "searchScope": "title",
                                                            "datePosted": window, "limit": 50, "page": page})
                jobs = r.get("jobs") or []
                seen += len(jobs)
                for j in jobs:
                    if j.get("isSupportedAts") and store.add(j, grp, window):
                        new += 1
                        why = skip_reason(cfg, j.get("title"))
                        if held(cfg, j.get("companyName")):
                            store.set(j["id"], "held", "on your hold_companies list: apply yourself")
                        elif why:
                            store.set(j["id"], "skipped", why)
                if not r.get("hasMore"):
                    break
            added += new
            total += seen
            log(f"  {window} {grp} {title!r}: {seen} jobs, {new} new")
    return total, added


def describe(client, store, log=print):
    """Save job.json + jd.txt for every job still 'new'; it becomes 'ready'."""
    for j in store.jobs("new"):
        try:
            d = client.call("get-job-details", {"jobId": j["id"]})
        except Exception as e:                                   # noqa: BLE001 — keep going, retry next run
            log(f"  description failed for {j['title']} at {j['company']}: {e}")
            continue
        text = html_to_text(d.get("description"))
        if len(text) < 200:
            store.set(j["id"], "blocked", "job description missing or too short")
            continue
        folder = common.job_dir(j["id"])
        with open(os.path.join(folder, "job.json"), "w") as f:
            json.dump(d, f, indent=2, ensure_ascii=False)
        with open(os.path.join(folder, "jd.txt"), "w") as f:
            f.write(f"{d.get('title')} at {d.get('companyName')}\n{d.get('url')}\n"
                    f"Locations: {'; '.join(d.get('locations') or [])}\n\n{text}\n")
        store.set(j["id"], "ready")


def run(client, store, cfg, want=None, log=print):
    """Returns {"windows", "seen", "new", "ready"}."""
    want = want or cfg["batch"]
    stats = {"windows": [], "seen": 0, "new": 0}
    for window in cfg["date_windows"]:
        log(f"Searching jobs posted in the last {window} ...")
        seen, new = search(client, store, cfg, window, log)
        stats["windows"].append(window)
        stats["seen"] += seen
        stats["new"] += new
        describe(client, store, log)
        waiting = len(store.jobs("ready"))
        if waiting >= want:
            break
        log(f"  only {waiting} job(s) waiting, wanted {want}: looking further back")
    stats["ready"] = len(store.jobs("ready"))
    return stats
