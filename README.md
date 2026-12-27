# medical-triage-checker

A rule-based symptom triage and clinician-handoff helper. It reads a narrative (or
a checklist) and produces either a conservative tier with the reasons behind it, or
— in intake mode — a structured record you can hand to a clinician.

## Safety documentation

This is **not a medical device**, and **none** of its 72 triage rules has been
reviewed by a clinician: `python3 scripts/lint_rules.py` prints the count of
unverified rules and refuses a rule marked `verified: true` without a source and a
reviewer. Before relying on it for anything real, read
[docs/DIVERGENCES.md](docs/DIVERGENCES.md) — known gaps, behaviour changes, and what
is deliberately deferred. The review workflow lives in
[review_packet/REVIEWER_GUIDE.md](review_packet/REVIEWER_GUIDE.md).

## Run it

Linux / macOS:

```bash
./start.sh                          # intake mode, this machine only (port 8501)
./start.sh --mode prototype         # the triage surface: shows an unverified tier
./start.sh --mode shadow            # intake, with a shadow-mode banner
./start.sh --preview                # bind 0.0.0.0 + CORS/XSRF off, for a proxy/LAN
./start.sh --log-level debug        # verbose logs, launcher and Streamlit
./start.sh --log-file               # also write logs/medtriage-<timestamp>.log
./start.sh --dry-run                # print the exact command, start nothing
```

Windows (PowerShell), same defaults and the same refusals:

```powershell
.\start.ps1                         # intake mode, this machine only (port 8501)
.\start.ps1 -Mode prototype         # the triage surface: shows an unverified tier
.\start.ps1 -Mode shadow            # intake, with a shadow-mode banner
.\start.ps1 -Preview                # bind 0.0.0.0 + CORS/XSRF off, for a proxy/LAN
.\start.ps1 -LogLevel debug         # verbose logs, launcher and Streamlit
.\start.ps1 -LogFile                # also write .\logs\medtriage-<timestamp>.log
.\start.ps1 -DryRun                 # print the exact command, start nothing
```

Both launchers run Streamlit **in the foreground**: its output is the live log,
`Ctrl+C` stops it cleanly, and the exit code is Streamlit's. Every launcher step is
printed as `[YYYY-MM-DD HH:MM:SS] [INFO] …` — interpreter, virtualenv decision,
`APP_MODE`, bind host, chosen port, the exact command, and the final exit status.
`PYTHONUNBUFFERED=1` is set so those lines interleave with Streamlit's instead of
arriving at the end.

`--log-file` / `-LogFile` tees everything to a file as well. **Treat that file as
sensitive**: it records whatever the server prints, so do not type patient
narratives, names, emails or phone numbers into the app while it is on. `logs/` is
gitignored, and both launchers tell Streamlit to leave it out of its file watcher
(`--server.folderWatchBlacklist=logs`) — without that, writing a log line would
trigger a reload, and a reload would write more log lines.

### The defaults, and why

`intake` is the default because it is the only mode that makes no claim about
urgency: it records what you describe and hands it to a clinician. The prototype
tier is an explicit opt-in, and the launcher says on screen that all 72 rules are
drafts.

**Reachability is opt-in too.** By default the server binds `127.0.0.1` and
Streamlit's CORS and XSRF protection stay on, so `./start.sh` on shared Wi-Fi does
not serve the app to everyone on it. `--preview` (`-Preview`, alias `--lan` /
`-Lan`) binds `0.0.0.0` and turns those checks off, which is what a preview proxy
needs — use it only behind a proxy or on a network you trust.

The launchers require a Python 3.11+ interpreter (`streamlit>=1.69` needs it;
3.10 support was dropped in Streamlit 1.66), install `requirements.txt` into
`.venv/` the first time, and skip a port that is already in use (up to 20 ahead).
If Python cannot create a virtualenv they **stop** and say what to install
(`python3-venv` on Debian/Ubuntu; the python.org installer's `venv` on Windows);
they never install into system Python. If Streamlit is already importable nothing
is installed, so a second run is immediate. `APP_MODE` and `PORT` work as
environment variables too.

Any other way of running it is `streamlit run streamlit_app.py` with `APP_MODE` set
to `prototype_triage` (the library default), `intake` or `shadow_triage`. An unknown
value raises instead of falling back, because the default is the only mode that
shows a tier.

## Layout

```
streamlit_app.py         thin launcher: delegates to medtriage.ui.streamlit_app
start.sh / start.ps1     foreground launchers with live, timestamped logs
src/medtriage/
  config.py              APP_MODE seam, emergency notice
  engine/                text_normalisation, negation, rules, extractor, risk,
                         router, checklist, assessment
  intake/                understanding, precautions, handoff, fhir_export, audit_log
  storage/               auth_db (the local account database)
  ui/                    intake_ui, streamlit_app
tests/
  cases.yaml             the narrative/checklist corpus
  engine/  safety/  app/ the suites, grouped by what they protect
examples/                runnable demos of the engine pieces
docs/                    DIVERGENCES.md (current) and archive/ (pre-refactor notes)
scripts/                 lint_rules.py, export_review_packet.py
review_packet/           the clinician review packet (CSV + guide)
```

`src/` layout, so the package is importable as `medtriage` without shadowing
anything else; the root `streamlit_app.py` exists purely so
`streamlit run streamlit_app.py` and Streamlit Community Cloud keep working
unchanged.

```bash
python3 -m pytest -q            # the whole suite
ruff check .                    # lint gate
python3 scripts/lint_rules.py   # rule ids, provenance, ruleset_version
pip install -e ".[dev]"         # install the package and its dev extras
```

## Documentation

* [docs/DIVERGENCES.md](docs/DIVERGENCES.md) — every known gap, deliberate
  deferral and behaviour change. This is the honest document; read it first.
* [review_packet/REVIEWER_GUIDE.md](review_packet/REVIEWER_GUIDE.md) — how a
  clinician reviews the 72 draft rules in 30–45 minutes.
* [docs/archive/](docs/archive/) — pre-refactor design notes, unmaintained.
