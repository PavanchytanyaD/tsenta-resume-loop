# tsenta-resume-loop

A small engine that runs a job-application loop for one person:

1. **Find**: Tsenta (a paid job-feed and auto-apply service) finds jobs that match your titles and filters.
2. **Tailor**: **Claude** (Claude Code, on your own Claude subscription) tailors your LaTeX résumé to each job.
3. **Check**: Python checks the result: same template, no invented employers, titles, dates or numbers, and exactly one page.
4. **Apply**: Tsenta applies with that exact PDF, and only when you have switched applying on.
5. **Track**: everything goes into a SQLite database. The loop repeats.

> Unofficial. This project is not made by or affiliated with Tsenta or Anthropic. You need your own Tsenta
> subscription and your own Claude plan (Pro or Max) to use it.

```mermaid
flowchart LR
    T[(Tsenta<br/>job feed)] -->|find: your titles + filters| DB[(data/tsenta.db)]
    DB -->|ready job + description| C[Claude Code<br/>tailors résumé.tex<br/>find→replace edits]
    C --> P[Python checks<br/>template · facts · numbers<br/>compile · 1 page · keywords]
    P -->|problems: up to 2 more rounds| C
    P -->|tailored| R{apply.submit?<br/>apply.review?}
    R -->|you approve, or review off| A[Tsenta applies<br/>with your exact PDF]
    R -->|off| W[waits for you]
    A -->|status every 15 min| DB
    DB -.->|every hour: search again| T
```

## Quick start

You need macOS or Linux, Python 3.10 or newer, and:

- [Claude Code](https://docs.claude.com/en/docs/claude-code), signed in with your Claude plan (run `claude` once).
- `tectonic` to compile LaTeX (`brew install tectonic`).
- `pdftotext` to read the PDF back (`brew install poppler`).
- A Tsenta account with a subscription.

```bash
git clone <this repo's URL> tsenta-resume-loop
cd tsenta-resume-loop
./setup.sh                                       # venv, config.json, profile/, databases, tool check
.venv/bin/python run.py --mock loop --once       # the whole loop with fake jobs and a fake Claude: free
```

**Easiest way:** open the folder in Claude Code and say *"set this up for me"*. Claude follows
[`CLAUDE.md`](CLAUDE.md). It asks for your job requirements, helps you put your résumé in `profile/`, logs you
in to Tsenta, and runs a first careful loop.

## Where your things go

| What | Where | In git? |
|---|---|---|
| Settings: titles, locations, levels, sponsorship, date windows, apply switches | `config.json` (made from `config.example.json`) | no |
| Your résumé in the LaTeX template | `profile/resume.tex` (start from the example) | no |
| Your name and the industries you worked in | `profile/profile.json` | no |
| Notes on what you really did in each job | `profile/experience-notes.md` | no |
| Your projects (links, numbers, tools) | `profile/project-bank.md` | no |
| Corrections to the form answers Tsenta fills in | `profile/tsenta_profile_override.json` | no |
| Tsenta login tokens | `profile/secrets.json` (written by `login-verify`, mode 600) | no |
| Jobs, events and statuses | `data/tsenta.db` | no |
| Each job: description, tailored `.tex` and `.pdf`, diff, checks | `data/jobs/<id>/` | no |
| Tailoring rules Claude follows | `prompts/resume_tailor_prompt.txt` (edit to taste) | yes |

`profile/` starts as a copy of `profile.example/`, which holds a made-up person, "Alex Example". Replace every
file in it with your own information.

## Commands

```bash
.venv/bin/python run.py init                     # questions -> config.json
.venv/bin/python run.py doctor                   # what is still missing
.venv/bin/python run.py login-start --email you@example.com
.venv/bin/python run.py login-verify --code 123456
.venv/bin/python run.py check                    # Tsenta balance + profile readiness
.venv/bin/python run.py find                     # fetch jobs
.venv/bin/python run.py tailor --n 2             # tailor 2 waiting jobs
.venv/bin/python run.py list                     # all jobs and their status
.venv/bin/python run.py show <id>                # one job: files, coverage, changes
.venv/bin/python run.py approve <id> ...         # OK a tailored résumé for applying
.venv/bin/python run.py apply                    # apply approved jobs (needs apply.submit true)
.venv/bin/python run.py status                   # how sent applications ended
.venv/bin/python run.py loop                     # all of the above, forever (Ctrl-C to stop)
.venv/bin/python run.py loop --once --max-jobs 2 # one careful pass
.venv/bin/python run.py events                   # what the loop did
```

Put `--mock` before any command to use fake Tsenta jobs and a fake Claude, with data in `data-mock/`.
`--mock --real-claude` keeps the fake jobs but has Claude really tailor, which tests your Claude connection.

## Safety switches (in `config.json` → `apply`)

- `submit: false` (the default): nothing is ever sent to Tsenta. Résumés are only tailored.
- `review: true` (the default): a tailored job is applied only after you run `run.py approve <id>`.
- Tsenta may also hold each application until you approve it on its website. `status` shows the link.
- A job is `applied` only when Tsenta reports it COMPLETED.

## How the Claude connection works

Each tailoring call is a single `claude -p` run. It gets no tools, no MCP servers and no files: everything it needs
is inside the prompt. It answers with JSON that matches a schema (`--json-schema`). It uses your `claude` login,
so it runs on your subscription. API keys in your environment are ignored unless you set
`claude.use_api_key_if_set`. When you hit your plan's usage limit, the loop puts the job back in the queue and pauses
tailoring until the limit resets.

## How the Tsenta connection works

`run.py login-start` asks Tsenta to email you a 6-digit code. `login-verify` exchanges that code for tokens, which
are saved in `profile/secrets.json`. The refresh token lasts 30 days from its last use, and access tokens refresh on
their own. Every call goes to `https://api.autojobs.me/api/v1/agent/tools/<tool>`, the same tools as Tsenta's MCP
server: `get-job-recommendations`, `get-job-details`, `request-resume-upload`, `check-custom-resume`,
`apply-with-custom-resume` and `get-application-status`. Tsenta attaches your PDF exactly as it is, and fills the
form boxes from your Tsenta profile plus `profile/tsenta_profile_override.json`.

## License

MIT, see [LICENSE](LICENSE).
