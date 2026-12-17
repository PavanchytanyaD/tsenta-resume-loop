"""The Claude connection: one `claude -p` call (Claude Code, signed in with YOUR Claude subscription).

  claude -p --model <config claude.model> --output-format json --json-schema <schema>
         --tools "" --strict-mcp-config --no-session-persistence          (prompt on stdin)

No tools, no MCP servers, no files: the whole job (description, résumé, rules) is in the prompt and the
answer is JSON that matches the schema. Python does every check itself afterwards.

Subscription, not API billing: by default ANTHROPIC_API_KEY / ANTHROPIC_AUTH_TOKEN / ANTHROPIC_BASE_URL are
removed from the environment of the call, so Claude Code uses your `claude` login (Pro / Max). Set
config.json claude.use_api_key_if_set = true to let an API key in your environment be used instead.

When Claude says the usage limit is reached, the result says so (`limit: true`, `reset_at` epoch when the
message gives one) and the loop pauses tailoring until then.
"""
import json
import os
import re
import shutil
import signal
import subprocess
import time
from datetime import datetime, timedelta

import common

LIMIT = re.compile(r"usage limit|limit reached|hit your limit|rate limit|rate_limit|out of (extra )?usage|"
                   r"weekly limit|session limit|\b429\b", re.I)
API_VARS = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL")


def binary(cfg):
    b = (cfg.get("claude") or {}).get("bin") or "claude"
    return shutil.which(b) or (b if os.path.exists(b) else None)


def is_limit(message):
    return bool(LIMIT.search(message or ""))


def reset_time(message, now=None):
    """Epoch when a limit message says the limit resets; None if it does not say."""
    now = now or time.time()
    m = re.search(r"\|(\d{10})\b", message or "")                 # "Claude AI usage limit reached|1765000000"
    if m:
        return int(m.group(1))
    m = re.search(r"resets?\s*(?:at\s*)?(\d{1,2})(?::(\d{2}))?\s*(am|pm)", message or "", re.I)
    if m:
        h = int(m.group(1)) % 12 + (12 if m.group(3).lower() == "pm" else 0)
        t = datetime.fromtimestamp(now).replace(hour=h, minute=int(m.group(2) or 0), second=0, microsecond=0)
        if t.timestamp() <= now:
            t += timedelta(days=1)
        return t.timestamp()
    return None


def _last_json(text, required=()):
    """The last JSON object in a text answer that has the required keys (when --json-schema gave nothing)."""
    dec = json.JSONDecoder()
    for m in reversed([m.start() for m in re.finditer(r"\{", text or "")]):
        try:
            obj, _ = dec.raw_decode(text[m:])
        except ValueError:
            continue
        if isinstance(obj, dict) and all(k in obj for k in required):
            return obj
    return None


def run(cfg, prompt, schema, *, cwd=None, log_name="claude", mock_answer=None):
    """Returns {"ok", "result", "error", "limit", "reset_at", "seconds", "cost_usd", "model", "log"}.
    mock_answer: a function(prompt) -> dict used instead of Claude in `--mock` runs."""
    cl = cfg.get("claude") or {}
    model = cl.get("model") or "sonnet"
    logs = os.path.join(common.home(), "logs")
    base = os.path.join(logs, f"{time.strftime('%Y%m%d-%H%M%S')}-{log_name}")
    with open(base + ".prompt.md", "w") as f:
        f.write(prompt)
    t0 = time.time()
    if common.fake_claude():
        result = (mock_answer or (lambda p: {}))(prompt)
        with open(base + ".out.json", "w") as f:
            json.dump({"mock": True, "structured_output": result}, f, indent=2)
        return {"ok": True, "result": result, "error": None, "limit": False, "reset_at": None, "seconds": 0,
                "cost_usd": 0, "model": "mock", "log": base + ".out.json"}
    cli = binary(cfg)
    if not cli:
        return {"ok": False, "error": "Claude Code (`claude`) not found: install it and run `claude` once to sign in",
                "limit": False, "reset_at": None, "seconds": 0, "log": None}
    args = [cli, "-p", "--model", model, "--output-format", "json", "--json-schema", json.dumps(schema),
            "--tools", "", "--strict-mcp-config", "--no-session-persistence"]
    if cl.get("max_budget_usd"):
        args += ["--max-budget-usd", str(cl["max_budget_usd"])]
    env = dict(os.environ)
    if not cl.get("use_api_key_if_set"):
        for k in API_VARS:
            env.pop(k, None)
    timeout = 60 * int(cl.get("timeout_minutes") or 15)
    # the prompt goes in on stdin, never on the command line (other processes can read argv)
    proc = subprocess.Popen(args, cwd=cwd or common.ROOT, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True, start_new_session=True)
    try:
        out, err = proc.communicate(input=prompt, timeout=timeout)
    except subprocess.TimeoutExpired:
        os.killpg(proc.pid, signal.SIGKILL)
        out, err = proc.communicate()
        return {"ok": False, "error": f"timeout after {timeout // 60} min", "limit": False, "reset_at": None,
                "seconds": int(time.time() - t0), "log": base + ".out.json"}
    with open(base + ".out.json", "w") as f:
        f.write(out or "")
        if err:
            f.write("\n\n--- stderr ---\n" + err)
    try:
        data = json.loads(out)
    except ValueError:
        msg = f"exit {proc.returncode}: {(err or out or '')[-400:]}"
        return {"ok": False, "error": msg, "limit": is_limit(msg), "reset_at": reset_time(msg),
                "seconds": int(time.time() - t0), "log": base + ".out.json"}
    result = data.get("structured_output")
    if result is None and not data.get("is_error"):
        result = _last_json(data.get("result"), schema.get("required") or ())
    ok = not data.get("is_error") and result is not None
    msg = None if ok else str(data.get("result") or "no result")[:400]
    return {"ok": ok, "result": result, "error": msg, "limit": bool(msg and is_limit(msg)),
            "reset_at": reset_time(msg) if msg else None, "cost_usd": data.get("total_cost_usd"),
            "seconds": int(time.time() - t0), "model": model, "log": base + ".out.json"}
