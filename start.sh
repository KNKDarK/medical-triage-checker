#!/usr/bin/env bash
#
# Start MedTriage Pro+ — foreground, with a live timestamped log.
#
# The default is the v1 surface: intake only, on this machine only.
#
#   ./start.sh                       # intake mode, 127.0.0.1, protections on
#   ./start.sh --mode prototype      # the triage surface (shows an unverified tier)
#   ./start.sh --mode shadow         # intake, with a shadow-mode banner
#   ./start.sh --preview             # bind 0.0.0.0 for a proxy/LAN, protections off
#   ./start.sh --log-level debug     # debug logging from the launcher and Streamlit
#   ./start.sh --log-file            # also write logs/medtriage-<timestamp>.log
#   ./start.sh --port 8600           # somewhere other than 8501
#   ./start.sh --dry-run             # print what would run, change nothing
#
# Streamlit runs in the foreground on purpose: its stdout/stderr are the live
# log, Ctrl+C stops it, and the exit code is the script's exit code.
#
# Policies worth knowing, because both are safety decisions rather than taste:
#
#   * Nothing is exposed by default. The server binds 127.0.0.1 and Streamlit's
#     CORS/XSRF protections stay on, so a laptop on shared Wi-Fi does not serve an
#     unauthenticated triage app to the network. --preview is the explicit opt-in.
#   * Nothing outside .venv/ is modified. If Python cannot create a virtualenv,
#     the script stops and tells you to install venv support; system packages are
#     never modified.
#
# Environment:
#   APP_MODE   default mode when --mode is not given (intake|prototype_triage|shadow_triage)
#   PORT       default port when --port is not given (default 8501)
#   PYTHON     interpreter to use instead of auto-detection
#
set -euo pipefail

REPO_ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
cd "$REPO_ROOT"

APP_FILE="streamlit_app.py"
DEFAULT_PORT="${PORT:-8501}"
PORT_ATTEMPTS=20
VENV_DIR="$REPO_ROOT/.venv"
LOG_DIR="$REPO_ROOT/logs"

# Intake is the default because it is the only mode that makes no claim about
# urgency. The prototype tier is an opt-in (--mode prototype).
MODE="${APP_MODE:-intake}"
REQUESTED_PORT="$DEFAULT_PORT"
DRY_RUN=0
NO_INSTALL=0
EXPOSE=0
LOG_LEVEL="info"
LOG_FILE=""
LOG_FILE_ACTIVE=0

usage() {
    cat <<'USAGE'
Usage: ./start.sh [options]

  --mode MODE      intake (default) | prototype | shadow
                   (prototype_triage / shadow_triage are accepted too)
  --port N         port to listen on (default 8501; skips to the next free one)
  --preview        bind 0.0.0.0 and disable CORS/XSRF protection, for a preview
                   proxy or a trusted LAN. Off by default. --lan is an alias.
  --log-level L    debug | info | warning | error (default info). Passed to
                   Streamlit as --logger.level and used for the launcher's own log.
  --log-file [F]   also write everything to F (default logs/medtriage-<timestamp>.log).
                   The file records whatever the server prints: do not type patient
                   narratives, names or contact details while this is on.
  --no-install     fail instead of installing requirements.txt
  --dry-run        print the command and exit without starting anything
  -h, --help       this text

Default: intake mode on 127.0.0.1 with Streamlit's CORS/XSRF protection on.
USAGE
}

die() {
    printf 'start.sh: %s\n' "$*" >&2
    exit 1
}

# ---------------------------------------------------------------------------
# Launcher logging: [YYYY-MM-DD HH:MM:SS] [LEVEL] message
# ---------------------------------------------------------------------------
LEVEL_NUM=20
case "${LOG_LEVEL}" in  # placeholder: re-validated after argument parsing
    *) : ;;
esac

_severity() {
    case "$1" in
        debug)   printf '10\n' ;;
        info)    printf '20\n' ;;
        warning) printf '30\n' ;;
        error)   printf '40\n' ;;
        *)       printf '20\n' ;;
    esac
}

launcher_log() {
    local level="$1"; shift
    local severity
    severity="$(_severity "$level")"
    [ "$severity" -lt "$LEVEL_NUM" ] && return 0
    local line
    line="[$(date '+%Y-%m-%d %H:%M:%S')] [$(printf '%s' "$level" | tr '[:lower:]' '[:upper:]')] $*"
    printf '%s\n' "$line"
    # Launcher lines are written straight to the file; the server's own output
    # reaches the same file through tee, so nothing is written twice.
    if [ -n "$LOG_FILE" ] && [ "$LOG_FILE_ACTIVE" -eq 1 ]; then
        printf '%s\n' "$line" >> "$LOG_FILE"
    fi
}

# ---------------------------------------------------------------------------
# Arguments
# ---------------------------------------------------------------------------
while [ "$#" -gt 0 ]; do
    case "$1" in
        --mode)       [ "$#" -ge 2 ] || die "--mode needs a value"; MODE="$2"; shift 2 ;;
        --mode=*)     MODE="${1#*=}"; shift ;;
        --port)       [ "$#" -ge 2 ] || die "--port needs a value"; REQUESTED_PORT="$2"; shift 2 ;;
        --port=*)     REQUESTED_PORT="${1#*=}"; shift ;;
        --preview|--lan) EXPOSE=1; shift ;;
        --log-level)  [ "$#" -ge 2 ] || die "--log-level needs a value"; LOG_LEVEL="$2"; shift 2 ;;
        --log-level=*) LOG_LEVEL="${1#*=}"; shift ;;
        --log-file)
            shift
            LOG_FILE="DEFAULT"
            # The path is optional: a following argument that is not a flag is it.
            if [ "$#" -gt 0 ] && [ "${1#-}" = "$1" ]; then LOG_FILE="$1"; shift; fi
            ;;
        --log-file=*) LOG_FILE="${1#*=}"; [ -n "$LOG_FILE" ] || LOG_FILE="DEFAULT"; shift ;;
        --no-install) NO_INSTALL=1; shift ;;
        --dry-run)    DRY_RUN=1; shift ;;
        -h|--help)    usage; exit 0 ;;
        *)            die "unknown option '$1' (try --help)" ;;
    esac
done

# Accept the short names the README and the flags use, and canonicalise them to
# the values config.app_mode() understands.
case "$MODE" in
    intake)                          MODE="intake" ;;
    prototype|prototype_triage)      MODE="prototype_triage" ;;
    shadow|shadow_triage)            MODE="shadow_triage" ;;
    *) die "unknown mode '$MODE' — use intake (default), prototype or shadow
       (a typo must not silently show tiers, so this is a hard error, not a default)" ;;
esac

case "$LOG_LEVEL" in
    debug|info|warning|error) ;;
    *) die "unknown log level '$LOG_LEVEL' — use debug, info, warning or error" ;;
esac
LEVEL_NUM="$(_severity "$LOG_LEVEL")"

case "$REQUESTED_PORT" in
    ''|*[!0-9]*) die "port must be a number, got '$REQUESTED_PORT'" ;;
esac
if [ "$REQUESTED_PORT" -lt 1 ] || [ "$REQUESTED_PORT" -gt 65535 ]; then
    die "port must be between 1 and 65535, got $REQUESTED_PORT"
fi

# ---------------------------------------------------------------------------
# Log file (optional)
# ---------------------------------------------------------------------------
if [ -n "$LOG_FILE" ]; then
    if [ "$LOG_FILE" = "DEFAULT" ]; then
        LOG_FILE="$LOG_DIR/medtriage-$(date '+%Y%m%d-%H%M%S').log"
    fi
    case "$LOG_FILE" in
        /*) : ;;
        *)  LOG_FILE="$REPO_ROOT/$LOG_FILE" ;;
    esac
    if [ "$DRY_RUN" -eq 0 ]; then
        mkdir -p "$(dirname -- "$LOG_FILE")"
        : > "$LOG_FILE"
        LOG_FILE_ACTIVE=1
        if ! grep -qx 'logs/' "$REPO_ROOT/.gitignore" 2>/dev/null; then
            launcher_log warning "logs/ is not in .gitignore; that directory must never be committed"
        fi
        launcher_log info "log file: $LOG_FILE (appended as the server prints)"
    else
        launcher_log info "log file: $LOG_FILE (dry run: not created)"
    fi

    launcher_log warning "that file records everything the server prints: do not type patient narratives, names, emails or phone numbers while it is on"
fi

launcher_log info "repo root: $REPO_ROOT"

# ---------------------------------------------------------------------------
# 1. Pick an interpreter
# ---------------------------------------------------------------------------
pick_python() {
    if [ -n "${PYTHON:-}" ]; then
        printf '%s\n' "$PYTHON"
        return
    fi
    # An existing virtualenv wins: it is the one that already has Streamlit.
    if [ -x "$VENV_DIR/bin/python" ]; then
        printf '%s\n' "$VENV_DIR/bin/python"
        return
    fi
    for candidate in python3 python; do
        if command -v "$candidate" >/dev/null 2>&1; then
            printf '%s\n' "$candidate"
            return
        fi
    done
    die "no python3 on PATH — install Python 3.11+ or set PYTHON=/path/to/python"
}

PY="$(pick_python)"
command -v "$PY" >/dev/null 2>&1 || die "interpreter '$PY' not found"
PY_VERSION="$("$PY" -c 'import platform; print(platform.python_version())' 2>/dev/null || echo unknown)"
launcher_log debug "python selection: ${PYTHON:+PYTHON=$PYTHON; }${PYTHON:-.venv then PATH lookup}"
launcher_log debug "working directory: $PWD"
launcher_log info "python: $PY (version $PY_VERSION)"
# 3.11 is a hard floor, not a preference: streamlit>=1.66 dropped 3.10, and the
# launcher installs streamlit from requirements.txt.
"$PY" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)' 2>/dev/null \
    || die "$PY is older than 3.11 (streamlit>=1.69 requires Python 3.11 or newer)"

have_streamlit() {
    "$PY" -c 'import streamlit' >/dev/null 2>&1
}

in_venv() {
    "$PY" -c 'import sys; sys.exit(0 if sys.prefix != sys.base_prefix else 1)'
}

# ---------------------------------------------------------------------------
# 2. Make sure Streamlit is importable — inside a virtualenv, or not at all
# ---------------------------------------------------------------------------
install_requirements() {
    if [ -z "${PYTHON:-}" ] && ! in_venv; then
        if [ ! -x "$VENV_DIR/bin/python" ]; then
            launcher_log info "creating .venv (one time)"
            if ! "$PY" -m venv "$VENV_DIR"; then
                rm -rf "$VENV_DIR"
                die "this Python cannot create a virtualenv (.venv/), so start.sh stopped.
       Nothing was installed and the half-made .venv was removed. Install venv
       support for this interpreter, e.g.
           sudo apt install python3-venv        # Debian/Ubuntu
           sudo dnf install python3-virtualenv  # Fedora
       or make a virtualenv yourself and point the script at it:
           python3 -m venv ~/.venvs/medtriage
           PYTHON=~/.venvs/medtriage/bin/python ./start.sh
       start.sh never installs into system Python."
            fi
        fi
        PY="$VENV_DIR/bin/python"
        launcher_log info "using virtualenv: $PY"
    fi

    launcher_log info "installing requirements.txt into $PY (one time, output below)"
    # pip's output is deliberately not silenced: a slow download should look slow.
    if ! "$PY" -m pip install --disable-pip-version-check -r requirements.txt; then
        die "installing requirements.txt into $PY failed.
       If pip reported an externally managed environment, this interpreter is the
       system one: create a virtualenv and use it instead
           python3 -m venv ~/.venvs/medtriage
           PYTHON=~/.venvs/medtriage/bin/python ./start.sh
       start.sh will not modify system packages."
    fi
    have_streamlit || die "Streamlit is still not importable after installing requirements.txt"
    launcher_log info "requirements installed"
}

if have_streamlit; then
    launcher_log info "streamlit: already importable, no install needed"
    launcher_log debug "streamlit version: $("$PY" -c 'import streamlit; print(streamlit.__version__)' 2>/dev/null || echo unknown)"
else
    if [ "$NO_INSTALL" -eq 1 ]; then
        die "Streamlit is not installed and --no-install was given"
    fi
    if [ "$DRY_RUN" -eq 1 ]; then
        launcher_log warning "streamlit is not installed; a real run would create .venv and install requirements.txt"
    else
        install_requirements
    fi
fi

# ---------------------------------------------------------------------------
# 3. Choose a port (skip ones already in use)
# ---------------------------------------------------------------------------
port_free() {
    "$PY" - "$1" <<'PY'
import socket, sys
port = int(sys.argv[1])
with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        sock.bind(("0.0.0.0", port))
    except OSError:
        sys.exit(1)
sys.exit(0)
PY
}

PORT="$REQUESTED_PORT"
tries=0
while ! port_free "$PORT"; do
    tries=$((tries + 1))
    launcher_log warning "port $PORT is busy, trying $((PORT + 1))"
    if [ "$tries" -ge "$PORT_ATTEMPTS" ]; then
        die "ports $REQUESTED_PORT-$((REQUESTED_PORT + PORT_ATTEMPTS - 1)) are all in use"
    fi
    PORT=$((PORT + 1))
done
if [ "$PORT" -eq "$REQUESTED_PORT" ]; then
    launcher_log info "port: $PORT"
else
    launcher_log info "port: $PORT (requested $REQUESTED_PORT was busy)"
fi

# ---------------------------------------------------------------------------
# 4. Decide how far the app is allowed to be reachable
# ---------------------------------------------------------------------------
if [ "$EXPOSE" -eq 1 ]; then
    ADDRESS="0.0.0.0"
    # A preview proxy terminates TLS and forwards a different Host header, so the
    # CORS/XSRF checks reject the page before it renders.
    HARDENING=(--server.enableCORS=false --server.enableXsrfProtection=false)
    launcher_log warning "preview: binding 0.0.0.0 with CORS and XSRF protection OFF — use a proxy or a network you trust"
else
    ADDRESS="127.0.0.1"
    # Streamlit's defaults stay in place: CORS and XSRF protection on.
    HARDENING=()
fi
launcher_log info "bind: $ADDRESS (CORS/XSRF $([ "$EXPOSE" -eq 1 ] && echo off || echo on))"

export APP_MODE="$MODE"
# Unbuffered, so the log above and Streamlit's below interleave in real time
# instead of arriving in one burst when the process ends.
export PYTHONUNBUFFERED=1

launcher_log info "mode: $MODE"
launcher_log info "log level: $LOG_LEVEL"

CMD=("$PY" -m streamlit run "$APP_FILE"
    --server.address="$ADDRESS"
    --server.port="$PORT"
    --server.headless=true
    --browser.gatherUsageStats=false
    --logger.level="$LOG_LEVEL"
    # Logs live in logs/, which the file watcher would otherwise treat as source
    # and reload the app on every line written (a reload loop while logging).
    --server.folderWatchBlacklist=logs
    ${HARDENING[@]+"${HARDENING[@]}"})

if command -v hostname >/dev/null 2>&1; then
    LAN_IP="$(hostname -I 2>/dev/null | awk '{print $1}')"
else
    LAN_IP=""
fi
[ -n "${LAN_IP:-}" ] || LAN_IP="<this machine's IP>"

CMD_LINE="APP_MODE=$MODE PYTHONUNBUFFERED=1 ${CMD[*]}"

if [ "$DRY_RUN" -eq 1 ]; then
    launcher_log info "would run: $CMD_LINE"
    printf '%s\n' "$CMD_LINE"
    exit 0
fi

# ---------------------------------------------------------------------------
# 5. Run — foreground, live output, exit code preserved
# ---------------------------------------------------------------------------
cat <<BANNER

  MedTriage Pro+ — mode: ${MODE}
  Local:   http://127.0.0.1:${PORT}
BANNER
if [ "$EXPOSE" -eq 1 ]; then
    printf '  Network: http://%s:%s  (CORS/XSRF OFF)\n' "$LAN_IP" "$PORT"
else
    printf '  Network: not exposed (add --preview to serve a proxy or a LAN)\n'
fi
printf '  Logs:    %s (level %s)\n' "${LOG_FILE:-terminal only}" "$LOG_LEVEL"
echo

case "$MODE" in
    intake|shadow_triage)
        launcher_log info "intake mode: symptoms are recorded, not rated (no tier, no score)"
        ;;
    *)
        launcher_log warning "prototype mode shows an unverified tier; all 72 rules are drafts — use --mode intake for patients"
        ;;
esac

launcher_log info "starting: $CMD_LINE"

trap 'launcher_log info "interrupted (SIGINT); stopping"; exit 130' INT
trap 'launcher_log info "terminated (SIGTERM); stopping"; exit 143' TERM

if [ -n "$LOG_FILE" ]; then
    # pipefail: the exit status must come from Streamlit, not from tee.
    set -o pipefail
    "${CMD[@]}" 2>&1 | tee -a "$LOG_FILE"
    STATUS=${PIPESTATUS[0]}
else
    "${CMD[@]}"
    STATUS=$?
fi

launcher_log info "streamlit exited with status $STATUS"
if [ -n "$LOG_FILE" ]; then
    launcher_log info "log written to $LOG_FILE"
fi
exit "$STATUS"
