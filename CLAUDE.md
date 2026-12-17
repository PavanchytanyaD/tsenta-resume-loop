# CLAUDE.md: how to set up and run this repo for its user

You are helping ONE person (the user) run this engine for their own job search. Read `README.md` first (what it is,
the loop picture, where their files go). This file is your playbook.

## What this is (one paragraph)
Python finds jobs through the user's **Tsenta** subscription (HTTP API, `src/client.py`), stores them in SQLite
(`data/tsenta.db`), has **Claude Code** (`claude -p`, the user's own Claude plan, `src/claude.py`) tailor the user's
LaTeX résumé for each job as find→replace edits, checks the result in Python (`src/tailor.py`: template unchanged,
no invented employers / titles / dates / numbers, compiles to exactly 1 page, every job keyword in the PDF text),
and hands the PDF to Tsenta to apply (`src/apply.py`) only when the user's switches allow it. `src/loop.py` runs it
all forever. `run.py` is the only entry point.

## Rules you must keep
- **Never send an application the user did not allow.** `config.json` → `apply.submit` stays `false` until the user
  says, in their own words, to turn applying on. Keep `apply.review: true` unless they ask to auto-apply.
- **Never invent facts** in their résumé, profile or answers: no employers, titles, dates, degrees, numbers or skills
  they did not give you. If something is missing, ask.
- Their data is private: `config.json`, `profile/`, `data/` are git-ignored. Never commit, paste or upload them.
  Never print the contents of `profile/secrets.json`.
- Do not type the Tsenta login code for them unless they give it to you in chat; it comes by email to them.
- Use `.venv/bin/python`. Long runs (`loop`) go in the background; report what happened from `run.py events` /
  `run.py list`.

## First-time setup (do these in order, ask before moving on when a step needs them)

1. **Install + folders.** Run `./setup.sh`. It makes `.venv`, `config.json` (from `config.example.json`),
   `profile/` (from `profile.example/`), `data/` + `data-mock/` with their databases, and checks the tools.
   Missing tools: `claude` (Claude Code, then `claude` once to sign in), `brew install tectonic`,
   `brew install poppler` (gives `pdftotext`). Re-run `./setup.sh` after installing.

2. **Prove the loop works for free.** `.venv/bin/python run.py --mock loop --once` (fake Tsenta jobs, fake Claude,
   data in `data-mock/`). Expect 2 jobs `tailored`, 1 `skipped`. Then, if the user agrees to spend a little of their
   Claude plan, prove the Claude connection with one real tailoring call on a fake job:
   `.venv/bin/python run.py reset-mock && .venv/bin/python run.py --mock --real-claude loop --once --max-jobs 1`
   (takes 1–3 minutes; then `run.py --mock show <id>` shows its changes and keyword coverage).

3. **Ask for their job requirements** (one message, all questions together), then write them into `config.json`
   (edit the JSON directly; `run.py init` is the same thing as a terminal wizard):
   - job titles to search (each becomes one Tsenta title search) → `groups.A.titles`
   - which roles are for them, in one line → `target_roles` (the AI skips other jobs)
   - locations → `filters.locations` as `country:US`, `state:CA`, `city:Austin`
   - seniority → `filters.jobTypes` from `INTERNSHIP`, `ENTRY_LEVEL`, `MID_LEVEL`, `EXPERIENCED`
   - do they need visa sponsorship → `filters.needsSponsorship` (true/false)
   - remote / hybrid / onsite → optional `filters.workplaceTypes`
   - how far back to look → `date_windows` (newest first, e.g. `["24h", "7d", "14d"]`)
   - titles to never apply to → `skip_titles` (regexes); companies they will apply to themselves → `hold_companies`
   - optional: `filters.minSalary`, `filters.maxYearsExperience`, `filters.includeDegrees`, `filters.employmentTypes`
   If they have two résumé versions (e.g. ML and data engineering), add group `B` with its own `resume` and `titles`.

4. **Their data in `profile/`** (replace the made-up "Alex Example" everywhere):
   - `profile/resume.tex`: their résumé in THIS template (the example's preamble and environments:
     `header`, `twocolentry`, `onecolentry`, `highlights`, `\client{}{}`, skills rows as
     `\makebox[4.3cm][l]{\textbf{Group:}} items`). If they give you a PDF / Word / text résumé, convert it into
     this template with their exact facts, compile it (`tectonic profile/resume.tex --outdir /tmp/x`), make it fit
     ONE page, and have them read it. The checks compare every tailored résumé against this file, so it must be
     exactly right before the loop runs.
   - `profile/profile.json`: `name`, and `domains_worked_in` (industries they really worked in, with the employer).
   - `profile/experience-notes.md`: what they really did in each job (helps Claude place keywords; never pasted).
   - `profile/project-bank.md`: every project with link, numbers, tools (Claude may swap projects by domain).
   - `profile/tsenta_profile_override.json`: only corrections to the form answers Tsenta fills (work authorization,
     relocation, salary…). Delete fields they don't need to change.
   - Optional: read `prompts/resume_tailor_prompt.txt` with them; it is the tailoring rulebook and theirs to edit.
   Run `.venv/bin/python run.py doctor` until every line is OK (except Tsenta login, next step).

5. **Tsenta login** (their own Tsenta subscription; their Tsenta account must already have a résumé profile, set up
   on Tsenta's site):
   - `.venv/bin/python run.py login-start --email <their Tsenta email>` → Tsenta emails them a 6-digit code.
   - They give you the code → `.venv/bin/python run.py login-verify --code <code>` → tokens in `profile/secrets.json`.
   - `.venv/bin/python run.py check` → applications left + whether their Tsenta profile is ready.
   - `.venv/bin/python run.py profile --refresh` → caches the form profile Tsenta will fill forms from; show them
     the one-line summary and fix mismatches in `profile/tsenta_profile_override.json`.

6. **First real, careful run** (nothing is sent: `apply.submit` is still false):
   `.venv/bin/python run.py loop --once --max-jobs 2` (background). Then `run.py list` and, for each tailored job,
   `run.py show <id>`; open `data/jobs/<id>/resume.pdf` and `changes.diff` with them. Fix the prompt or their
   profile until they like what they see.

7. **Turn applying on only when they say so.** Set `apply.submit: true` (keep `review: true`), then
   `run.py approve <id>` for each résumé they OK, `run.py apply`, later `run.py status`. Tsenta may ask them to
   approve each application on its site; `status` shows the link. When they trust it, they may ask for
   `review: false` (every tailored job is applied) and a long-running `run.py loop`.

## Everyday use
- `run.py loop` (background) runs: search every hour, tailor with `loop.workers` workers, apply when allowed,
  check outcomes every 15 min. `run.py events` = what happened; `run.py list --status tailored` = waiting for them.
- Job statuses: `ready` → `tailoring` → `tailored` | `tailor_failed` | `held` (missed keywords / needs a project /
  hold company) | `skipped` → `approved` → `applying` → `sent` → `waiting_review` (approve on Tsenta) → `applied`
  | `apply_failed`; `blocked` = Tsenta refused; `error` = a bug on that job.
- Claude usage limit: the loop pauses tailoring until the reset and carries on. Out of Tsenta credits: applying
  pauses and is retried hourly.

## Code map
| File | Role |
|---|---|
| `run.py` | every command; `init` wizard; `doctor` |
| `src/common.py` | config, paths, SQLite store (`jobs`, `events`), keyword-gap helpers |
| `src/client.py` | Tsenta HTTP API, login + token refresh, PDF upload |
| `src/mock.py` | fake Tsenta for `--mock` (jobs from `examples/mock_jobs.json`) |
| `src/find.py` | title searches + job descriptions |
| `src/claude.py` | the `claude -p` call (subscription, no tools, JSON schema, usage-limit detection) |
| `src/tailor.py` | prompt building, edits, compile, ruler, keyword coverage, all checks |
| `src/apply.py` | upload + `apply-with-custom-resume` + status |
| `src/loop.py` | searcher / workers / outcomes threads |
| `prompts/tailor-agent.md` | the answer format (JSON edits); wraps the rules |
| `prompts/resume_tailor_prompt.txt` | the tailoring rules (placeholders `{{jd}}`, `{{resume_tex}}`, `{{domains}}`, …) |

Tests: `.venv/bin/python -m unittest discover -s tests` (offline; uses the mock and the example résumé).
