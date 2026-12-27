#!/usr/bin/env bash
#
# Start MedTriage Pro+.
#
# The default is the v1 surface: intake only, on this machine only.
#
#   ./start.sh                       # intake mode, 127.0.0.1, protections on
#   ./start.sh --mode prototype      # the triage surface (shows an unverified tier)
#   ./start.sh --mode shadow         # intake, with a shadow-mode banner
#   ./start.sh --preview             # bind 0.0.0.0 for a proxy/LAN, protections off
#   ./start.sh --port 8600           # somewhere other than 8501
#   ./start.sh --dry-run             # print what would run, change nothing
#
# Two policies worth knowing, because both are safety decisions rather than taste:
#
#   * Nothing is exposed by default. The server binds 127.0.0.1 and Streamlit's
#     CORS/XSRF protections stay on, so a laptop on shared Wi-Fi does not serve
#     an unauthenticated triage app to the network. --preview is the explicit
#     opt-in for a proxy or LAN, and it says so in the banner.
#   * Nothing outside .venv/ is modified. If Python cannot create a virtualenv,
#     the script stops and tells you to install venv support; it never installs
#     into system Python; system packages are never modified.
#
# Environment:
#   APP_MODE   default mode when --mode is not given (intake|prototype_triage|shadow_triage)
#   PORT       default port when --port is not given (default 8501)
#   PYTHON     interpreter to use instead of auto-detection
#
set -euo pipefail

REPO_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
cd "$REPO_DIR"

APP_FILE="streamlit_app.py"
DEFAULT_PORT="${PORT:-8501}"
PORT_ATTEMPTS=20

# Intake is the default because it is the only mode that makes no claim about
# urgency. The prototype tier is an opt-in (--mode prototype).
MODE="${APP_MODE:-intake}"
REQUESTED_PORT="$DEFAULT_PORT"
DRY_RUN=0
NO_INSTALL=0
EXPOSE=0

usage() {
    cat <<'USAGE'
Usage: ./start.sh [options]

  --mode MODE    intake (default) | prototype | shadow
                 (prototype_triage / shadow_triage are accepted too)
  --port N       port to listen on (default 8501; skips to the next free one)
  --preview      bind 0.0.0.0 and disable CORS/XSRF protection, for a preview
                 proxy or a trusted LAN. Off by default. --lan is an alias.
  --no-install   fail instead of installing requirements.txt
  --dry-run      print the command and exit without starting anything
  -h, --help     this text

Default: intake mode on 127.0.0.1 with Streamlit's CORS/XSRF protection on.
USAGE
}

die() {
    printf 'start.sh: %s\n' "$*" >&2
    exit 1
}

while [ "$#" -gt 0 ]; do
    case "$1" in
        --mode)       [ "$#" -ge 2 ] || die "--mode needs a value"; MODE="$2"; shift 2 ;;
        --mode=*)     MODE="${1#*=}"; shift ;;
        --port)       [ "$#" -ge 2 ] || die "--port needs a value"; REQUESTED_PORT="$2"; shift 2 ;;
        --port=*)     REQUESTED_PORT="${1#*=}"; shift ;;
        --preview|--lan) EXPOSE=1; shift ;;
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
command -v "$PY" >/dev/null 2>&1 || die "interpreter '$PY' not found"
"$PY" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)' 2>/dev/null \
    || die "$PY is older than 3.9 (the app uses dict | dict and removesuffix)"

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
        if [ ! -x "$REPO_DIR/.venv/bin/python" ]; then
            printf 'start.sh: creating .venv (one time)\n'
            if ! "$PY" -m venv "$REPO_DIR/.venv"; then
                die "this Python cannot create a virtualenv (.venv/), so start.sh stopped.
       Nothing was installed. Install venv support for this interpreter, e.g.
           sudo apt install python3-venv        # Debian/Ubuntu
           sudo dnf install python3-virtualenv  # Fedora
       or make a virtualenv yourself and point the script at it:
           python3 -m venv ~/.venvs/medtriage
           PYTHON=~/.venvs/medtriage/bin/python ./start.sh
       start.sh never installs into system Python."
            fi
        fi
        PY="$REPO_DIR/.venv/bin/python"
    fi

    printf 'start.sh: installing requirements.txt into %s (one time)\n' "$PY"
    if ! "$PY" -m pip install --quiet --disable-pip-version-check -r requirements.txt; then
        die "installing requirements.txt into $PY failed.
       If pip reported an externally managed environment, this interpreter is the
       system one: create a virtualenv and use it instead
           python3 -m venv ~/.venvs/medtriage
           PYTHON=~/.venvs/medtriage/bin/python ./start.sh
       start.sh will not modify system packages."
    fi
    have_streamlit || die "Streamlit is still not importable after installing requirements.txt"
}

if ! have_streamlit; then
    if [ "$NO_INSTALL" -eq 1 ]; then
        die "Streamlit is not installed and --no-install was given"
    fi
    if [ "$DRY_RUN" -eq 1 ]; then
        printf 'start.sh: Streamlit is not installed; a real run would create .venv and install requirements.txt\n'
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
    if [ "$tries" -ge "$PORT_ATTEMPTS" ]; then
        die "ports $REQUESTED_PORT-$((REQUESTED_PORT + PORT_ATTEMPTS - 1)) are all in use"
    fi
    PORT=$((PORT + 1))
done
[ "$PORT" -ne "$REQUESTED_PORT" ] && \
    printf 'start.sh: port %s was busy, using %s\n' "$REQUESTED_PORT" "$PORT"

# ---------------------------------------------------------------------------
# 4. Decide how far the app is allowed to be reachable
# ---------------------------------------------------------------------------
if [ "$EXPOSE" -eq 1 ]; then
    ADDRESS="0.0.0.0"
    # A preview proxy terminates TLS and forwards a different Host header, so the
    # CORS/XSRF checks reject the page before it renders.
    HARDENING=(--server.enableCORS false --server.enableXsrfProtection false)
else
    ADDRESS="127.0.0.1"
    # Streamlit's defaults stay in place: CORS and XSRF protection on.
    HARDENING=()
fi

export APP_MODE="$MODE"

CMD=("$PY" -m streamlit run "$APP_FILE"
    --server.address "$ADDRESS"
    --server.port "$PORT"
    --server.headless true
    --browser.gatherUsageStats false
    ${HARDENING[@]+"${HARDENING[@]}"})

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

if [ "$EXPOSE" -eq 1 ]; then
    URL="http://${LAN_IP}:${PORT}"
    REACH="Exposed on the network: CORS and XSRF protection are OFF. Use --preview
  only behind a proxy or on a network you trust."
else
    URL="http://127.0.0.1:${PORT}"
    REACH="This machine only: 127.0.0.1, CORS and XSRF protection on.
  Add --preview to serve a proxy or a trusted LAN."
fi

cat <<BANNER

  MedTriage Pro+ — mode: ${MODE}
  Local:   http://127.0.0.1:${PORT}
BANNER
if [ "$EXPOSE" -eq 1 ]; then
    printf '  Network: %s\n' "$URL"
fi
printf '  %s\n\n' "$REACH"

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
