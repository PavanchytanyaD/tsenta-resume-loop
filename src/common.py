"""Shared bits: settings, paths, the job store (one SQLite file) and the job folders.

Everything lives inside this repo folder:
  config.json            your settings (made from config.example.json by setup.sh)
  profile/               YOUR data: résumé .tex, profile.json, notes, project bank, secrets.json (git-ignored)
  data/tsenta.db         the job store            data/jobs/<job id>/  one folder per job
  data-mock/             the same, for `--mock` runs (fake Tsenta + fake Claude), so tests never touch data/
  (TSENTA_LOOP_DATA=<folder> puts the store elsewhere; the tests use it)

Job status flow:
  new -> ready (description saved) -> tailoring -> tailored | tailor_failed | held | skipped
  tailored -> approved (you, `run.py approve`) -> applying -> sent (Tsenta took it)
  sent -> waiting_review (approve it on Tsenta) -> applied | apply_failed
  blocked = Tsenta refused or needs you; error = a bug on that one job (the loop carries on)
"""
import json
import os
import re
import sqlite3
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)

_STATE = {"config": os.path.join(ROOT, "config.json"), "mock": False, "real_claude": False}


def use(config_path=None, mock=False, real_claude=False):
    """Called once by run.py: which config file, whether this is a mock run (fake Tsenta, and fake Claude unless
    real_claude)."""
    if config_path:
        _STATE["config"] = os.path.abspath(config_path)
    _STATE["mock"] = bool(mock)
    _STATE["real_claude"] = bool(real_claude)


def is_mock():
    return _STATE["mock"]


def fake_claude():
    return _STATE["mock"] and not _STATE["real_claude"]


def settings():
    """config.json, read fresh each time (the loop picks up your edits without a restart)."""
    path = _STATE["config"]
    if not os.path.exists(path):
        raise SystemExit(f"{path} not found: run ./setup.sh first (it copies config.example.json to config.json).")
    with open(path) as f:
        return json.load(f)


def rel(path):
    """A path from config.json: relative paths are relative to the repo folder."""
    return path if os.path.isabs(path) else os.path.join(ROOT, path)


def profile_dir(cfg):
    d = rel(cfg.get("profile_dir") or "profile")
    if not os.path.isdir(d) and is_mock():
        d = os.path.join(ROOT, "profile.example")        # a mock run works even before you fill in profile/
    return d


def pfile(cfg, *parts):
    return os.path.join(profile_dir(cfg), *parts)


def identity(cfg):
    try:
        with open(pfile(cfg, "profile.json")) as f:
            return json.load(f)
    except FileNotFoundError:
        return {}


def prompt_version(cfg):
    """Short label of the tailoring prompt in use: "v5" from resume_tailor_prompt_v5.txt, else its file name."""
    m = re.search(r"_v(\d+)", os.path.basename(cfg["tailor_rules"]))
    return f"v{m.group(1)}" if m else os.path.splitext(os.path.basename(cfg["tailor_rules"]))[0]


def groups(cfg):
    return {k: v for k, v in cfg["groups"].items() if not k.startswith("_")}


def home(cfg=None):
    d = os.environ.get("TSENTA_LOOP_DATA") or os.path.join(ROOT, "data-mock" if is_mock() else "data")
    os.makedirs(os.path.join(d, "jobs"), exist_ok=True)
    os.makedirs(os.path.join(d, "logs"), exist_ok=True)
    return d


def job_dir(job_id):
    d = os.path.join(home(), "jobs", job_id)
    os.makedirs(d, exist_ok=True)
    return d


SCHEMA = """
create table if not exists jobs (
  id text primary key, grp text, title text, company text, url text, location text,
  date_posted text, match_score integer, found_window text, found_at text,
  status text, reason text, application_id text, updated_at text, detail text
)"""

EVENTS = """
create table if not exists events (
  id integer primary key autoincrement, ts text, kind text, job_id text, worker text, message text, data text
)"""


def now():
    return time.strftime("%Y-%m-%d %H:%M:%S")


class Store:
    def __init__(self):
        self.path = os.path.join(home(), "tsenta.db")
        with self._db() as db:
            try:                       # WAL: readers never block the loop's writes
                db.execute("pragma journal_mode=wal")
            except sqlite3.OperationalError:
                pass
            db.execute(SCHEMA)
            db.execute(EVENTS)

    def _db(self):
        db = sqlite3.connect(self.path, timeout=30)
        db.row_factory = sqlite3.Row
        return db

    def event(self, kind, message="", job_id=None, worker=None, data=None):
        with self._db() as db:
            db.execute("insert into events (ts, kind, job_id, worker, message, data) values (?,?,?,?,?,?)",
                       (now(), kind, job_id, worker, message,
                        json.dumps(data, ensure_ascii=False) if data is not None else None))

    def events(self, limit=50):
        with self._db() as db:
            return [dict(r) for r in db.execute("select * from events order by id desc limit ?", (limit,))]

    def claim(self, status, to, order="match_score desc, date_posted desc"):
        """Atomically move ONE job from `status` to `to`; returns it or None. Safe across threads and processes."""
        db = self._db()
        try:
            db.execute("begin immediate")
            r = db.execute(f"select * from jobs where status=? order by {order} limit 1", (status,)).fetchone()
            if r:
                db.execute("update jobs set status=?, updated_at=? where id=?", (to, now(), r["id"]))
            db.commit()
            return dict(r) if r else None
        finally:
            db.close()

    def claim_id(self, job_id, status, to):
        """Atomically move THIS job from `status` to `to`; True only for the one caller that got it."""
        db = self._db()
        try:
            db.execute("begin immediate")
            n = db.execute("update jobs set status=?, updated_at=? where id=? and status=?",
                           (to, now(), job_id, status)).rowcount
            db.commit()
            return n == 1
        finally:
            db.close()

    def add(self, job, grp, window):
        """Save a job from get-job-recommendations; False when it is already known (any status)."""
        t = now()
        with self._db() as db:
            cur = db.execute(
                "insert or ignore into jobs (id, grp, title, company, url, location, date_posted, match_score,"
                " found_window, found_at, status, updated_at) values (?,?,?,?,?,?,?,?,?,?,?,?)",
                (job["id"], grp, job.get("title"), job.get("companyName"), job.get("url"),
                 "; ".join(job.get("locations") or []), job.get("datePosted"), job.get("matchScore"),
                 window, t, "new", t))
            return cur.rowcount == 1

    def set(self, job_id, status, reason=None, application_id=None, detail=None):
        with self._db() as db:
            db.execute("update jobs set status=?, reason=?, updated_at=?,"
                       " application_id=coalesce(?, application_id), detail=coalesce(?, detail) where id=?",
                       (status, reason, now(), application_id,
                        json.dumps(detail, ensure_ascii=False) if detail is not None else None, job_id))

    def get(self, job_id):
        with self._db() as db:
            r = db.execute("select * from jobs where id=? or id like ?", (job_id, job_id + "%")).fetchall()
        if len(r) != 1:
            raise KeyError(f"{'no' if not r else 'more than one'} job matches {job_id!r}")
        return dict(r[0])

    def jobs(self, status=None, limit=None):
        q, a = "select * from jobs", []
        if status:
            st = [status] if isinstance(status, str) else list(status)
            q += f" where status in ({','.join('?' * len(st))})"
            a += st
        q += " order by date_posted desc, match_score desc"
        if limit:
            q += f" limit {int(limit)}"
        with self._db() as db:
            return [dict(r) for r in db.execute(q, a)]

    def counts(self):
        with self._db() as db:
            return dict(db.execute("select status, count(*) from jobs group by status").fetchall())


# ---------- keyword gaps ----------

LIG = str.maketrans({"\ufb00": "ff", "\ufb01": "fi", "\ufb02": "fl", "\ufb03": "ffi", "\ufb04": "ffl",
                     "\ufb05": "st", "\ufb06": "st"})        # PDF ligatures read as plain letters, like ATS parsers do


def _parts(k):
    """'x / y / z' (several JD terms lumped into one row) -> each term; 'CI/CD' stays whole."""
    return [p.strip() for p in re.split(r"\s+/\s+|,\s+|;\s+", k or "") if p.strip()]


def in_text(term, text):
    return re.sub(r"\s+", " ", term).lower().strip() in text


def keyword_rows(agent):
    """Every keyword the AI listed: keyword_table rows plus any `keywords` entry the table lacks."""
    rows = [dict(r) for r in agent.get("keyword_table") or [] if r.get("keyword")]
    seen = {r["keyword"].lower() for r in rows}
    rows += [{"keyword": k, "kind": "A", "route": "", "where": ""} for k in agent.get("keywords") or []
             if k.lower() not in seen]
    return rows


def gaps(agent, text):
    """Rows not (fully) in the PDF text. `must` = the rules say it had to go in:
    every technical keyword (A), and every business phrase (B) unless the AI dropped it as not true."""
    dropped = " ".join(agent.get("dropped") or []).lower()
    out = []
    for r in keyword_rows(agent):
        miss = [p for p in _parts(r["keyword"]) if not in_text(p, text)]
        if not miss:
            continue
        kind = r.get("kind") or "A"
        w = (r.get("where") or "").lower()
        untrue = ("not a keyword" in w and (r.get("route") or "").lower() == "left out") or \
                 (kind == "B" and (r["keyword"].lower() in dropped or "not true" in w))
        out.append({"keyword": r["keyword"], "missing": miss, "kind": kind, "where": r.get("where") or "",
                    "must": kind == "A" or (kind == "B" and not untrue)})
    return out
