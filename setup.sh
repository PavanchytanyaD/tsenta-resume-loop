#!/usr/bin/env bash
# One-time setup. Safe to run again: it never overwrites your config.json or profile/.
#   ./setup.sh
set -euo pipefail
cd "$(dirname "$0")"

say() { printf '%s\n' "$*"; }

PY="${PYTHON:-python3}"
command -v "$PY" >/dev/null || { say "python3 not found. Install Python 3.10+ (macOS: brew install python)."; exit 1; }
"$PY" - <<'PYV' || { say "Python 3.10 or newer is needed."; exit 1; }
import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)
PYV

say "1/5 virtual environment (.venv)"
[ -d .venv ] || "$PY" -m venv .venv
.venv/bin/python -m pip install --quiet --upgrade pip
.venv/bin/python -m pip install --quiet -r requirements.txt

say "2/5 config.json"
if [ -f config.json ]; then say "    kept your config.json"; else cp config.example.json config.json; say "    made config.json from config.example.json"; fi

say "3/5 profile/ (your data, git-ignored)"
if [ -d profile ]; then say "    kept your profile/"; else cp -R profile.example profile; rm -f profile/secrets.example.json; say "    made profile/ from profile.example/ (replace the example with YOUR résumé and details)"; fi

say "4/5 folders + job databases"
mkdir -p data/jobs data/logs data-mock/jobs data-mock/logs
.venv/bin/python run.py init-db
.venv/bin/python run.py --mock init-db

say "5/5 tools"
missing=0
for t in claude tectonic pdftotext; do
  if command -v "$t" >/dev/null; then say "    ok  $t"; else say "    MISSING  $t"; missing=1; fi
done
if [ "$missing" = 1 ]; then
  say ""
  say "Install what is missing:"
  say "  claude     https://docs.claude.com/en/docs/claude-code  (then run \`claude\` once and sign in with your Claude plan)"
  say "  tectonic   brew install tectonic      (compiles the LaTeX résumé)"
  say "  pdftotext  brew install poppler       (reads the PDF back for the keyword check)"
fi

say ""
say "Done. Next:"
say "  .venv/bin/python run.py --mock loop --once     # try the whole loop for free (fake Tsenta + fake Claude)"
say "  .venv/bin/python run.py init                   # your job requirements -> config.json"
say "  .venv/bin/python run.py doctor                 # what is still missing"
say "Or open this folder in Claude Code and say: \"set this up for me\" (it follows CLAUDE.md)."
