"""
start.sh is the front door, so it gets the same treatment as the code behind it:
a test that it parses, that it refuses to guess, and that a dry run really is dry.

These tests never start a server. They pin the contract:

* the default is intake mode — the only surface that makes no claim about
  urgency. The prototype tier is an explicit `--mode prototype`;
* the default is *not reachable from the network*: 127.0.0.1 with Streamlit's
  CORS/XSRF protection left on, so ./start.sh on shared Wi-Fi does not serve an
  unauthenticated triage app to everyone on it. Exposure is `--preview`;
* a typo in the mode fails before anything is launched and names the valid modes
  (config.app_mode() raises for the same reason: falling back to the prototype
  would quietly turn on a tier);
* --port is validated and a busy port steps to the next one;
* the script never installs into system Python: if it cannot make a virtualenv it
  stops and says so.

Run: ``python -m pytest -q test_start_script.py``
"""

import os
import shutil
import socket
import stat
import subprocess
import textwrap

import pytest

REPO_ROOT = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(REPO_ROOT, "start.sh")

pytestmark = pytest.mark.skipif(
    shutil.which("bash") is None, reason="start.sh needs bash"
)


def run(*args, env=None):
    environment = dict(os.environ)
    environment.pop("APP_MODE", None)
    environment.pop("PORT", None)
    environment.pop("PYTHON", None)
    environment.update(env or {})
    return subprocess.run(
        ["bash", SCRIPT, *args],
        capture_output=True, text=True, cwd=REPO_ROOT, env=environment, check=False,
        timeout=120,
    )


def source():
    with open(SCRIPT, encoding="utf-8") as handle:
        return handle.read()


def free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def test_the_script_exists_and_is_executable():
    assert os.path.exists(SCRIPT)
    assert os.access(SCRIPT, os.X_OK), "start.sh must be runnable as ./start.sh"
    mode = os.stat(SCRIPT).st_mode
    assert mode & stat.S_IXUSR


def test_it_parses():
    result = subprocess.run(
        ["bash", "-n", SCRIPT], capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr


class TestTheDryRun:
    def test_it_exits_zero(self):
        assert run("--dry-run", "--port", str(free_port())).returncode == 0

    def test_it_prints_a_command_that_runs_the_app(self):
        out = run("--dry-run", "--port", str(free_port())).stdout
        assert "streamlit run streamlit_app.py" in out

    def test_a_second_run_reaches_the_same_place(self):
        port = str(free_port())
        assert run("--dry-run", "--port", port).stdout == run(
            "--dry-run", "--port", port
        ).stdout


class TestItIsNotExposedByDefault:
    """The local default must not be reachable from the network."""

    def test_the_default_mode_is_intake(self):
        out = run("--dry-run", "--port", str(free_port())).stdout
        assert "APP_MODE=intake" in out

    def test_it_binds_loopback_only(self):
        out = run("--dry-run", "--port", str(free_port())).stdout
        assert "--server.address 127.0.0.1" in out
        assert "0.0.0.0" not in out

    def test_the_cors_and_xsrf_protections_stay_on(self):
        out = run("--dry-run", "--port", str(free_port())).stdout
        assert "enableCORS false" not in out
        assert "enableXsrfProtection false" not in out

    def test_it_still_runs_headless_and_quietly(self):
        out = run("--dry-run", "--port", str(free_port())).stdout
        assert "--server.headless true" in out
        assert "--browser.gatherUsageStats false" in out


class TestExposureIsAnExplicitOptIn:
    def test_preview_binds_all_interfaces(self):
        # A preview proxy cannot reach loopback inside the sandbox.
        out = run("--preview", "--dry-run", "--port", str(free_port())).stdout
        assert "--server.address 0.0.0.0" in out

    def test_preview_turns_the_proxy_breaking_checks_off(self):
        # The proxy terminates TLS and forwards a different Host header.
        out = run("--preview", "--dry-run", "--port", str(free_port())).stdout
        assert "--server.enableCORS false" in out
        assert "--server.enableXsrfProtection false" in out

    def test_lan_is_an_alias_for_preview(self):
        port = str(free_port())
        assert run("--lan", "--dry-run", "--port", port).stdout == run(
            "--preview", "--dry-run", "--port", port
        ).stdout

    def test_preview_keeps_the_mode_it_was_given(self):
        out = run("--preview", "--mode", "intake", "--dry-run",
                  "--port", str(free_port())).stdout
        assert "APP_MODE=intake" in out


class TestModes:
    def test_the_short_names_work(self):
        for name, canonical in (("prototype", "prototype_triage"),
                                ("shadow", "shadow_triage"),
                                ("intake", "intake")):
            result = run("--mode", name, "--dry-run", "--port", str(free_port()))
            assert result.returncode == 0, (name, result.stderr)
            assert f"APP_MODE={canonical}" in result.stdout

    def test_the_canonical_names_work_too(self):
        for mode in ("intake", "prototype_triage", "shadow_triage"):
            result = run("--mode", mode, "--dry-run", "--port", str(free_port()))
            assert result.returncode == 0, (mode, result.stderr)
            assert f"APP_MODE={mode}" in result.stdout

    def test_a_typo_is_refused_by_name(self):
        result = run("--mode", "intkae", "--dry-run")
        assert result.returncode != 0
        assert "unknown mode" in result.stderr
        # The message must say what is allowed, not just that it failed.
        for name in ("intake", "prototype", "shadow"):
            assert name in result.stderr

    def test_an_empty_mode_is_refused(self):
        assert run("--mode=", "--dry-run").returncode != 0

    def test_the_environment_variable_is_honoured(self):
        result = run("--dry-run", "--port", str(free_port()), env={"APP_MODE": "shadow"})
        assert result.returncode == 0
        assert "APP_MODE=shadow_triage" in result.stdout

    def test_the_flag_beats_the_environment_variable(self):
        result = run("--mode", "prototype", "--dry-run", "--port", str(free_port()),
                     env={"APP_MODE": "intake"})
        assert "APP_MODE=prototype_triage" in result.stdout

    def test_a_bad_environment_variable_is_refused_too(self):
        result = run("--dry-run", env={"APP_MODE": "prototyp"})
        assert result.returncode != 0
        assert "unknown mode" in result.stderr


class TestPorts:
    def test_a_non_number_is_refused(self):
        result = run("--port", "eighty-five", "--dry-run")
        assert result.returncode != 0
        assert "port must be a number" in result.stderr

    def test_out_of_range_is_refused(self):
        for port in ("0", "70000"):
            assert run("--port", port, "--dry-run").returncode != 0, port

    def test_the_requested_port_is_used(self):
        port = str(free_port())
        result = run("--port", port, "--dry-run")
        assert result.returncode == 0
        assert f"--server.port {port}" in result.stdout

    def test_a_busy_port_is_skipped_rather_than_fatal(self):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as occupied:
            occupied.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            occupied.bind(("0.0.0.0", 0))
            occupied.listen(1)
            busy = occupied.getsockname()[1]
            result = run("--port", str(busy), "--dry-run")
        assert result.returncode == 0, result.stderr
        assert "was busy, using" in result.stdout
        assert f"--server.port {busy + 1}" in result.stdout


class TestItNeverTouchesSystemPython:
    def test_no_break_system_packages_anywhere(self):
        """The point is that the string cannot be there, not that it is unused."""
        assert "--break-system-packages" not in source()

    def test_no_pip_install_into_the_system_interpreter(self):
        # Every install goes through the virtualenv the script creates or is given.
        assert ".venv" in source()
        assert "python3 -m venv" in source()

    def test_a_missing_interpreter_is_refused(self):
        result = run("--dry-run", env={"PYTHON": "/nonexistent/python9"})
        assert result.returncode != 0
        assert "not found" in result.stderr

    @pytest.mark.skipif(
        os.path.exists(os.path.join(REPO_ROOT, ".venv")),
        reason="a .venv already exists, so the script would use it",
    )
    def test_a_python_without_venv_support_stops_clearly(self, tmp_path):
        """
        A Python that cannot create a virtualenv must fail, not fall back to
        installing into site-packages.

        The fake interpreter answers the version and import probes (so the script
        decides it needs to install) and then fails at `-m venv`.
        """
        fake = tmp_path / "python3"
        fake.write_text(textwrap.dedent("""\
            #!/usr/bin/env bash
            for arg in "$@"; do
                case "$arg" in
                    *streamlit*) exit 1 ;;   # not installed
                    *sys.prefix*) exit 1 ;;  # not already inside a venv
                    venv) exit 1 ;;          # no venv module
                esac
            done
            exit 0
            """), encoding="utf-8")
        fake.chmod(0o755)

        # No PYTHON: the script must discover this interpreter on PATH, decide it
        # needs a virtualenv, and fail there rather than install globally.
        result = run("--port", str(free_port()),
                     env={"PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}"})
        assert result.returncode != 0
        assert "virtualenv" in result.stderr
        assert "python3-venv" in result.stderr
        # Nothing was installed, and no half-made environment was left behind.
        assert not os.path.exists(os.path.join(REPO_ROOT, ".venv"))


class TestUnknownOptions:
    def test_it_does_not_swallow_typos_in_its_own_flags(self):
        result = run("--prot", "8600", "--dry-run")
        assert result.returncode != 0
        assert "unknown option" in result.stderr

    def test_help_lists_the_modes_and_the_exposure_flag(self):
        result = run("--help")
        assert result.returncode == 0
        assert "--mode" in result.stdout
        assert "intake" in result.stdout
        assert "--preview" in result.stdout
