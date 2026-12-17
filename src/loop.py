"""The always-on loop: search -> store -> N workers (tailor -> apply) -> outcomes, until you stop it.

  .venv/bin/python run.py loop                  # forever (Ctrl-C stops it)
  .venv/bin/python run.py loop --once           # one search, tailor what is waiting, one outcome check, exit
  .venv/bin/python run.py loop --max-jobs 3     # tailor at most 3 jobs in this run (a careful first run)

Threads (one process):
  searcher   every loop.search_every_minutes: all title searches; new jobs + descriptions into the DB
  worker-N   each on its own: apply a job you approved, else (with apply.review false) a tailored one,
             else claim the next 'ready' job, tailor it, and apply it when allowed. Repeat.
  outcomes   every loop.status_every_minutes: asks Tsenta how sent applications ended.
Every step writes an event (data/tsenta.db, table events): `run.py events` shows them.

Applying happens only when config.json apply.submit is true (read live, so you can switch it off any time).
apply.review true = only jobs you approved (`run.py approve <id>`); false = every tailored job.

Errors never stop the loop:
  Tsenta not logged in / network trouble  -> logged, retried after a pause
  out of applications (credits)           -> applying pauses; tailored jobs wait; retried every hour
  Claude usage limit                      -> the job goes back to the queue; tailoring pauses until the reset
  anything else on one job                -> that job is marked 'error' with the reason; the worker carries on
"""
import re
import threading
import time
import traceback

import apply as apply_step
import client as tclient
import common
import find as find_step
import tailor as tailor_step

# jobs from the latest 24-hour search first, then the rest of the backlog (best match first)
NEW_FIRST = ("case when found_window='24h' and found_at >= datetime('now','localtime','-1 day') then 0 else 1 end, "
             "match_score desc, date_posted desc")


class Loop:
    def __init__(self, cfg, once=False, max_jobs=None, log=None):
        self.cfg, self.once = cfg, once
        self.lc = {"search_every_minutes": 60, "status_every_minutes": 15, "idle_sleep_seconds": 30,
                   "credits_retry_minutes": 60, **(cfg.get("loop") or {})}
        self.store = common.Store()
        self.client = tclient.make(cfg)
        self.stop = threading.Event()
        self.lock = threading.Lock()
        self.jobs_left = max_jobs
        self.apply_paused_until = 0
        self.claude_paused_until = 0
        self.prof = None
        self.busy = set()
        if log:
            self.log = log

    def log(self, *a):
        print(time.strftime("%H:%M:%S"), *a, flush=True)

    def sleep(self, seconds):
        self.stop.wait(seconds)

    def apply_cfg(self):
        return common.settings().get("apply") or {}

    # ---------- searcher ----------
    def search_once(self):
        t0 = time.time()
        st = find_step.run(self.client, self.store, self.cfg, self.cfg["batch"] * 2, log=lambda *a: None)
        self.store.event("search", f"{st['seen']} jobs seen, {st['new']} new, {st['ready']} waiting",
                         data={**st, "seconds": int(time.time() - t0)})
        self.log(f"search: {st['seen']} seen, {st['new']} new, {st['ready']} waiting ({', '.join(st['windows'])})")

    def searcher(self):
        while not self.stop.is_set():
            try:
                self.search_once()
            except Exception as e:                                      # noqa: BLE001
                self.store.event("error", f"search failed: {e}"[:400])
                self.log("search failed:", e)
                self.sleep(300)
                continue
            self.sleep(60 * self.lc["search_every_minutes"])

    # ---------- workers ----------
    def take_budget(self):
        with self.lock:
            if self.jobs_left is None:
                return True
            if self.jobs_left <= 0:
                return False
            self.jobs_left -= 1
            return True

    def worker(self, name):
        while not self.stop.is_set():
            self.busy.add(name)
            try:
                did = self.step(name)
            finally:
                self.busy.discard(name)
            if not did:
                self.sleep(self.lc["idle_sleep_seconds"] if not self.once else 1)

    def step(self, name):
        """One unit of work; False when there was nothing to do."""
        if self.can_apply():
            job = self.store.claim("approved", "applying")
            if job:
                self.apply(job, name, approved=True)
                return True
            if not self.apply_cfg().get("review", True):
                job = self.store.claim("tailored", "applying")
                if job:
                    self.apply(job, name)
                    return True
        if time.time() < self.claude_paused_until or not self.take_budget():
            return False
        job = self.store.claim("ready", "tailoring", order=NEW_FIRST)
        if not job:
            with self.lock:
                if self.jobs_left is not None:
                    self.jobs_left += 1                                  # give the unused budget back
            return False
        if find_step.held(common.settings(), job.get("company")):
            self.store.set(job["id"], "held", "on your hold_companies list: apply yourself")
            return True
        self.store.event("picked", f"{job['title']} at {job['company']}", job["id"], name,
                         data={"prompt": common.prompt_version(self.cfg)})
        self.log(f"{name}: tailoring {job['title']} at {job['company']}")
        try:
            t0 = time.time()
            _, ok = tailor_step.tailor_one(self.cfg, self.store, job, log=lambda *a: None)
            cur = self.store.get(job["id"])
            reason = cur["reason"] or ""
            if not ok and reason.startswith("claude limit"):
                m = re.match(r"claude limit until (\d+)", reason)
                self.claude_paused_until = int(m.group(1)) if m else time.time() + 3600
                with self.lock:
                    if self.jobs_left is not None:
                        self.jobs_left += 1
                self.store.event("claude_pause", reason[:300], job["id"], name)
                self.log(f"{name}: Claude usage limit; tailoring paused until "
                         f"{time.strftime('%H:%M', time.localtime(self.claude_paused_until))}")
                if self.once:
                    self.stop.set()
                return True
            kind = "tailored" if ok else {"skipped": "skipped", "held": "held"}.get(cur["status"], "tailor_failed")
            self.store.event(kind, f"{int(time.time() - t0)}s" + ("" if ok else f": {reason}"), job["id"], name)
            self.log(f"{name}: {kind} {job['title']} at {job['company']}" + ("" if ok else f" ({reason[:120]})"))
            if ok and self.can_apply() and not self.apply_cfg().get("review", True) \
                    and self.store.claim_id(job["id"], "tailored", "applying"):
                self.apply(job, name)
        except Exception as e:                                          # noqa: BLE001
            self.store.set(job["id"], "error", f"{type(e).__name__}: {e}"[:500])
            self.store.event("error", f"{type(e).__name__}: {e}"[:400], job["id"], name,
                             data={"trace": traceback.format_exc()[-1500:]})
            self.log(f"{name}: error on {job['title']}: {e}")
        return True

    def can_apply(self):
        return bool(self.apply_cfg().get("submit")) and time.time() >= self.apply_paused_until

    def apply(self, job, name, approved=False):
        back = "approved" if approved else "tailored"
        if find_step.held(common.settings(), job.get("company")):         # last guard
            self.store.set(job["id"], "held", "on your hold_companies list: apply yourself")
            return
        try:
            if self.prof is None:
                self.prof = apply_step.tsenta_profile(self.client, self.cfg)
            status, reason = apply_step.apply_one(self.client, self.store, self.cfg, job, self.prof,
                                                  log=lambda *a: None)
        except apply_step.NotAllowed as e:
            self.store.set(job["id"], back, f"waiting: {e}")
            return
        except Exception as e:                                          # noqa: BLE001
            status, reason = "blocked", f"{type(e).__name__}: {e}"
            self.store.set(job["id"], back, f"apply will be retried: {reason}"[:500])
        low = (reason or "").lower()
        if "out of applications" in low or "not logged in" in low or "token refresh failed" in low:
            self.store.set(job["id"], back, f"waiting: {reason}"[:500])
            self.apply_paused_until = time.time() + 60 * self.lc["credits_retry_minutes"]
            self.store.event("apply_paused", reason[:300], job["id"], name)
            self.log(f"{name}: applying paused: {reason[:160]}")
            return
        self.store.event("sent" if status == "sent" else status, reason[:300], job["id"], name)
        self.log(f"{name}: {status} {job['title']} at {job['company']}")

    # ---------- outcomes ----------
    def outcomes_once(self):
        before = {j["id"]: j["status"] for j in self.store.jobs(["sent", "waiting_review"])}
        apply_step.status(self.client, self.store, log=lambda *a: None)
        for j in self.store.jobs(["applied", "apply_failed", "waiting_review"]):
            if j["id"] in before and before[j["id"]] != j["status"]:
                self.store.event("needs_you" if j["status"] == "waiting_review" else "outcome",
                                 f"{j['status']}: {j['reason'] or ''}"[:300], j["id"])
                self.log(f"outcome: {j['status']} {j['title']} at {j['company']}")

    def outcomes(self):
        while not self.stop.is_set():
            self.sleep(60 * self.lc["status_every_minutes"])
            if self.stop.is_set():
                break
            try:
                self.outcomes_once()
            except Exception as e:                                      # noqa: BLE001
                self.store.event("error", f"outcome check failed: {e}"[:400])

    def _drained(self):
        """--once: nothing left this run can do."""
        if self.busy:
            return False
        if self.store.jobs(["tailoring", "applying"]):
            return False
        can_tailor = time.time() >= self.claude_paused_until and (self.jobs_left is None or self.jobs_left > 0)
        if can_tailor and self.store.jobs("ready"):
            return False
        if self.can_apply():
            waiting = ["approved"] + ([] if self.apply_cfg().get("review", True) else ["tailored"])
            if self.store.jobs(waiting):
                return False
        return True

    def run(self):
        for j in self.store.jobs(["tailoring", "applying"]):            # a crash mid-job: put it back
            self.store.set(j["id"], "ready" if j["status"] == "tailoring" else "tailored", "requeued after restart")
        n = int((self.cfg.get("loop") or {}).get("workers") or self.cfg.get("parallel") or 1)
        a = self.apply_cfg()
        self.store.event("start", f"{n} workers; apply.submit {a.get('submit')}, apply.review {a.get('review')}"
                         + (" (mock)" if common.is_mock() else ""))
        self.log(f"loop started: {n} workers, apply.submit={a.get('submit')}, apply.review={a.get('review')}"
                 + ((", MOCK: fake Tsenta + " + ("fake" if common.fake_claude() else "REAL") + " Claude") if common.is_mock() else ""))
        threads = []
        if self.once:
            try:
                self.search_once()
            except Exception as e:                                      # noqa: BLE001
                self.log("search failed:", e)
                self.store.event("error", f"search failed: {e}"[:400])
        else:
            threads += [threading.Thread(target=self.searcher, daemon=True, name="searcher"),
                        threading.Thread(target=self.outcomes, daemon=True, name="outcomes")]
        threads += [threading.Thread(target=self.worker, args=(f"w{i + 1}",), daemon=True, name=f"w{i + 1}")
                    for i in range(n)]
        for t in threads:
            t.start()
        try:
            calm = 0
            while not self.stop.is_set():
                self.stop.wait(2)
                if self.once:
                    calm = calm + 1 if self._drained() else 0
                    if calm >= 2:
                        self.stop.set()
        except KeyboardInterrupt:
            self.stop.set()
        for t in threads:
            t.join(timeout=5 if not self.once else 600)
        if self.once:
            try:
                self.outcomes_once()
            except Exception as e:                                      # noqa: BLE001
                self.log("outcome check failed:", e)
        self.store.event("stop", "loop stopped")
        self.log("loop stopped. By status:", self.store.counts())
