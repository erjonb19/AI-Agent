"""settings.Settings (backlog item 18, step 1a): one typed object for what app.py
reads from the environment, with the same defaults and parsing it had."""

import os
import re
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from settings import Settings, env_name  # noqa: E402

ROOT = os.path.join(os.path.dirname(__file__), "..", "..")


def test_defaults_are_what_app_py_used_before():
    s = Settings.from_env({})
    assert s.hospital_gold_db == "medallion/hospital_gold.duckdb"
    assert s.fhir_gold_db == "medallion/fhir_gold.duckdb"
    assert s.planner_schema == "hospital" and s.query_mode == "graph"
    assert (s.rate_limit_query, s.rate_limit_read, s.rate_limit_public) == (
        "20/minute",
        "60/minute",
        "60/minute",
    )
    assert s.rate_limit_storage == "memory://" and s.audit_log_dir == "logs"
    assert s.api_key is None and s.mcp_api_key is None and s.checkpoint_db is None
    assert not (s.allow_open_access or s.ui_prefill_key or s.agent_disabled or s.api_docs)
    assert s.replica_name == ""


def test_parsing_matches_the_old_reads():
    s = Settings.from_env(
        {
            "PLANNER_SCHEMA": "FHIR",
            "QUERY_MODE": " Single ",
            "ALLOW_OPEN_ACCESS": "Yes",
            "AGENT_DISABLED": "on",
            "UI_PREFILL_KEY": " true ",
            "API_DOCS": "0",
            "CHECKPOINT_DB": "",
            "AUDIT_LOG_DIR": "",
        }
    )
    assert s.planner_schema == "fhir" and s.query_mode == "single"
    assert s.allow_open_access and s.agent_disabled and s.ui_prefill_key and not s.api_docs
    assert s.checkpoint_db is None and s.audit_log_dir == ""  # "" still turns the audit log off
    # "on" counts only for the kill switch, as before
    assert not Settings.from_env({"ALLOW_OPEN_ACCESS": "on"}).allow_open_access


def test_secrets_never_show_in_a_printed_settings_object():
    s = Settings.from_env({"API_KEY": "sk-not-real-1", "MCP_API_KEY": "sk-not-real-2"})
    shown = repr(s) + str(s) + str(s.model_dump())
    assert "sk-not-real" not in shown
    assert s.secret("api_key") == "sk-not-real-1" and s.secret("mcp_api_key") == "sk-not-real-2"
    assert Settings.from_env({"API_KEY": ""}).secret("api_key") is None


def test_every_field_names_its_variable_and_meaning():
    for name, field in Settings.model_fields.items():
        assert field.description and field.description.startswith(env_name(name) + ":"), name


def test_settings_are_read_fresh_each_time(monkeypatch):
    monkeypatch.setenv("AGENT_DISABLED", "1")
    assert Settings.from_env().agent_disabled
    monkeypatch.setenv("AGENT_DISABLED", "0")
    assert not Settings.from_env().agent_disabled


def test_app_py_reads_the_environment_only_through_settings():
    src = open(os.path.join(ROOT, "app.py"), encoding="utf-8").read()
    reads = re.findall(r"os\.(?:environ\.get|getenv|environ\[)\(?([^,)\]]*)", src)
    assert reads == [], reads  # step 1b moved the last one (the run-slot limits)


@pytest.mark.parametrize(
    "raw, runs, wait",
    [
        (None, 4.0, 15.0),  # unset: the defaults
        ("2", 2.0, 2.0),
        ("2.7", 2.7, 2.7),  # app.py takes int() of the run count, as before
        ("", 4.0, 15.0),  # not a number
        ("x", 4.0, 15.0),
        ("0", 4.0, 0.0),  # below the minimum (1 run, 0 s)
        ("-1", 4.0, 15.0),
        ("nan", 4.0, 15.0),
    ],
)
def test_run_slot_limits_parse_as_before(raw, runs, wait):
    env = {} if raw is None else {"MAX_CONCURRENT_RUNS": raw, "RUN_QUEUE_WAIT_SEC": raw}
    s = Settings.from_env(env)
    assert (s.max_concurrent_runs, s.run_queue_wait_sec) == (runs, wait)


def test_allow_open_access_is_not_stripped_so_a_padded_value_stays_closed():
    """The auth switch keeps its old exact parsing (review of #197): only a bare
    1/true/yes opens it; padding means it was not set on purpose."""
    assert Settings.from_env({"ALLOW_OPEN_ACCESS": "true"}).allow_open_access
    for v in (" true", "true ", "yes\n", "on"):
        assert not Settings.from_env({"ALLOW_OPEN_ACCESS": v}).allow_open_access, repr(v)


# ---- step 1d: tracing.py and cost_tracker.py ------------------------------------


def test_observability_settings_keep_their_old_defaults_and_parsing():
    s = Settings.from_env({})
    assert (s.trace_db, s.trace_max_runs) == ("logs/traces.sqlite", "2000")
    assert s.planner_metrics_log == "logs/planner_metrics.jsonl"
    assert (s.metrics_log_max_bytes, s.metrics_log_keep) == (5_000_000, 2)
    s = Settings.from_env({"METRICS_LOG_MAX_BYTES": "-5", "METRICS_LOG_KEEP": "x"})
    assert (s.metrics_log_max_bytes, s.metrics_log_keep) == (0, 2)  # max(0, n); junk -> default
    s = Settings.from_env({"METRICS_LOG_MAX_BYTES": " 10 ", "TRACE_MAX_RUNS": "7"})
    assert (s.metrics_log_max_bytes, s.trace_max_runs) == (10, "7")


def test_a_bad_trace_max_runs_still_fails_at_startup(monkeypatch):
    """tracing.py did int(...) at import, so a bad value stopped the service; it
    still does, and only there: other reads (the per-request kill switch) are
    not affected by it."""
    import importlib

    import tracing

    monkeypatch.setenv("TRACE_MAX_RUNS", "lots")
    assert Settings.from_env().trace_max_runs == "lots"  # every other read still works
    with pytest.raises(ValueError):
        importlib.reload(tracing)
    monkeypatch.setenv("TRACE_MAX_RUNS", "2000")
    importlib.reload(tracing)  # leave the module as the other tests expect it


@pytest.mark.parametrize("module", ["tracing.py", "cost_tracker.py"])
def test_moved_modules_read_the_environment_only_through_settings(module):
    src = open(os.path.join(ROOT, module), encoding="utf-8").read()
    assert not re.findall(r"os\.(?:environ|getenv)", src), module


# ---- step 1e: trace_export.py ---------------------------------------------------


def test_otlp_settings_keep_their_old_parsing_and_hide_the_headers():
    s = Settings.from_env({})
    assert (s.trace_otlp_endpoint, s.trace_otlp_project, s.trace_otlp_headers) == ("", "", None)
    s = Settings.from_env(
        {
            "TRACE_OTLP_ENDPOINT": " http://localhost:6006/v1/traces ",
            "TRACE_OTLP_PROJECT": "  ",
            "TRACE_OTLP_HEADERS": "Authorization=Basic%20c2VjcmV0",
        }
    )
    assert s.trace_otlp_endpoint == "http://localhost:6006/v1/traces"  # stripped, as before
    assert s.trace_otlp_project == ""  # blank: trace_export uses its default project
    assert s.secret("trace_otlp_headers") == "Authorization=Basic%20c2VjcmV0"
    assert "c2VjcmV0" not in repr(s) and "c2VjcmV0" not in str(s.model_dump())


def test_trace_export_reads_the_environment_only_through_settings():
    src = open(os.path.join(ROOT, "trace_export.py"), encoding="utf-8").read()
    assert not re.findall(r"os\.(?:environ|getenv)", src)


# ---- step 1f: llm_cache.py ------------------------------------------------------


@pytest.mark.parametrize(
    "raw, on",
    [(None, True), ("1", True), ("", True), (" OFF ", False), ("0", False), ("no", False)],
)
def test_the_answer_cache_switch_parses_as_before(raw, on):
    env = {} if raw is None else {"LLM_CACHE": raw}
    assert Settings.from_env(env).llm_cache is on


def test_answer_cache_settings_keep_their_old_defaults(monkeypatch, tmp_path):
    import llm_cache

    s = Settings.from_env({})
    assert s.llm_cache_db == os.path.join("logs", "llm_cache.sqlite")
    assert s.llm_cache_ttl_sec == "86400"
    monkeypatch.setenv("LLM_CACHE_DB", str(tmp_path / "c.sqlite"))
    monkeypatch.setenv("LLM_CACHE_TTL_SEC", "60")
    c = llm_cache.LLMCache()
    assert (c.path, c.ttl) == (str(tmp_path / "c.sqlite"), 60.0)
    monkeypatch.setenv("LLM_CACHE_TTL_SEC", "soon")
    with pytest.raises(ValueError):  # parsed where the cache is made, as before
        llm_cache.LLMCache()
    assert Settings.from_env().llm_cache_ttl_sec == "soon"  # other reads are unaffected


def test_llm_cache_reads_the_environment_only_through_settings():
    src = open(os.path.join(ROOT, "llm_cache.py"), encoding="utf-8").read()
    assert not re.findall(r"os\.(?:environ|getenv)", src)


# ---- step 1g: versioning.py and auth_failures.py --------------------------------


def test_the_commit_variables_are_read_raw_and_in_the_old_order(monkeypatch):
    import versioning

    s = Settings.from_env({"GITHUB_SHA": " abc ", "GIT_COMMIT": "def"})
    assert (s.render_git_commit, s.github_sha, s.git_commit) == ("", " abc ", "def")
    versioning.git_commit.cache_clear()
    try:
        monkeypatch.setenv("RENDER_GIT_COMMIT", "   ")  # blank: skipped, as before
        monkeypatch.setenv("GITHUB_SHA", " " + "a" * 45 + " ")
        monkeypatch.setenv("GIT_COMMIT", "b" * 40)
        assert versioning.git_commit() == "a" * 40  # stripped, cut to 40
    finally:
        versioning.git_commit.cache_clear()


@pytest.mark.parametrize(
    "raw, n",
    [(None, 10), ("3", 3), (" 4 ", 4), ("0", 1), ("-2", 1), ("2.5", 10), ("x", 10), ("", 10)],
)
def test_auth_failure_counts_parse_as_before(raw, n):
    env = {} if raw is None else {"AUTH_FAILURES_PER_WINDOW": raw}
    assert Settings.from_env(env).auth_failures_per_window == n


def test_the_lockout_flag_is_not_stripped_as_before(monkeypatch):
    import auth_failures

    assert Settings.from_env({"AUTH_FAILURE_LOCKOUT": "TRUE"}).auth_failure_lockout
    assert not Settings.from_env({"AUTH_FAILURE_LOCKOUT": " true"}).auth_failure_lockout
    monkeypatch.setenv("AUTH_FAILURE_LOCKOUT", "yes")
    monkeypatch.setenv("AUTH_FAILURE_WINDOW_SEC", "60")
    t = auth_failures.AuthFailures()
    assert (t.lockout, t.window_sec, t.per_window) == (True, 60, 10)
    assert auth_failures.AuthFailures(lockout=False, per_window=2).per_window == 2


@pytest.mark.parametrize("module", ["versioning.py", "auth_failures.py"])
def test_step_1g_modules_read_the_environment_only_through_settings(module):
    src = open(os.path.join(ROOT, module), encoding="utf-8").read()
    assert not re.findall(r"os\.(?:environ|getenv)", src), module


# ---- step 1h: replay.py and feedback.py -----------------------------------------


def test_replay_settings_keep_their_old_parsing(monkeypatch, tmp_path):
    import replay

    s = Settings.from_env({})
    assert (s.replay_store, s.e2e_record) == (None, False)
    assert Settings.from_env({"REPLAY_STORE": ""}).replay_store == ""  # empty stays empty
    for raw, on in (("1", True), (" 1", False), ("true", False), ("0", False)):
        assert Settings.from_env({"E2E_RECORD": raw}).e2e_record is on, raw
    monkeypatch.delenv("REPLAY_STORE", raising=False)
    monkeypatch.delenv("E2E_RECORD", raising=False)
    assert replay.ReplayStore.from_env().path == replay.DEFAULT_STORE
    monkeypatch.setenv("REPLAY_STORE", str(tmp_path / "r.json"))
    monkeypatch.setenv("E2E_RECORD", "1")
    r = replay.ReplayStore.from_env()
    assert (r.path, r.record) == (str(tmp_path / "r.json"), True)


@pytest.mark.parametrize(
    "raw, days", [(None, 90), ("30", 30), (" 7 ", 7), ("0", 0), ("-1", -1), ("x", 90), ("1.5", 90)]
)
def test_feedback_retention_parses_as_before(raw, days, monkeypatch):
    import feedback

    env = {} if raw is None else {"FEEDBACK_RETENTION_DAYS": raw}
    assert Settings.from_env(env).feedback_retention_days == days
    if raw is None:
        monkeypatch.delenv("FEEDBACK_RETENTION_DAYS", raising=False)
    else:
        monkeypatch.setenv("FEEDBACK_RETENTION_DAYS", raw)
    assert feedback.retention_days() == days
    assert Settings.from_env({}).feedback_db == "logs/feedback.sqlite"


@pytest.mark.parametrize("module", ["replay.py", "feedback.py"])
def test_step_1h_modules_read_the_environment_only_through_settings(module):
    src = open(os.path.join(ROOT, module), encoding="utf-8").read()
    assert not re.findall(r"os\.(?:environ|getenv)", src), module


# ---- step 1i: approval.py --------------------------------------------------------


@pytest.mark.parametrize(
    "raw, days", [(None, 90), ("30", 30), ("0", 0), ("-5", -5), (" 9 ", 9), ("x", 90), ("2.5", 90)]
)
def test_approval_settings_keep_their_old_parsing(raw, days):
    env = {} if raw is None else {"APPROVAL_RETENTION_DAYS": raw}
    s = Settings.from_env(env)
    assert s.approval_retention_days == days
    assert s.approvals_db == "logs/approvals.sqlite"


def test_approval_py_reads_the_environment_only_through_settings():
    src = open(os.path.join(ROOT, "approval.py"), encoding="utf-8").read()
    assert not re.findall(r"os\.(?:environ|getenv)", src)


# ---- step 1j: state_db.py and audit_store.py ------------------------------------


def test_state_db_url_is_a_hidden_secret_read_as_before(monkeypatch):
    import state_db

    url = "postgresql://u:" + "not-a-real-pw" + "@db.example.invalid/x"  # built, so no literal URL
    s = Settings.from_env({"STATE_DB_URL": "  " + url + "  "})
    assert "not-a-real-pw" not in repr(s) and "not-a-real-pw" not in str(s.model_dump())
    for raw, want in ((None, ""), ("", ""), ("   ", ""), ("  " + url + "  ", url)):
        if raw is None:
            monkeypatch.delenv("STATE_DB_URL", raising=False)
        else:
            monkeypatch.setenv("STATE_DB_URL", raw)
        assert state_db.url() == want, repr(raw)


@pytest.mark.parametrize(
    "raw, secs", [(None, 5), ("10", 10), (" 3 ", 3), ("0", 1), ("-4", 1), ("1.5", 5), ("x", 5)]
)
def test_state_db_connect_timeout_parses_as_before(raw, secs, monkeypatch):
    import state_db

    if raw is None:
        monkeypatch.delenv("STATE_DB_CONNECT_TIMEOUT", raising=False)
    else:
        monkeypatch.setenv("STATE_DB_CONNECT_TIMEOUT", raw)
    assert state_db.connect_timeout() == secs


def test_tls_settings_keep_their_old_parsing(monkeypatch):
    import state_db

    remote = "postgresql://u@db.example.invalid/x"
    monkeypatch.delenv("PGSSLMODE", raising=False)
    monkeypatch.setenv("STATE_DB_SSLMODE", " Verify-Full ")
    assert state_db.tls_kwargs(remote) == {"sslmode": "verify-full"}
    monkeypatch.setenv("STATE_DB_SSLMODE", "disable")  # never weaker than require
    assert state_db.tls_kwargs(remote) == {"sslmode": "require"}
    monkeypatch.setenv("PGSSLMODE", "require")  # libpq's own setting wins
    assert state_db.tls_kwargs(remote) == {}


def test_audit_db_switch_parses_as_before(monkeypatch):
    import audit_store

    monkeypatch.setenv("STATE_DB_URL", "postgresql://u@db.example.invalid/x")
    for raw, on in ((None, True), (" 0 ", False), ("0", False), ("1", True), ("", True)):
        if raw is None:
            monkeypatch.delenv("AUDIT_DB", raising=False)
        else:
            monkeypatch.setenv("AUDIT_DB", raw)
        assert audit_store.enabled() is on, repr(raw)


@pytest.mark.parametrize("module", ["state_db.py", "audit_store.py"])
def test_step_1j_modules_read_the_environment_only_through_settings(module):
    src = open(os.path.join(ROOT, module), encoding="utf-8").read()
    assert not re.findall(r"os\.(?:environ|getenv)", src), module


# ---- step 1k: llm_budget.py and user_keys.py ------------------------------------


@pytest.mark.parametrize(
    "raw, want",
    [
        (None, 300.0),
        ("10", 10.0),
        ("0", 0.0),
        ("-1", 300.0),
        ("2.5", 2.5),
        ("x", 300.0),
        ("nan", 300.0),
        (" 7 ", 7.0),
    ],
)
def test_daily_run_cap_parses_as_before(raw, want):
    env = {} if raw is None else {"LLM_DAILY_RUNS": raw}
    assert Settings.from_env(env).llm_daily_runs == want


def test_budget_caps_reach_the_budget_objects(monkeypatch, tmp_path):
    import llm_budget

    monkeypatch.setenv("LLM_DAILY_RUNS", "12.9")  # int() of it, as before
    monkeypatch.setenv("LLM_DAILY_USD", "-3")  # negative: the default, as before
    monkeypatch.setenv("LLM_KEY_DAILY_RUNS", "x")
    monkeypatch.setenv("LLM_KEY_DAILY_USD", "0.5")
    b = llm_budget.DailyBudget(store_path=str(tmp_path / "b.sqlite"))
    assert (b.max_runs, b.max_usd) == (12, 1.0)
    k = llm_budget.KeyBudget(store_path=str(tmp_path / "k.sqlite"))
    assert (k.max_runs, k.max_usd) == (50, 0.5)
    assert llm_budget.DailyBudget(max_runs=3, max_usd=0.1).max_runs == 3  # arguments win


def test_key_store_settings_keep_their_old_defaults():
    s = Settings.from_env({})
    assert s.keys_db == "logs/api_keys.sqlite"
    assert s.llm_budget_db == "logs/llm_budget.sqlite"
    assert s.key_dir == os.path.join(os.path.expanduser("~"), ".gca", "keys")
    assert Settings.from_env({"KEY_DIR": ""}).key_dir == ""  # an empty value stays empty


@pytest.mark.parametrize("module", ["llm_budget.py", "user_keys.py"])
def test_step_1k_modules_read_the_environment_only_through_settings(module):
    src = open(os.path.join(ROOT, module), encoding="utf-8").read()
    assert not re.findall(r"os\.(?:environ|getenv)", src), module


# ---- step 1l: nl_to_sql_planner.py and critic.py --------------------------------


@pytest.mark.parametrize(
    "raw, on", [(None, True), ("1", True), ("", True), (" OFF ", False), ("No", False), ("x", True)]
)
def test_critic_switches_parse_as_before(raw, on, monkeypatch):
    import critic

    for name in ("CRITIC_ENABLED", "CRITIC_ROUTING"):
        if raw is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, raw)
    assert critic.enabled() is on and critic.routing() is on


@pytest.mark.parametrize(
    "raw, secs", [(None, 0.0), ("", 0.0), ("5", 5.0), ("0.5", 0.5), ("-2", -2.0), ("x", 0.0)]
)
def test_planner_pacing_parses_as_before(raw, secs):
    env = {} if raw is None else {"PLANNER_MIN_INTERVAL_SEC": raw}
    assert Settings.from_env(env).planner_min_interval_sec == secs


def test_planner_switches_keep_their_old_meaning():
    s = Settings.from_env({})
    assert (s.planner_provider, s.planner_fallback, s.replay_source_provider) == ("", None, None)
    assert (s.gemini_model, s.anthropic_model, s.xai_model) == (
        "gemini-flash-lite-latest",
        "claude-haiku-5-5",
        "grok-3",
    )
    assert s.allow_replay is False
    assert Settings.from_env({"PLANNER_FALLBACK": ""}).planner_fallback == ""  # "" stays: off
    assert Settings.from_env({"ALLOW_REPLAY": "true"}).allow_replay is False  # exactly "1"
    assert Settings.from_env({"PLANNER_PROVIDER": ""}).planner_provider == ""  # -> gemini


def test_the_fallback_reads_the_setting_and_an_argument_still_wins(monkeypatch):
    import nl_to_sql_planner as p

    planner = p.NLToSQLPlanner.__new__(p.NLToSQLPlanner)
    planner.provider = "gemini"
    monkeypatch.setenv("PLANNER_FALLBACK", "off")
    assert planner._pick_fallback(None) is None
    monkeypatch.setenv("PLANNER_FALLBACK", "nonsense")
    with pytest.raises(SystemExit):
        planner._pick_fallback(None)
    assert planner._pick_fallback("none") is None  # the argument wins over the setting


@pytest.mark.parametrize("module", ["critic.py"])
def test_step_1l_modules_read_the_environment_only_through_settings(module):
    src = open(os.path.join(ROOT, module), encoding="utf-8").read()
    assert not re.findall(r"os\.(?:environ|getenv)", src), module


def test_the_planner_reads_the_environment_only_through_settings():
    """Step 1m moved the provider API keys, the planner's last direct reads."""
    src = open(os.path.join(ROOT, "nl_to_sql_planner.py"), encoding="utf-8").read()
    code = "\n".join(line.split("#", 1)[0] for line in src.splitlines())  # not comments
    assert not re.findall(r"os\.(?:environ|getenv)", code)


# ---- step 1m: the provider API keys ---------------------------------------------

_FAKE = "unit-test-" + "not-a-key"  # built, so no key-shaped literal is committed


@pytest.mark.parametrize(
    "env_name", ["GEMINI_API_KEY", "GROQ_API_KEY", "XAI_API_KEY", "ANTHROPIC_API_KEY"]
)
def test_provider_keys_are_hidden_secrets_read_by_their_env_name(env_name):
    s = Settings.from_env({env_name: _FAKE})
    assert s.env_secret(env_name) == _FAKE
    assert _FAKE not in repr(s) and _FAKE not in str(s.model_dump())
    assert Settings.from_env({env_name: ""}).env_secret(env_name) is None  # empty: not set
    assert Settings.from_env({}).env_secret(env_name) is None


@pytest.mark.parametrize(
    "name",
    [
        "PLANNER_PROVIDER",
        "NO_SUCH_KEY",
        "",
        "__class__",
        "model_fields",
        "API_KEY",
        "MCP_API_KEY",
        "STATE_DB_URL",
        "TRACE_OTLP_HEADERS",
        "gemini_api_key",
    ],
)
def test_env_secret_gives_only_the_four_provider_keys(name):
    """Review of #218: not other settings, not other secrets, not another spelling."""
    with pytest.raises(KeyError):
        Settings.from_env({name.upper() or "X": _FAKE}).env_secret(name)


def test_a_planner_without_its_key_still_refuses_to_start(monkeypatch):
    import nl_to_sql_planner as p

    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    with pytest.raises(SystemExit, match="set GEMINI_API_KEY in your environment first"):
        p.NLToSQLPlanner(provider="gemini", fallback="none")


def test_a_fallback_without_its_key_is_off_as_before(monkeypatch):
    import nl_to_sql_planner as p

    planner = p.NLToSQLPlanner.__new__(p.NLToSQLPlanner)
    planner.provider = "gemini"
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    assert planner._pick_fallback("groq") is None
    monkeypatch.setenv("GROQ_API_KEY", _FAKE)
    assert planner._pick_fallback("groq") == "groq"


# ---- step 1n: eval_harness.py and scheduled_runs.py -----------------------------


@pytest.mark.parametrize(
    "raw, runs",
    [(None, None), ("", None), ("3", 3), (" 2 ", 2), ("0", 0), ("x", None), ("1.5", None)],
)
def test_eval_runs_parses_as_before(raw, runs):
    """None keeps the --runs value, as the old `if EVAL_RUNS: try int()` did."""
    env = {} if raw is None else {"EVAL_RUNS": raw}
    assert Settings.from_env(env).eval_runs == runs


def test_eval_settings_keep_their_old_parsing():
    s = Settings.from_env({})
    assert (s.eval_dataset, s.eval_out_dir, s.eval_subset, s.eval_cases) == (
        "hospital",
        "eval_runs",
        False,
        "",
    )
    s = Settings.from_env({"EVAL_DATASET": "FHIR", "EVAL_SUBSET": "true", "EVAL_CASES": " a,b "})
    assert (s.eval_dataset, s.eval_subset, s.eval_cases) == ("fhir", False, "a,b")
    assert Settings.from_env({"EVAL_SUBSET": "1"}).eval_subset is True
    gh = Settings.from_env({"GITHUB_RUN_ID": "7"})
    assert (gh.github_run_id, gh.github_server_url, gh.github_repository) == (
        "7",
        "https://github.com",
        None,
    )
    assert Settings.from_env({}).scheduled_runs_db == "logs/scheduled_runs.sqlite"


@pytest.mark.parametrize("module", ["eval_harness.py", "scheduled_runs.py"])
def test_the_evals_read_the_environment_only_through_settings(module):
    """They still WRITE variables for the planner they import (by design), and two
    reads wait on the owner (HOSPITAL_GOLD_DB's dataset default in eval_harness,
    PLANNER_PROVIDER's unset-vs-empty --provider default): see BACKLOG item 18."""
    src = open(os.path.join(ROOT, module), encoding="utf-8").read()
    code = "\n".join(line.split("#", 1)[0] for line in src.splitlines())
    reads = re.findall(r"os\.(?:getenv|environ\.get)\(([^,)]*)", code)
    reads += re.findall(r"os\.environ\[([^\]]+)\](?!\s*=)", code)
    allowed = {
        "eval_harness.py": ['"HOSPITAL_GOLD_DB"', '"PLANNER_PROVIDER"'],
        "scheduled_runs.py": ['"PLANNER_PROVIDER"'],
    }[module]
    assert reads == allowed, reads
