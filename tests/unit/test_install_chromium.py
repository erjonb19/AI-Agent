"""Backlog item 74: the Chromium install is bounded and retried, so a slow apt
mirror fails fast or recovers instead of running into the job limit."""

import os
import shutil
import subprocess
import sys
import time

import pytest

ROOT = os.path.join(os.path.dirname(__file__), "..", "..")
SCRIPT = os.path.join(ROOT, "scripts", "install_chromium.sh")
WORKFLOWS = os.path.join(ROOT, ".github", "workflows")

pytestmark = pytest.mark.skipif(
    sys.platform == "win32" or shutil.which("timeout") is None,
    reason="needs bash and GNU timeout (the CI runner has both)",
)


def _run(tmp_path, body, deps_min="0.02"):
    """Run the script with a fake `python` that logs its arguments and then runs
    `body` (with $1.. its arguments: -m playwright <command> chromium), and a no-op as the "run as root" prefix."""
    log = tmp_path / "calls"
    stub = tmp_path / "fake-python"
    stub.write_text(f'#!/usr/bin/env bash\necho "$*" >> "{log}"\n{body}\n')
    stub.chmod(0o755)
    env = dict(
        os.environ,
        INSTALL_CHROMIUM_PYTHON=str(stub),
        INSTALL_CHROMIUM_AS_ROOT="env",
        INSTALL_CHROMIUM_DEPS_MIN=deps_min,
        INSTALL_CHROMIUM_BROWSER_MIN="0.02",
    )
    started = time.monotonic()
    proc = subprocess.run(["bash", SCRIPT], env=env, capture_output=True, text=True, timeout=60)
    calls = log.read_text().splitlines() if log.exists() else []
    return proc, calls, time.monotonic() - started


DEPS = "-m playwright install-deps chromium"
BROWSER = "-m playwright install chromium"


def test_a_good_install_runs_each_part_once(tmp_path):
    proc, calls, _ = _run(tmp_path, "exit 0")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert calls == [DEPS, BROWSER]


def test_failed_system_packages_are_retried_once(tmp_path):
    first_deps_fails = (
        f'[ "$3" != install-deps ] || [ "$(grep -c install-deps "{tmp_path}/calls")" -ge 2 ]'
    )
    proc, calls, _ = _run(tmp_path, first_deps_fails)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert calls == [DEPS, DEPS, BROWSER]
    assert "system packages, attempt 1" in proc.stdout


def test_a_failed_browser_download_does_not_reinstall_the_packages(tmp_path):
    first_browser_fails = (
        f'[ "$3" != install ] || [ "$(grep -c "install chromium" "{tmp_path}/calls")" -ge 2 ]'
    )
    proc, calls, _ = _run(tmp_path, first_browser_fails)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert calls == [DEPS, BROWSER, BROWSER]


def test_a_hung_install_is_cut_off_and_fails_after_two_attempts(tmp_path):
    # each attempt limited to 0.02 min (1.2 s); the stub would sleep 30 s
    proc, calls, elapsed = _run(tmp_path, '[ "$3" != install-deps ] || sleep 30')
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert calls == [DEPS, DEPS]
    assert elapsed < 20, elapsed
    assert "not a test failure" in proc.stdout


def test_the_system_packages_run_under_a_root_owned_timeout():
    # `timeout` as the runner user cannot signal the root apt-get that sudo
    # starts; the timeout must itself run as root (review of #203)
    with open(SCRIPT, encoding="utf-8") as f:
        text = f.read()
    assert '"${as_root[@]}" timeout' in text and "as_root=(sudo -n)" in text


def test_no_workflow_installs_chromium_unbounded():
    for name in os.listdir(WORKFLOWS):
        with open(os.path.join(WORKFLOWS, name), encoding="utf-8") as f:
            text = f.read()
        assert "playwright install" not in text, f"{name}: use scripts/install_chromium.sh"
