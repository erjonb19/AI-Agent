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


def _stub(tmp_path, body):
    """A fake `python` that records each call and then runs `body`."""
    stub = tmp_path / "fake-python"
    stub.write_text(f"#!/usr/bin/env bash\necho call >> {tmp_path}/calls\n{body}\n")
    stub.chmod(0o755)
    return str(stub)


def _run(tmp_path, body, limit_min="0.02"):
    env = dict(os.environ, PYTHON=_stub(tmp_path, body), PLAYWRIGHT_INSTALL_ATTEMPT_MIN=limit_min)
    started = time.monotonic()
    proc = subprocess.run(["bash", SCRIPT], env=env, capture_output=True, text=True, timeout=60)
    calls = (tmp_path / "calls").read_text().count("call") if (tmp_path / "calls").exists() else 0
    return proc, calls, time.monotonic() - started


def test_a_good_install_runs_once(tmp_path):
    proc, calls, _ = _run(tmp_path, "exit 0")
    assert proc.returncode == 0 and calls == 1, proc.stdout + proc.stderr


def test_a_failed_attempt_is_retried_once(tmp_path):
    proc, calls, _ = _run(tmp_path, f'[ "$(wc -l < {tmp_path}/calls)" -ge 2 ]')
    assert proc.returncode == 0 and calls == 2, proc.stdout + proc.stderr
    assert "attempt 1 failed" in proc.stdout


def test_a_hung_install_is_cut_off_and_fails_after_two_attempts(tmp_path):
    # each attempt limited to 0.02 min (1.2 s); the stub would sleep 30 s
    proc, calls, elapsed = _run(tmp_path, "sleep 30")
    assert proc.returncode == 1 and calls == 2, proc.stdout + proc.stderr
    assert elapsed < 20, elapsed
    assert "not a test failure" in proc.stdout


def test_no_workflow_installs_chromium_unbounded():
    for name in os.listdir(WORKFLOWS):
        with open(os.path.join(WORKFLOWS, name), encoding="utf-8") as f:
            text = f.read()
        assert "playwright install" not in text, f"{name}: use scripts/install_chromium.sh"
