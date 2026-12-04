"""Audit item 44: main is protected, so the monthly data refresh proposes its
Gold as a PR instead of pushing to main, and a failed push or PR fails the
job (it used to fall through to "no changes to commit" and pass)."""

import os

import yaml

PATH = os.path.join(
    os.path.dirname(__file__), "..", "..", ".github", "workflows", "data-refresh.yml"
)


def _run_lines():
    with open(PATH, encoding="utf-8") as f:
        wf = yaml.safe_load(f)
    return [
        line.strip()
        for job in wf["jobs"].values()
        for step in job["steps"]
        for line in step.get("run", "").splitlines()
    ]


def test_the_refresh_opens_a_pr_and_never_pushes_to_main():
    lines = _run_lines()
    assert any(line.startswith("gh pr create --base main") for line in lines)
    pushes = [line for line in lines if line.startswith("git push")]
    assert pushes == ['git push origin "$branch"'], pushes


def test_a_failed_push_is_not_swallowed():
    lines = _run_lines()
    assert not any("git push" in line and "||" in line for line in lines), lines


# Backlog item 73: the refresh PR is opened with the workflow token, which
# starts no push runs, and dispatched runs did not satisfy branch protection
# (#195). So every workflow behind a required check must also run on a PR to
# main; then the PR's own runs report all of them.
WORKFLOWS = os.path.join(os.path.dirname(PATH))
REQUIRED_CHECK_WORKFLOWS = {
    "tests.yml": {"pytest", "secret-scan", "pip-audit"},
    "e2e.yml": {"ui-e2e"},
    "mcp-e2e.yml": {"mcp-e2e"},
    "eval-on-push.yml": {"quick-eval", "fhir-quick-eval"},
    "container.yml": {"image"},
    "codeql.yml": {"analyze"},
}


def _load(name):
    with open(os.path.join(WORKFLOWS, name), encoding="utf-8") as f:
        return yaml.safe_load(f)


def test_every_required_check_also_runs_on_a_pr_to_main():
    for name, jobs in REQUIRED_CHECK_WORKFLOWS.items():
        wf = _load(name)
        triggers = wf.get("on", wf.get(True))  # PyYAML reads `on:` as True
        pr = triggers.get("pull_request") if isinstance(triggers, dict) else None
        assert pr is not None, f"{name} has no pull_request trigger"
        assert pr.get("branches") == ["main"], (name, pr)
        assert jobs <= set(wf["jobs"]), (name, sorted(wf["jobs"]))


def test_the_refresh_no_longer_dispatches_workflows():
    assert not any(line.startswith("gh workflow run") for line in _run_lines())
    perms = _load("data-refresh.yml")["permissions"]
    assert "actions" not in perms, perms
