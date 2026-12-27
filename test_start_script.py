"""
start.sh is the front door, so it gets the same treatment as the code behind it:
a test that it parses, that it refuses to guess, and that a dry run really is dry.

These tests never start a server. They check the contract:

* a typo in --mode fails *before* anything is launched and names the valid modes
  (config.app_mode() raises for the same reason: the default is the one mode that
  shows a tier, so falling back to it silently would be the dangerous outcome);
* --port is validated rather than passed through to Streamlit;
* --dry-run prints the exact command and creates nothing;
* the command it prints binds 0.0.0.0 and disables CORS/XSRF, because the preview
  proxy forwards a different Host header and the page would otherwise be rejected
  before it renders.

Run: ``python -m pytest -q test_start_script.py``
"""

import os
import shutil
import subprocess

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
    environment.update(env or {})
    return subprocess.run(
        ["bash", SCRIPT, *args],
        capture_output=True, text=True, cwd=REPO_ROOT, env=environment, check=False,
        timeout=120,
    )


def test_the_script_exists_and_is_executable():
    assert os.path.exists(SCRIPT)
    assert os.access(SCRIPT, os.X_OK), "start.sh must be runnable as ./start.sh"


def test_it_parses():
    result = subprocess.run(
        ["bash", "-n", SCRIPT], capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr


class TestTheDryRun:
    def test_it_exits_zero(self):
        assert run("--dry-run").returncode == 0

    def test_it_prints_a_command_that_runs_the_app(self):
        out = run("--dry-run").stdout
        assert "streamlit run streamlit_app.py" in out
        assert "APP_MODE=prototype_triage" in out

    def test_it_binds_all_interfaces(self):
        # 127.0.0.1 would be invisible to a proxied preview or a phone on the LAN.
        out = run("--dry-run").stdout
        assert "--server.address 0.0.0.0" in out

    def test_it_disables_the_checks_the_proxy_would_fail(self):
        out = run("--dry-run").stdout
        assert "--server.enableCORS false" in out
        assert "--server.enableXsrfProtection false" in out
        assert "--server.headless true" in out

    def test_a_second_run_reaches_the_same_place(self):
        # Dry runs must be idempotent: same command, no state written.
        assert run("--dry-run").stdout == run("--dry-run").stdout


class TestModes:
    def test_each_real_mode_is_accepted(self):
        for mode in ("prototype_triage", "intake", "shadow_triage"):
            result = run("--mode", mode, "--dry-run")
            assert result.returncode == 0, (mode, result.stderr)
            assert f"APP_MODE={mode}" in result.stdout

    def test_a_typo_is_refused_by_name(self):
        result = run("--mode", "intkae", "--dry-run")
        assert result.returncode != 0
        assert "unknown mode" in result.stderr
        # The message must say what is allowed, not just that it failed.
        for mode in ("prototype_triage", "intake", "shadow_triage"):
            assert mode in result.stderr

    def test_an_empty_mode_is_refused(self):
        assert run("--mode=", "--dry-run").returncode != 0

    def test_the_environment_variable_is_honoured(self):
        result = run("--dry-run", env={"APP_MODE": "intake"})
        assert result.returncode == 0
        assert "APP_MODE=intake" in result.stdout

    def test_the_flag_beats_the_environment_variable(self):
        result = run("--mode", "shadow_triage", "--dry-run", env={"APP_MODE": "intake"})
        assert "APP_MODE=shadow_triage" in result.stdout

    def test_a_bad_environment_variable_is_refused_too(self):
        result = run("--dry-run", env={"APP_MODE": "prototype"})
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
        result = run("--port", "8611", "--dry-run")
        assert result.returncode == 0
        assert "--server.port 8611" in result.stdout

    def test_a_busy_port_is_skipped_rather_than_fatal(self):
        import socket

        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as occupied:
            occupied.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            occupied.bind(("0.0.0.0", 0))
            occupied.listen(1)
            busy = occupied.getsockname()[1]
            result = run("--port", str(busy), "--dry-run")
        assert result.returncode == 0, result.stderr
        assert "was busy, using" in result.stdout
        assert f"--server.port {busy + 1}" in result.stdout


class TestUnknownOptions:
    def test_it_does_not_swallow_typos_in_its_own_flags(self):
        result = run("--prot", "8600", "--dry-run")
        assert result.returncode != 0
        assert "unknown option" in result.stderr

    def test_help_lists_the_modes(self):
        result = run("--help")
        assert result.returncode == 0
        assert "--mode" in result.stdout and "intake" in result.stdout
