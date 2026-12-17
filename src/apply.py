"""Step 3: hand each tailored PDF to Tsenta and let Tsenta apply with it (tool apply-with-custom-resume).

Tsenta attaches the PDF exactly as compiled (no rewriting) but fills the application FORM boxes from a profile
JSON we send. That profile is your Tsenta default résumé profile (cached in data/tsenta_profile.json,
`run.py profile --refresh`) with profile/tsenta_profile_override.json merged on top (your corrections).
Keep your Tsenta profile in line with your résumé, or the form and the PDF will disagree.

Safety:
  - nothing is sent unless config.json apply.submit is true (checked again right before every send);
  - with apply.review true a job must be approved first (`run.py approve <id>`);
  - Tsenta itself may hold each application for YOUR approval on tsenta.ai (the result gives the link);
  - 'applied' only once Tsenta reports the application COMPLETED (`run.py status`).
"""
import json
import os

import common
from client import TsentaError


class NotAllowed(Exception):
    pass


def _merge(base, over):
    if isinstance(base, dict) and isinstance(over, dict):
        return {**base, **{k: _merge(base.get(k), v) for k, v in over.items()}}
    return over


def tsenta_profile(client, cfg, refresh=False):
    cache = os.path.join(common.home(), "tsenta_profile.json")
    if refresh or not os.path.exists(cache):
        rows = client.call("list-resume-profiles")
        if not rows:
            raise TsentaError("your Tsenta account has no résumé profile yet: finish onboarding on Tsenta first")
        default = next((r for r in rows if r.get("isDefault")), rows[0])
        data = client.call("get-resume-profile", {"resumeProfileId": default["id"]})["data"]
        with open(os.open(cache, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
    data = json.load(open(cache))
    over = common.pfile(cfg, "tsenta_profile_override.json")
    if os.path.exists(over):
        data = _merge(data, {k: v for k, v in json.load(open(over)).items() if not k.startswith("_")})
    return data


def _app_id(res):
    if not isinstance(res, dict):
        return None
    for k in ("applicationId", "id"):
        if res.get(k):
            return res[k]
    for k in ("results", "applications"):
        for x in res.get(k) or []:
            if isinstance(x, dict) and x.get("applicationId"):
                return x["applicationId"]
    return (res.get("application") or {}).get("id") if isinstance(res.get("application"), dict) else None


def _approval_url(res):
    if not isinstance(res, dict):
        return None
    for x in [res] + [r for r in res.get("results") or [] if isinstance(r, dict)]:
        if x.get("approvalUrl"):
            return x["approvalUrl"]
    return None


def apply_one(client, store, cfg, job, prof, log=print):
    if not common.settings()["apply"].get("submit"):          # read fresh: you can switch it off while the loop runs
        raise NotAllowed("apply.submit is false in config.json: nothing was sent")
    folder = common.job_dir(job["id"])
    pdf = os.path.join(folder, "resume.pdf")
    if not os.path.exists(pdf):
        store.set(job["id"], "blocked", "no tailored resume.pdf for this job")
        return "blocked", "no tailored resume.pdf"
    try:
        upload_id = client.upload_pdf(pdf)
        res = client.call("apply-with-custom-resume", {"jobId": job["id"], "uploadId": upload_id, "profile": prof})
    except TsentaError as e:
        store.set(job["id"], "blocked", str(e)[:500])
        log(f"  BLOCKED {job['title']} at {job['company']}: {e}")
        return "blocked", str(e)
    with open(os.path.join(folder, "apply_result.json"), "w") as f:
        json.dump(res, f, indent=2, ensure_ascii=False)
    first = (res.get("results") or [{}])[0] if isinstance(res, dict) else {}
    if isinstance(first, dict) and first.get("success") is False:         # Tsenta answers per job inside results[]
        res = {"success": False, "message": first.get("message") or res.get("summary")}
    if isinstance(res, dict) and (res.get("needs_confirmation") or res.get("confirmUrl")):
        out = ("blocked", f"Tsenta wants you to confirm: {res.get('confirmUrl')}")
    elif isinstance(res, dict) and res.get("success") is False:
        out = ("apply_failed", str(res.get("error") or res.get("message") or res.get("summary"))[:500])
    else:
        url = _approval_url(res)
        out = ("sent", "Tsenta took it" + (f"; approve it on Tsenta: {url}" if url else "; waiting for its outcome"))
    store.set(job["id"], out[0], out[1], application_id=_app_id(res) if out[0] == "sent" else None)
    log(f"  {out[0]}: {job['title']} at {job['company']}")
    return out


def run(client, store, cfg, n=1, job_ids=None, log=print):
    if not cfg["apply"].get("submit"):
        raise SystemExit("apply.submit is false in config.json: nothing was sent (you decide; set it to true).")
    ok = ("approved",) if cfg["apply"].get("review", True) else ("approved", "tailored")
    jobs = [store.get(j) for j in job_ids] if job_ids else store.jobs(list(ok), limit=n)
    jobs = [j for j in jobs if j["status"] in ok]
    if not jobs:
        log(f"No job is {' or '.join(ok)} (see `list`).")
        return
    prof = tsenta_profile(client, cfg)
    for j in jobs:
        if store.claim_id(j["id"], j["status"], "applying"):
            apply_one(client, store, cfg, j, prof, log)


def status(client, store, log=print):
    for j in store.jobs(["sent", "waiting_review"]):
        if not j["application_id"]:
            log(f"  {j['title']} at {j['company']}: no application id saved, check apply_result.json")
            continue
        s = client.call("get-application-status", {"applicationId": j["application_id"]})
        raw, label = s.get("status"), s.get("statusLabel") or s.get("status")
        if raw == "COMPLETED":
            store.set(j["id"], "applied", f"Tsenta: {label}")
        elif raw in ("FAILED", "SKIPPED"):
            msg = s.get("statusMessage") or {}
            store.set(j["id"], "apply_failed", f"Tsenta: {label}. {msg.get('title', '')} {msg.get('description', '')}"[:500])
        elif raw == "PENDING_SUBMIT_REVIEW" or s.get("needsAction"):
            miss = ", ".join(m.get("label", "") for m in s.get("missingRequired") or [])
            url = s.get("approvalUrl")
            store.set(j["id"], "waiting_review", "waiting for your OK on Tsenta"
                      + (f": {url}" if url else "") + (f"; still empty: {miss}" if miss else ""))
        log(f"  {j['title']} at {j['company']}: {label}")
