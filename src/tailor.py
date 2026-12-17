"""Step 2: tailor one résumé per job with Claude (several jobs at once), then check it with Python.

Claude gets, in one prompt: the job description, your base résumé (LaTeX) for the group that found the job,
your other résumé if you have a second group, your notes and project bank, the tailoring rules
(prompts/resume_tailor_prompt.txt) and a "ruler" (how much room each line has on the page). It answers with
find -> replace EDITS only, never a whole file. Python applies the edits, compiles with tectonic, checks one
page and searches the PDF text for every keyword; problems go back to Claude for at most 2 more short rounds.

Before a job counts as 'tailored', Python re-checks everything itself:
  the preamble and header are byte-identical to one of your résumés; every employer / title / client / school /
  date line is copied from one of your résumés (and the entries all your résumés share are still there);
  no number in a bullet that none of your résumés or your project bank has; exactly 1 page.
It writes changes.diff (against the base résumé) and checks.json in the job folder for your review.
"""
import difflib
import hashlib
import json
import os
import re
import shutil
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor

import claude
import common

AGENT = os.path.join(common.ROOT, "prompts", "tailor-agent.md")
L = {"type": "array", "items": {"type": "string"}}
EDIT = {"type": "object", "required": ["find", "replace"],
        "properties": {"find": {"type": "string"}, "replace": {"type": "string"}}}
SCHEMA = {"type": "object", "required": ["edits", "keywords", "changes", "new_claims"],
          "properties": {"edits": {"type": "array", "items": EDIT}, "keywords": L, "dropped": L,
                         "keyword_table": {"type": "array", "items": {"type": "object", "required": ["keyword"],
                             "properties": {"keyword": {"type": "string"}, "kind": {"type": "string"},
                                            "route": {"type": "string"}, "where": {"type": "string"}}}},
                         "class_used": {"type": "string"}, "class_reason": {"type": "string"},
                         "use_other": {"type": "boolean"}, "use_other_reason": {"type": "string"},
                         "skip_job": {"type": "boolean"}, "skip_reason": {"type": "string"},
                         "changes": L, "borrowed": L, "new_claims": L, "needs_project": {"type": "string"}}}


def tool(cfg, name):
    """tectonic / pdftotext: config.json value, else found on PATH."""
    v = cfg.get(name) or name
    return shutil.which(v) or v


def apply_edits(text, edits):
    """Apply find→replace pairs in order; a find must occur exactly once. Returns (text, failures)."""
    failed = []
    for e in edits or []:
        f, r = e.get("find") or "", e.get("replace") or ""
        n = text.count(f) if f else 0
        if n == 1:
            text = text.replace(f, r)
        else:
            failed.append(f"find occurs {n} times: {f[:90]!r}")
    return text, failed


def _visible(s):
    """LaTeX source of one line -> the text it prints."""
    s = re.sub(r"\\href(WithoutArrow)?\{[^}]*\}\{([^}]*)\}", r"\2", s)
    s = s.replace("\\textbar{}", "|").replace("\\%", "%").replace("\\&", "&").replace("\\$", "$").replace("--", "–")
    s = re.sub(r"\\[a-zA-Z]+\*?", "", s).replace("{", "").replace("}", "")
    return re.sub(r"\s+", " ", s).strip()


def _quotes(s):
    return re.sub(r"\s+", " ", s.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')).strip()


def pdf_text(cfg, pdf):
    p = subprocess.run([tool(cfg, "pdftotext"), pdf, "-"], capture_output=True, text=True, timeout=60)
    return p.stdout


def ruler(cfg, tex, pdf):
    """For every bullet and skills row: how many printed lines it takes and how many characters can still be added
    before it wraps onto one more printed line (which can push a full page to 2). Measured on the compiled PDF."""
    bullet_full = int(cfg.get("bullet_line_chars") or 118)
    skill_full = int(cfg.get("skills_line_chars") or 93)
    plines = [_quotes(x).lstrip("• ").strip() for x in pdf_text(cfg, pdf).splitlines()]
    rows, at = [], 0
    for line in tex.splitlines():
        skill = re.match(r"\s*\\makebox\[[^]]*\]\[[^]]*\]\{\\textbf\{(.*?)\}\}\s*(.*)", line)
        if skill:
            items = _quotes(_visible(skill.group(2)))
            rows.append(f"- room {max(0, skill_full - len(items)):>3} | skills row, must stay 1 line | "
                        f"{_visible(skill.group(1))} {items[:60]}…")
            continue
        if "\\item" not in line:
            continue
        vis = _quotes(_visible(line.split("\\item", 1)[1]))
        key = vis[:25]
        i = next((j for j in range(at, len(plines)) if plines[j].startswith(key)), None)
        if i is None:
            continue
        j, got = i, len(plines[i])
        while got < len(vis) - 2 and j + 1 < len(plines):
            j += 1
            got += 1 + len(plines[j])
        at = j + 1
        rows.append(f"- room {max(0, bullet_full - len(plines[j])):>3} | {j - i + 1} printed line(s) | {vis[:70]}…")
    return "\n".join(rows)


def flat_pdf_text(cfg, pdf):
    return re.sub(r"\s+", " ", pdf_text(cfg, pdf)).lower().translate(common.LIG)


def coverage(cfg, pdf, keywords):
    """Exact-string test on the PDF text. Returns (found, missing)."""
    text = flat_pdf_text(cfg, pdf)
    found = [k for k in keywords or [] if re.sub(r"\s+", " ", k).lower().strip() in text]
    return found, [k for k in keywords or [] if k not in found]


# ---------- checks (pure functions on LaTeX text) ----------

def _split(tex):
    i = tex.find("\\begin{document}")
    return (tex[:i], tex[i:]) if i >= 0 else (tex, "")


def _norm(s):
    return re.sub(r"\s+", " ", s).strip()


def _header(body):
    m = re.search(r"\\begin\{header\}(.*?)\\end\{header\}", body, re.S)
    return _norm(m.group(1)) if m else None


def _entries(body):
    """Dates + first line of every entry (employer / title / school)."""
    return [_norm(a) + " | " + _norm(b) for a, b in
            re.findall(r"\\begin\{twocolentry\}\{\s*(.*?)\}\s*\n\s*(.+)", body)]


def _clients(body):
    return [_norm(c) for c in re.findall(r"\\client\{[^}]*\}\{[^}]*\}", body)]


def _anchors(body):
    return _entries(body) + _clients(body)


def _bullet_numbers(body):
    nums = set()
    for line in body.splitlines():
        if "\\item" in line:
            line = re.sub(r"\\href\{[^}]*\}", "", line)                 # links carry ids, not metrics
            nums.update(re.findall(r"\d+(?:\.\d+)?", line))
    return nums


def _skills(body):
    m = re.search(r"\\section\{SKILLS\}(.*?)\\section\{", body, re.S)
    items = []
    for line in (m.group(1) if m else "").splitlines():
        line = re.sub(r"\\makebox\[[^]]*\]\[[^]]*\]\{\\textbf\{[^}]*\}\}", "", line)
        line = re.sub(r"\\textbf\{([^}]*)\}", r"\1", line)
        if "begin{" in line or "end{" in line or "vspace" in line or not line.strip():
            continue
        depth, cur = 0, ""
        for ch in line:                                                  # split on commas outside (...)
            depth += ch == "("
            depth -= ch == ")"
            if ch == "," and depth == 0:
                items.append(cur.strip())
                cur = ""
            else:
                cur += ch
        items.append(cur.strip())
    return [i.replace("\\&", "&") for i in items if i]


def pages(cfg, tex, folder):
    """Compile with tectonic; returns (pages or None, error text)."""
    try:
        p = subprocess.run([tool(cfg, "tectonic"), tex, "--outdir", folder, "--keep-logs"], capture_output=True,
                           text=True, timeout=300)
    except FileNotFoundError:
        return None, "tectonic not found (install it: brew install tectonic)"
    log = os.path.join(folder, os.path.splitext(os.path.basename(tex))[0] + ".log")
    m = None
    if os.path.exists(log):
        with open(log, errors="replace") as fh:
            m = re.search(r"Output written on \S+ \((\d+) page", fh.read())
    if p.returncode != 0 or not m:
        return None, (p.stderr or p.stdout)[-800:]
    return int(m.group(1)), ""


def check(cfg, bases, new_tex, folder, extra=""):
    """bases: your résumés (.tex text). The preamble must equal one of them, byte for byte.
    Returns {"ok", "problems", "warnings", "added_skills", "pages"}."""
    problems, warnings = [], []
    npre, nbody = _split(new_tex)
    bodies = [_split(b)[1] for b in bases]
    if not nbody:
        problems.append("no \\begin{document}")
    if npre not in [_split(b)[0] for b in bases]:
        problems.append("preamble changed (template must stay byte-identical)")
    if _header(nbody) not in [_header(b) for b in bodies]:
        problems.append("header (name / contact / links) changed")
    known = {a for b in bodies for a in _anchors(b)}
    unknown = [a for a in _anchors(nbody) if a not in known]
    if unknown:
        problems.append("employer / title / client / school / date lines not in your résumés: " + "; ".join(unknown[:4]))
    core = set.intersection(*[set(_entries(b)) for b in bodies])           # entries all your résumés have
    lost = [a for a in core if a not in _entries(nbody)]
    if lost:
        problems.append("missing entries: " + "; ".join(lost[:4]))
    allnums = set().union(*[_bullet_numbers(b) for b in bodies]) | _bullet_numbers(extra)   # + project-bank numbers
    new_nums = _bullet_numbers(nbody) - allnums
    if new_nums:
        problems.append("new numbers in bullets: " + ", ".join(sorted(new_nums)))
    low = " ".join(bases).lower()
    added = [s for s in _skills(nbody) if s.lower() not in low]
    n_pages, err = pages(cfg, os.path.join(folder, "resume.tex"), folder)
    if n_pages is None:
        problems.append("does not compile: " + err)
    elif n_pages != 1:
        problems.append(f"{n_pages} pages (must be 1)")
    return {"ok": not problems, "problems": problems, "warnings": warnings, "added_skills": added,
            "pages": n_pages}


# ---------- the agent ----------

def allowed_out(res):
    """Keywords the AI may leave out (lower-case): `dropped` phrases, and keyword_table rows it marked left out as
    not true (business), a credential you don't hold, or not a keyword at all (company / team name, requirement)."""
    out = {re.split(r"\s+[—–-]\s+", d)[0].strip().lower() for d in res.get("dropped") or []}
    for r in res.get("keyword_table") or []:
        w = (r.get("where") or "").lower()
        if (r.get("route") or "").lower() == "left out" and (
                "not true" in w or "not a keyword" in w or "credential" in w or (r.get("kind") or "") == "D"):
            out.add((r.get("keyword") or "").lower())
    return out


def _read(path):
    path = common.rel(path) if path else ""
    return open(path).read() if path and os.path.exists(path) else ""


def mock_answer(base_tex):
    """The fake Claude of `--mock` runs: no edits; keywords = a few words the résumé already has."""
    pool = ["Python", "SQL", "machine learning", "Airflow", "dashboards", "Docker", "AWS"]
    kws = [k for k in pool if k.lower() in base_tex.lower()][:4]
    return lambda prompt: {"edits": [], "keywords": kws, "class_used": "A", "class_reason": "mock run",
                           "changes": [], "new_claims": [], "dropped": [],
                           "keyword_table": [{"keyword": k, "kind": "A", "route": "already there", "where": "skills"}
                                             for k in kws]}


def tailor_one(cfg, store, job, log=print):
    """Returns (job id, ok). On a Claude usage limit the job goes back to 'ready' with the reason
    'claude limit until <epoch>: …' (the loop reads it and pauses tailoring)."""
    groups = common.groups(cfg)
    folder = common.job_dir(job["id"])
    tex_path = os.path.join(folder, "resume.tex")
    for stale in ("resume.pdf", "resume.log", "changes.diff", "checks.json"):
        if os.path.exists(os.path.join(folder, stale)):
            os.remove(os.path.join(folder, stale))
    tex = {k: common.rel(g["resume"]) for k, g in groups.items()}
    missing_files = [p for p in tex.values() if not os.path.exists(p)]
    if missing_files:
        store.set(job["id"], "tailor_failed", f"résumé file not found: {missing_files[0]}")
        return job["id"], False
    bases = {k: open(p).read() for k, p in tex.items()}
    keys = list(tex)
    router = job["grp"] if job["grp"] in tex else keys[0]      # the group whose title search found the job
    other = next((k for k in keys if k != router), None)
    name = lambda k: f"{groups[k].get('label') or k} (group {k})"     # noqa: E731
    block = lambda s, lang="": f"\n```{lang}\n{s}\n```\n"     # noqa: E731
    raw = _read(cfg.get("experience_notes"))
    real = [x for x in raw.splitlines() if x.strip() and not x.lstrip().startswith(("#", ">"))]
    notes = block(raw) if real else "(none)"
    bank = _read(cfg.get("project_bank"))
    ident = common.identity(cfg)
    v = {"candidate_name": ident.get("name") or "the candidate", "job_title": job["title"] or "",
         "company": job["company"] or "",
         "target_roles": cfg.get("target_roles") or "the kinds of roles listed in my search titles"}

    def build_prompt(base, other):
        # everything goes INTO the prompt: the model opens no files and runs no tools (one call, no round trips)
        fill = {"jd": block(open(os.path.join(folder, "jd.txt")).read()), "jd_class": name(base),
                "resume_tex": block(bases[base], "latex"),
                "other_name": name(other) if other else "(none)",
                "other_resume_tex": block(bases[other], "latex") if other else
                "(I have only one résumé: skip step 0 and the BORROW route.)",
                "experience_notes": notes, "project_bank": block(bank) if bank.strip() else "(none yet)",
                "domains": ident.get("domains_worked_in") or "(see my résumé)"}
        rules = re.sub(r"\{\{\s*(\w+)\s*\}\}", lambda m: fill.get(m.group(1), m.group(0)), _read(cfg["tailor_rules"]))
        agent = re.sub(r"\{\{\s*(\w+)\s*\}\}", lambda m: v[m.group(1)] if m.group(1) in v else m.group(0),
                       open(AGENT).read())
        return agent.replace("{{owner_rules}}", rules)

    def start_from(base):
        with open(tex_path, "w") as f:                  # the base résumé, compiled once, is what the ruler measures
            f.write(bases[base])
        pages(cfg, tex_path, folder)
        return bases[base]

    prompt = build_prompt(router, other)
    text, res, problems, runs, switched = start_from(router), {}, [], [], False
    pdf = os.path.join(folder, "resume.pdf")
    rnd = 0
    while rnd < cfg.get("tailor_rounds", 3):
        rnd += 1
        ruled = prompt.replace("{{ruler}}", ruler(cfg, text, pdf) if os.path.exists(pdf) else "(none)")
        ask = ruled if rnd == 1 else ruled + (
            f"\n\n=============================== ROUND {rnd}: FIX THESE ===============================\n"
            "Your earlier edits were applied. Problems found by the pipeline:\n- " + "\n- ".join(problems) +
            "\n\nThe ruler above is measured on THIS current version. The résumé as it stands now "
            "(your `find` snippets must come from THIS text):" + block(text, "latex") +
            "Return only the further edits needed (same JSON fields; `keywords` = the full list again).")
        r = claude.run(cfg, ask, SCHEMA, cwd=folder, log_name=f"{job['id'][:8]}-tailor-r{rnd}",
                       mock_answer=mock_answer(bases[router]))
        runs.append({k: r.get(k) for k in ("ok", "seconds", "cost_usd", "error", "log", "model")})
        if r.get("limit"):                                            # the loop pauses tailoring until the reset
            until = r.get("reset_at") or (time.time() + 3600)
            store.set(job["id"], "ready", f"claude limit until {int(until)}: {r.get('error')}"[:500])
            log(f"  Claude usage limit; back in the queue: {job['title']} at {job['company']}")
            return job["id"], False
        if not r.get("ok") or not isinstance(r.get("result"), dict):
            problems = [f"agent call failed: {(r.get('error') or '')[:200]}"]
            break
        out = r["result"]
        if rnd == 1 and out.get("skip_job"):                          # not a role for you: no résumé, no apply
            store.set(job["id"], "skipped", f"AI: {out.get('skip_reason') or 'not a target role'}"[:500],
                      detail={"prompt": common.prompt_version(cfg), "rounds": runs, "agent": out})
            log(f"  SKIP {job['title']} at {job['company']}: {out.get('skip_reason')}")
            return job["id"], False
        if rnd == 1 and other and out.get("use_other") and not switched:   # step 0: the other résumé fits better
            switched, (router, other) = True, (other, router)
            res = {"switched": f"started from the other résumé: {out.get('use_other_reason') or ''}"}
            prompt, text, rnd = build_prompt(router, other), start_from(router), 0
            continue
        res = {**res, **{k: x for k, x in out.items() if k != "edits"}}
        text, failed = apply_edits(text, out.get("edits"))
        with open(tex_path, "w") as f:
            f.write(text)
        n_pages, err = pages(cfg, tex_path, folder)
        problems = list(failed)
        if n_pages is None:
            problems.append("does not compile: " + err[-300:])
        elif n_pages != 1:
            problems.append(f"{n_pages} pages: shorten the least relevant bullets until it fits on exactly 1 page")
        if n_pages is not None:
            found, missing = coverage(cfg, pdf, res.get("keywords"))
            res["coverage"] = f"{len(found)}/{len(found) + len(missing)} keywords found in the PDF text"
            res["found"], res["missing"] = found, missing
            ok_out = allowed_out(res)
            missing = [k for k in missing if k.lower() not in ok_out]
            ptxt = flat_pdf_text(cfg, pdf)
            for g in common.gaps(res, ptxt):         # also every technical / true business row left out in the table
                if g["must"] and g["keyword"] not in missing and g["keyword"].lower() not in ok_out:
                    missing.append(g["keyword"])
            if missing:
                problems.append("keywords not found as exact strings in the PDF text: " + "; ".join(missing)
                                + ". Put EVERY one in now, word for word, exactly as written here: return at least one "
                                  "edit per keyword (weave it into a line that is not full, swap a word, or replace the "
                                  "weakest line with no keyword). Only a credential I don't hold or a business phrase my "
                                  "work contradicts may stay out, and anything that is not a keyword at all (a company, "
                                  "team or office name, a requirement): say which in `dropped` as "
                                  "\"phrase — not true: …\" or \"phrase — not a keyword: …\". Never force such a word in.")
        if not problems:
            break
    detail = {"prompt": common.prompt_version(cfg),
              "prompt_sha": hashlib.sha256(_read(cfg["tailor_rules"]).encode()).hexdigest()[:8],
              "rounds": runs, "seconds": sum(x.get("seconds") or 0 for x in runs), "agent": res,
              "open_problems": problems}
    if not runs or not runs[0].get("ok"):
        store.set(job["id"], "tailor_failed", "; ".join(problems)[:500], detail=detail)
        log(f"  BAD {job['title']} at {job['company']}  ->  {'; '.join(problems)[:160]}")
        return job["id"], False
    detail["base"] = tex[router]
    with open(os.path.join(folder, "base.tex"), "w") as f:      # the base résumé exactly as used for THIS job
        f.write(bases[router])
    c = check(cfg, list(bases.values()), text, folder, extra=bank)
    c["warnings"] += [p for p in problems if not p.startswith(("does not compile", "2 pages", "3 pages"))]
    with open(os.path.join(folder, "changes.diff"), "w") as f:
        f.writelines(difflib.unified_diff(bases[router].splitlines(True), text.splitlines(True),
                                          "base/" + os.path.basename(tex[router]), "tailored/resume.tex"))
    with open(os.path.join(folder, "checks.json"), "w") as f:
        json.dump({**c, "agent": res}, f, indent=2, ensure_ascii=False)
    detail.update(checks=c)
    missed = [k for k in res.get("missing") or [] if k.lower() not in allowed_out(res)]
    if c["pages"]:
        ptxt = flat_pdf_text(cfg, pdf)
        for g in common.gaps(res, ptxt):
            if g["must"] and g["keyword"] not in missed and g["keyword"].lower() not in allowed_out(res):
                missed.append(g["keyword"])
    need = (res.get("needs_project") or "").strip().strip("\"'` ").strip()
    if c["ok"] and need and need.lower() not in ("none", "n/a", "na", "-", "null"):   # no bank project covers it
        store.set(job["id"], "held", ("needs a project: " + need)[:500], detail=detail)
        log(f"  HOLD {job['title']} at {job['company']}: needs a project")
        return job["id"], False
    if c["ok"] and missed and cfg.get("hold_on_missed_keywords", True):
        store.set(job["id"], "held", ("missed keywords: " + "; ".join(missed))[:500], detail=detail)
        log(f"  HOLD {job['title']} at {job['company']}: missed {missed}")
        return job["id"], False
    store.set(job["id"], "tailored" if c["ok"] else "tailor_failed",
              None if c["ok"] else "; ".join(c["problems"])[:500], detail=detail)
    log(f"  {'OK ' if c['ok'] else 'BAD'} {job['title']} at {job['company']}"
        + ("" if c["ok"] else f"  ->  {'; '.join(c['problems'])[:200]}"))
    return job["id"], c["ok"]


def run(cfg, store, n=None, parallel=None, job_ids=None, log=print):
    jobs = [store.get(j) for j in job_ids] if job_ids else store.jobs("ready", limit=n or cfg["batch"])
    if not jobs:
        log("No jobs waiting to be tailored (run `find` first).")
        return []
    log(f"Tailoring {len(jobs)} résumé(s), {parallel or cfg['parallel']} at a time ...")
    for j in jobs:
        store.set(j["id"], "tailoring")
        store.event("picked", f"{j['title']} at {j['company']}", j["id"], "one-off", {"prompt": common.prompt_version(cfg)})
    with ThreadPoolExecutor(max_workers=parallel or cfg["parallel"]) as ex:
        return list(ex.map(lambda j: tailor_one(cfg, store, j, log), jobs))
