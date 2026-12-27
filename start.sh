#!/usr/bin/env bash
#
# Start MedTriage Pro+.
#
#   ./start.sh                       # prototype: the full triage surface
#   ./start.sh --mode intake         # intake only: no tier, no score
#   ./start.sh --mode shadow         # intake, with a shadow-mode banner
#   ./start.sh --port 8600           # somewhere other than 8501
#   ./start.sh --dry-run             # print what would run, change nothing
#
# The script is deliberately boring: pick an interpreter, make sure Streamlit is
# importable, then exec the server. It never edits the repository (installs go to
# .venv/ or the user's site-packages), and it refuses to guess: an unknown mode
# exits non-zero before anything is started, matching config.app_mode().
#
# Environment:
#   APP_MODE   default mode when --mode is not given (prototype_triage|intake|shadow_triage)
#   PORT       default port when --port is not given (default 8501)
#   PYTHON     interpreter to use instead of auto-detection
#
set -euo pipefail

REPO_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
cd "$REPO_DIR"

APP_FILE="streamlit_app.py"
DEFAULT_PORT="${PORT:-8501}"
PORT_ATTEMPTS=20

MODE="${APP_MODE:-prototype_triage}"
REQUESTED_PORT="$DEFAULT_PORT"
DRY_RUN=0
NO_INSTALL=0
FORCE_VENV=1

usage() {
    sed -n '2,20p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
}

die() {
    printf 'start.sh: %s\n' "$*" >&2
    exit 1
}

while [ "$#" -gt 0 ]; do
    case "$1" in
        --mode)      [ "$#" -ge 2 ] || die "--mode needs a value"; MODE="$2"; shift 2 ;;
        --mode=*)    MODE="${1#*=}"; shift ;;
        --port)      [ "$#" -ge 2 ] || die "--port needs a value"; REQUESTED_PORT="$2"; shift 2 ;;
        --port=*)    REQUESTED_PORT="${1#*=}"; shift ;;
        --no-install) NO_INSTALL=1; shift ;;
        --system)    FORCE_VENV=0; shift ;;
        --dry-run)   DRY_RUN=1; shift ;;
        -h|--help)   usage; exit 0 ;;
        *)           die "unknown option '$1' (try --help)" ;;
    esac
done

case "$MODE" in
    prototype_triage|intake|shadow_triage) ;;
    *) die "unknown mode '$MODE' — use prototype_triage, intake or shadow_triage
       (a typo must not silently show tiers, so this is a hard error, not a default)" ;;
esac

case "$REQUESTED_PORT" in
    ''|*[!0-9]*) die "port must be a number, got '$REQUESTED_PORT'" ;;
esac
if [ "$REQUESTED_PORT" -lt 1 ] || [ "$REQUESTED_PORT" -gt 65535 ]; then
    die "port must be between 1 and 65535, got $REQUESTED_PORT"
fi

# ---------------------------------------------------------------------------
# 1. Pick an interpreter
# ---------------------------------------------------------------------------
pick_python() {
    if [ -n "${PYTHON:-}" ]; then
        printf '%s\n' "$PYTHON"
        return
    fi
    # An existing virtualenv wins: it is the one that already has Streamlit.
    if [ -x "$REPO_DIR/.venv/bin/python" ]; then
        printf '%s\n' "$REPO_DIR/.venv/bin/python"
        return
    fi
    for candidate in python3 python; do
        if command -v "$candidate" >/dev/null 2>&1; then
            printf '%s\n' "$candidate"
            return
        fi
    done
    die "no python3 on PATH — install Python 3.9+ or set PYTHON=/path/to/python"
}

PY="$(pick_python)"
"$PY" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)' 2>/dev/null \
    || die "$PY is older than 3.9 (the app uses dict | dict and removesuffix)"

have_streamlit() {
    "$PY" -c 'import streamlit' >/dev/null 2>&1
}

# ---------------------------------------------------------------------------
# 2. Make sure Streamlit is importable
# ---------------------------------------------------------------------------
install_streamlit() {
    if [ "$FORCE_VENV" -eq 1 ] && [ ! -d "$REPO_DIR/.venv" ] \
        && [ "${PYTHON:-}" != "$REPO_DIR/.venv/bin/python" ]; then
        printf 'start.sh: creating .venv (one time)\n'
        if "$PY" -m venv "$REPO_DIR/.venv" >/dev/null 2>&1; then
            PY="$REPO_DIR/.venv/bin/python"
            printf 'start.sh: using %s\n' "$PY"
        else
            printf 'start.sh: could not create .venv, installing for the current interpreter\n' >&2
        fi
    fi

    printf 'start.sh: installing requirements.txt (one time)\n'
    if ! "$PY" -m pip install --quiet --disable-pip-version-check -r requirements.txt; then
        # Debian/Ubuntu with PEP 668 mark the system interpreter as externally
        # managed. --break-system-packages is the documented escape hatch; it is
        # only tried after the clean install has already failed.
        printf 'start.sh: retrying with --break-system-packages (externally managed Python)\n' >&2
        "$PY" -m pip install --quiet --disable-pip-version-check \
            --break-system-packages -r requirements.txt
    fi
    have_streamlit || die "Streamlit is still not importable after installing requirements.txt"
}

if ! have_streamlit; then
    if [ "$NO_INSTALL" -eq 1 ]; then
        die "Streamlit is not installed and --no-install was given"
    fi
    if [ "$DRY_RUN" -eq 1 ]; then
        printf 'start.sh: Streamlit is not installed; a real run would install it first\n'
    else
        install_streamlit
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
    if [ "$tries" -ge "$PORT_ATTEMPTS" ]; then
        die "ports $REQUESTED_PORT-$((REQUESTED_PORT + PORT_ATTEMPTS - 1)) are all in use"
    fi
    PORT=$((PORT + 1))
done
[ "$PORT" -ne "$REQUESTED_PORT" ] && \
    printf 'start.sh: port %s was busy, using %s\n' "$REQUESTED_PORT" "$PORT"

# ---------------------------------------------------------------------------
# 4. Run
# ---------------------------------------------------------------------------
export APP_MODE="$MODE"

CMD=("$PY" -m streamlit run "$APP_FILE"
    --server.address 0.0.0.0
    --server.port "$PORT"
    --server.headless true
    # The preview proxy terminates TLS and forwards a different Host header, so
    # CORS/XSRF checks reject the page before it ever renders.
    --server.enableCORS false
    --server.enableXsrfProtection false
    --browser.gatherUsageStats false)

if command -v hostname >/dev/null 2>&1; then
    LAN_IP="$(hostname -I 2>/dev/null | awk '{print $1}')"
else
    LAN_IP=""
fi
[ -n "${LAN_IP:-}" ] || LAN_IP="<this machine's IP>"

if [ "$DRY_RUN" -eq 1 ]; then
    printf 'APP_MODE=%s %s\n' "$MODE" "${CMD[*]}"
    exit 0
fi

cat <<BANNER

  MedTriage Pro+ — mode: ${MODE}
  Local:   http://localhost:${PORT}
  Network: http://${LAN_IP}:${PORT}

BANNER

case "$MODE" in
    intake|shadow_triage)
        printf '  Intake mode: symptoms are recorded, not rated. No tier, no score.\n\n'
        ;;
    *)
        printf '  Prototype mode shows an unverified tier. All 72 rules are drafts:\n'
        printf '  do not point this at patients. Use --mode intake for that.\n\n'
        ;;
esac

exec "${CMD[@]}"
