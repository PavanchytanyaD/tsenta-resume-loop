"""Tsenta's agent HTTP API: the same tools as Tsenta's MCP server, called from Python.

Log in once with a code Tsenta emails you:
  run.py login-start --email <the email of your Tsenta account>
  run.py login-verify --code 123456
The refresh token (valid 30 days from its last use) is kept in profile/secrets.json under "tsenta"
(file mode 600, git-ignored). Access tokens last 1 hour and refresh on their own.
"""
import json
import os
import time

import requests

import common

TIMEOUT = 90


class TsentaError(Exception):
    pass


def _secrets_file(cfg):
    return common.pfile(cfg, "secrets.json")


def _read_secrets(cfg):
    try:
        with open(_secrets_file(cfg)) as f:
            return json.load(f)
    except FileNotFoundError:
        return {}


def _save_tokens(cfg, tok):
    """Merge the tokens into secrets.json (other keys untouched), owner-only file mode."""
    path = _secrets_file(cfg)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    data = _read_secrets(cfg)
    data = {k: v for k, v in data.items() if not k.startswith("_")}
    data["tsenta"] = {**(data.get("tsenta") or {}), **tok}
    tmp = path + ".tmp"
    with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
        json.dump(data, f, indent=2)
    os.replace(tmp, path)


def _err(r):
    try:
        b = r.json()
        msg = b.get("message") or b.get("error_description") or b.get("error") or r.text
        if b.get("issues"):
            msg += " | " + "; ".join(f"{i.get('path')}: {i.get('message')}" for i in b["issues"])
    except ValueError:
        msg = r.text[:300]
    return TsentaError(f"HTTP {r.status_code}: {msg}")


def login_start(api, email, agent_name):
    r = requests.post(f"{api}/api/v1/agent-signup/start", json={"email": email, "agent_name": agent_name},
                      timeout=TIMEOUT)
    if r.status_code != 200:
        raise _err(r)
    return r.json()


def login_verify(cfg, api, signup_id, code):
    r = requests.post(f"{api}/api/v1/agent-signup/verify", json={"signup_id": signup_id, "code": code},
                      timeout=TIMEOUT)
    if r.status_code != 200:
        raise _err(r)
    b = r.json()
    _save_tokens(cfg, {"access_token": b["access_token"], "refresh_token": b["refresh_token"],
                       "client_id": b["client_id"], "token_url": b["token_url"],
                       "expires_at": int(time.time()) + int(b.get("expires_in") or 3600) - 120})
    return b


def make(cfg):
    """The client the commands use: the real Tsenta API, or the fake one for `--mock`."""
    if common.is_mock():
        import mock
        return mock.MockTsenta()
    return Client(cfg)


class Client:
    def __init__(self, cfg):
        self.cfg, self.api = cfg, cfg["api"].rstrip("/")

    def _tok(self):
        t = _read_secrets(self.cfg).get("tsenta") or {}
        if not t.get("refresh_token"):
            raise TsentaError("not logged in to Tsenta: run  run.py login-start --email <your Tsenta email>")
        return t

    def _access(self, force=False):
        t = self._tok()
        if not force and t.get("access_token") and time.time() < t.get("expires_at", 0):
            return t["access_token"]
        url = t.get("token_url") or f"{self.api}/oauth/token"
        body = {"grant_type": "refresh_token", "refresh_token": t["refresh_token"], "client_id": t["client_id"]}
        r = requests.post(url, data=body, timeout=TIMEOUT)                 # OAuth 2 form body
        if r.status_code in (400, 415) and "json" in (r.headers.get("content-type") or ""):
            r2 = requests.post(url, json=body, timeout=TIMEOUT)            # some servers want JSON
            r = r2 if r2.status_code == 200 else r
        if r.status_code != 200:
            raise TsentaError(f"Tsenta token refresh failed ({_err(r)}); log in again with run.py login-start")
        b = r.json()
        _save_tokens(self.cfg, {"access_token": b["access_token"],
                                "refresh_token": b.get("refresh_token") or t["refresh_token"],
                                "expires_at": int(time.time()) + int(b.get("expires_in") or 3600) - 120})
        return b["access_token"]

    def call(self, tool, args=None):
        """Run one Tsenta tool; returns its result (parsed JSON). Retries 429 / 5xx, refreshes once on 401."""
        refreshed = False
        for attempt in range(5):
            r = requests.post(f"{self.api}/api/v1/agent/tools/{tool}", json=args or {}, timeout=TIMEOUT,
                              headers={"Authorization": f"Bearer {self._access(force=refreshed)}"})
            if r.status_code == 200:
                return r.json().get("result")
            if r.status_code == 401 and not refreshed:
                refreshed = True
                continue
            if r.status_code == 429 or r.status_code >= 500:
                time.sleep(min(60, float(r.headers.get("Retry-After") or 2 ** (attempt + 1))))
                continue
            raise _err(r)
        raise _err(r)

    def upload_pdf(self, pdf_path):
        """Stage a PDF for apply-with-custom-resume: presigned PUT, then Tsenta's own check. Returns uploadId."""
        up = self.call("request-resume-upload")
        with open(pdf_path, "rb") as f:
            r = requests.put(up["uploadUrl"], data=f.read(), headers={"Content-Type": "application/pdf"},
                             timeout=TIMEOUT)
        if r.status_code != 200:
            raise TsentaError(f"résumé upload PUT returned {r.status_code}")
        self.call("check-custom-resume", {"uploadId": up["uploadId"]})
        return up["uploadId"]
