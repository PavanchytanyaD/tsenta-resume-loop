"""tsenta-resume-loop: find jobs on Tsenta -> Claude tailors your résumé per job -> Tsenta applies with that PDF.

  .venv/bin/python run.py init                                  # questions -> config.json (your job requirements)
  .venv/bin/python run.py doctor                                # is everything in place?
  .venv/bin/python run.py login-start --email you@example.com   # Tsenta emails a 6-digit code
  .venv/bin/python run.py login-verify --code 123456            # once; lasts 30 days from last use
  .venv/bin/python run.py check                                 # Tsenta login, balance, profile readiness
  .venv/bin/python run.py find [--want 5]                       # 24h first, then further back
  .venv/bin/python run.py tailor [--n 5] [--parallel 2] [--job ID ...]
  .venv/bin/python run.py list [--status tailored]
  .venv/bin/python run.py show ID                               # one job: files, checks, changes
  .venv/bin/python run.py approve ID ... | skip ID ...          # ids: the first 8 characters are enough
  .venv/bin/python run.py apply [--n 1] [--job ID ...]          # only with apply.submit true
  .venv/bin/python run.py status                                # outcome of sent applications
  .venv/bin/python run.py loop [--once] [--max-jobs N]          # search -> tailor -> apply, until stopped
  .venv/bin/python run.py events [--n 30]                       # what the loop did
  .venv/bin/python run.py profile --refresh                     # re-read your Tsenta form profile

  --mock   (before the command) fake Tsenta + fake Claude, data in data-mock/: try everything for free
  --mock --real-claude   fake Tsenta jobs, but Claude really tailors (tests your Claude connection)
  .venv/bin/python run.py reset-mock                            # start mock runs from scratch
"""
import argparse
import json
import os
import shutil
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(ROOT, "src"))
import common  # noqa: E402


def show_jobs(store, status=None):
    rows = store.jobs(status)
    for j in rows:
        print(f"{j['id'][:8]}  {j['status']:<14} {j['grp'] or '':<4} {(j['date_posted'] or '')[:10]}  "
              f"{(j['title'] or '')[:45]:<45} {(j['company'] or '')[:28]:<28} {j['reason'] or ''}"[:220])
    print(f"\n{len(rows)} job(s). By status: {json.dumps(store.counts())}")


def ask(q, default=""):
    a = input(f"{q}{f' [{default}]' if default else ''}: ").strip()
    return a or default


def init(cfg_path):
    """A few questions -> config.json. Run it again any time; Claude Code can also just edit config.json."""
    src = cfg_path if os.path.exists(cfg_path) else os.path.join(ROOT, "config.example.json")
    cfg = json.load(open(src))
    print("Your job requirements (Enter keeps the value in brackets).\n")
    g = common.groups(cfg)
    first = next(iter(g))
    titles = ask("Job titles to search, comma separated (one Tsenta search each)", ", ".join(g[first]["titles"]))
    cfg["groups"] = {"_note": cfg["groups"].get("_note", ""),
                     "A": {**g[first], "titles": [t.strip() for t in titles.split(",") if t.strip()]}}
    f = cfg["filters"]
    locs = ask("Locations (country:US, state:CA, city:Austin; comma separated)", ", ".join(f.get("locations") or []))
    f["locations"] = [x.strip() for x in locs.split(",") if x.strip()]
    lv = ask("Levels (INTERNSHIP, ENTRY_LEVEL, MID_LEVEL, EXPERIENCED)", ", ".join(f.get("jobTypes") or []))
    f["jobTypes"] = [x.strip().upper() for x in lv.split(",") if x.strip()]
    sp = ask("Do you need visa sponsorship? (y/n)", "y" if f.get("needsSponsorship") else "n")
    f["needsSponsorship"] = sp.lower().startswith("y")
    wt = ask("Workplace (REMOTE, HYBRID, ONSITE; empty = any)", ", ".join(f.get("workplaceTypes") or []))
    if wt:
        f["workplaceTypes"] = [x.strip().upper() for x in wt.split(",") if x.strip()]
    else:
        f.pop("workplaceTypes", None)
    dw = ask("Date windows, newest first (6h, 24h, 7d, 14d, 30d)", ", ".join(cfg["date_windows"]))
    cfg["date_windows"] = [x.strip() for x in dw.split(",") if x.strip()]
    cfg["target_roles"] = ask("In one line, which roles are for you (the AI skips the rest)", cfg.get("target_roles", ""))
    with open(cfg_path, "w") as fh:
        json.dump(cfg, fh, indent=2, ensure_ascii=False)
    print(f"\nSaved {cfg_path}. apply.submit is {cfg['apply']['submit']}: nothing is sent until you set it to true.")


def doctor(cfg):
    import claude
    import tailor
    ok = True

    def line(good, what, fix=""):
        nonlocal ok
        ok &= bool(good)
        print(f"  {'OK ' if good else 'NO '} {what}" + ("" if good else f"  ->  {fix}"))

    print("Tools:")
    line(claude.binary(cfg), "Claude Code (`claude`)", "install Claude Code, then run `claude` once and sign in")
    line(shutil.which(tailor.tool(cfg, "tectonic")), "tectonic (compiles the résumé)", "brew install tectonic")
    line(shutil.which(tailor.tool(cfg, "pdftotext")), "pdftotext (reads the PDF)", "brew install poppler")
    print("Your data (profile/):")
    pd = common.profile_dir(cfg)
    line(os.path.isdir(pd), f"{os.path.relpath(pd, ROOT)}/ exists", "./setup.sh copies profile.example/ to profile/")
    for k, grp in common.groups(cfg).items():
        line(os.path.exists(common.rel(grp["resume"])), f"résumé for group {k}: {grp['resume']}", "put your .tex there")
    ident = common.identity(cfg)
    line(ident.get("name") and ident.get("name") != "Alex Example", "profile.json has your name",
         "edit profile/profile.json")
    tex = next((common.rel(g["resume"]) for g in common.groups(cfg).values()), "")
    line(os.path.exists(tex) and "Alex Example" not in open(tex).read(), "résumé is yours (not the example)",
         "replace profile/resume.tex with your own résumé in the same template")
    line(os.path.exists(common.rel(cfg["tailor_rules"])), f"tailoring rules: {cfg['tailor_rules']}", "restore the file")
    print("Tsenta:")
    sec = {}
    try:
        sec = json.load(open(common.pfile(cfg, "secrets.json")))
    except (FileNotFoundError, ValueError):
        pass
    line((sec.get("tsenta") or {}).get("refresh_token"), "logged in (profile/secrets.json)",
         "run.py login-start --email <your Tsenta email>")
    print(f"Apply switches: submit={cfg['apply']['submit']} review={cfg['apply'].get('review', True)}")
    print("\nAll set." if ok else "\nFix the NO lines, then run doctor again. (`run.py --mock loop --once` works anyway.)")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", default=os.path.join(ROOT, "config.json"))
    ap.add_argument("--mock", action="store_true", help="fake Tsenta + fake Claude; data in data-mock/")
    ap.add_argument("--real-claude", action="store_true", help="with --mock: fake Tsenta but REAL Claude (uses your plan)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init")
    sub.add_parser("doctor")
    sub.add_parser("init-db")
    sub.add_parser("reset-mock", help="delete data-mock/ (mock runs only) to start a mock run from scratch")
    s = sub.add_parser("login-start"); s.add_argument("--email", required=True)
    s = sub.add_parser("login-verify"); s.add_argument("--code", required=True)
    sub.add_parser("check")
    s = sub.add_parser("find"); s.add_argument("--want", type=int)
    s = sub.add_parser("tailor"); s.add_argument("--n", type=int); s.add_argument("--parallel", type=int)
    s.add_argument("--job", nargs="*")
    s = sub.add_parser("list"); s.add_argument("--status")
    s = sub.add_parser("show"); s.add_argument("id")
    for name in ("approve", "skip"):
        s = sub.add_parser(name); s.add_argument("ids", nargs="+")
    s = sub.add_parser("apply"); s.add_argument("--n", type=int, default=1); s.add_argument("--job", nargs="*")
    sub.add_parser("status")
    s = sub.add_parser("profile"); s.add_argument("--refresh", action="store_true")
    s = sub.add_parser("loop"); s.add_argument("--once", action="store_true"); s.add_argument("--max-jobs", type=int)
    s = sub.add_parser("events"); s.add_argument("--n", type=int, default=30)
    a = ap.parse_args()

    common.use(a.config, a.mock, a.real_claude)
    if a.cmd == "init":
        return init(a.config)
    cfg = common.settings()
    if a.cmd == "doctor":
        return doctor(cfg)
    if a.cmd == "reset-mock":
        shutil.rmtree(os.path.join(ROOT, "data-mock"), ignore_errors=True)
        print("data-mock/ removed. Next: run.py --mock loop --once")
        return
    if a.cmd == "init-db":
        st = common.Store()
        print(f"Job store ready: {os.path.relpath(st.path, ROOT)} ({json.dumps(st.counts())})")
        return

    import apply as apply_step
    import client as tclient
    import find as find_step
    import tailor as tailor_step

    signup_file = os.path.join(common.home(), ".signup.json")
    if a.cmd == "login-start":
        r = tclient.login_start(cfg["api"], a.email, cfg.get("agent_name") or "tsenta-resume-loop")
        json.dump({"signup_id": r["signup_id"]}, open(signup_file, "w"))
        print(f"Code sent to {r['sent_to']} (valid {r['expires_in'] // 60} min). Next: run.py login-verify --code <code>")
        return
    if a.cmd == "login-verify":
        r = tclient.login_verify(cfg, cfg["api"], json.load(open(signup_file))["signup_id"], a.code)
        os.remove(signup_file)
        print(f"Logged in to Tsenta ({r.get('account')} account). Tokens saved in profile/secrets.json.")
        return
    if a.cmd == "loop":
        import loop
        return loop.Loop(cfg, once=a.once, max_jobs=a.max_jobs).run()

    store = common.Store()
    if a.cmd == "events":
        for e in reversed(store.events(a.n)):
            print(f"{e['ts']}  {e['kind']:<13} {(e['worker'] or ''):<4} {(e['job_id'] or '')[:8]:<8}  {e['message']}"[:220])
        return
    if a.cmd == "list":
        return show_jobs(store, a.status)
    if a.cmd == "show":
        j = store.get(a.id)
        folder = common.job_dir(j["id"])
        print(json.dumps({k: v for k, v in j.items() if k != "detail"}, indent=2, ensure_ascii=False))
        print(f"\nFolder: {os.path.relpath(folder, ROOT)}/  ->  {', '.join(sorted(os.listdir(folder)))}")
        d = json.loads(j["detail"] or "{}")
        ag = d.get("agent") or {}
        for k in ("coverage", "changes", "new_claims", "dropped"):
            if ag.get(k):
                print(f"\n{k}:", json.dumps(ag[k], indent=2, ensure_ascii=False))
        if (d.get("checks") or {}).get("problems"):
            print("\nproblems:", json.dumps(d["checks"]["problems"], indent=2, ensure_ascii=False))
        return
    if a.cmd in ("approve", "skip"):
        for i in a.ids:
            j = store.get(i)
            if a.cmd == "approve" and j["status"] != "tailored":
                print(f"{i}: is {j['status']}, only a tailored job can be approved")
                continue
            store.set(j["id"], "approved" if a.cmd == "approve" else "skipped", "by you")
            print(f"{j['id'][:8]} {a.cmd}d: {j['title']} at {j['company']}")
        return
    if a.cmd == "tailor":
        tailor_step.run(cfg, store, a.n, a.parallel, a.job)
        return show_jobs(store, ["tailored", "tailor_failed", "held", "skipped"])

    cl = tclient.make(cfg)
    if a.cmd == "check":
        print("balance:", json.dumps(cl.call("get-application-balance").get("total")), "applications left")
        st = cl.call("get-profile-status")
        print("Tsenta profile ready:", not st.get("missingForApplication"), "| missing:", st.get("missingForApplication"))
        print("Tsenta preferences:", json.dumps(st.get("applyPreferences")))
        print("apply.submit in config.json:", cfg["apply"]["submit"])
    elif a.cmd == "find":
        find_step.run(cl, store, cfg, a.want)
        show_jobs(store, "ready")
    elif a.cmd == "apply":
        apply_step.run(cl, store, cfg, a.n, a.job)
        show_jobs(store, ["sent", "blocked", "apply_failed"])
    elif a.cmd == "status":
        apply_step.status(cl, store)
    elif a.cmd == "profile":
        prof = apply_step.tsenta_profile(cl, cfg, a.refresh)
        pi = prof.get("personalInformation") or {}
        print(f"Form profile: {pi.get('firstName')} {pi.get('lastName')} <{pi.get('email')}>; "
              f"{len(prof.get('workExperience') or [])} jobs; work authorization {json.dumps(prof.get('workAuthorization'))}")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(130)
    except Exception as e:                          # noqa: BLE001 — Tsenta / network / file errors: one clear line
        if type(e).__name__ in ("TsentaError", "KeyError", "FileNotFoundError", "ConnectionError"):
            sys.exit(f"error: {e}")
        raise
