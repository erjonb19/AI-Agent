"""One typed settings object (backlog item 18, step 1a; docs/plans/package-layout.md).

Every setting the API reads, with its type, default and meaning, in one place,
instead of `os.environ.get(...)` scattered through the modules. A plain pydantic
model filled by `from_env()` (owner's decision 5, 2026-12-04: no new dependency;
pydantic-settings is not installed).

    from settings import Settings
    s = Settings.from_env()          # reads the environment NOW
    s.query_mode, s.rate_limit_query, ...

`from_env()` reads the environment each time it is called and caches nothing, so
a test that sets a variable and reloads a module, or a switch read on every
request (AGENT_DISABLED), sees the new value. Steps 1a and 1b moved all of
app.py's reads here, step 1d tracing.py's and cost_tracker.py's, step 1e trace_export.py's, step 1f llm_cache.py's, step 1g versioning.py's and auth_failures.py's, step 1h replay.py's and feedback.py's, step 1i approval.py's, step 1j state_db.py's and audit_store.py's, step 1k llm_budget.py's and user_keys.py's, step 1l the planner's and critic.py's, step 1m the provider API keys, step 1n the evals' (except two reads left for the owner); the other modules follow in later PRs, one at a time (package-layout
plan, "Order").

Secrets (API_KEY, MCP_API_KEY, STATE_DB_URL, TRACE_OTLP_HEADERS and the four provider
API keys) are held as pydantic `SecretStr`, so a Settings
object printed, logged or put in a traceback shows `**********`, never a key.
"""

from __future__ import annotations

import os
from typing import Mapping, Optional

from pydantic import BaseModel, ConfigDict, Field, SecretStr

_TRUE = {"1", "true", "yes"}
_TRUE_ON = _TRUE | {"on"}


def _flag(
    env: Mapping[str, str], name: str, true_values: set[str] = _TRUE, strip: bool = True
) -> bool:
    v = env.get(name, "")
    return (v.strip() if strip else v).lower() in true_values


def _number(env: Mapping[str, str], name: str, default: float, minimum: float) -> float:
    """A number, or `default` when it is unset, not a number, or below `minimum`
    (app.py's old `_env_number`, unchanged)."""
    try:
        v = float(env.get(name, default))
    except ValueError:
        return default
    return v if v >= minimum else default


def _nonneg_int(env: Mapping[str, str], name: str, default: int) -> int:
    """A whole number of 0 or more, or `default` when it is not one
    (cost_tracker's old `_int_env`, unchanged)."""
    try:
        return max(0, int(env.get(name, default)))
    except ValueError:
        return default


def _int_at_least(env: Mapping[str, str], name: str, default: int, minimum: int) -> int:
    """A whole number raised to `minimum`, or `default` when it is not one
    (auth_failures.py's old `_int_env`, unchanged)."""
    try:
        return max(minimum, int(env.get(name, default)))
    except ValueError:
        return default


def _int_or(env: Mapping[str, str], name: str, default: int) -> int:
    """A whole number (any sign), or `default` when it is not one
    (feedback.py's old retention_days(), unchanged)."""
    try:
        return int(env.get(name, str(default)))
    except ValueError:
        return default


def _float_or_zero(env: Mapping[str, str], name: str) -> float:
    """A number, or 0 when unset, empty or not a number (nl_to_sql_planner's
    old pacing read, unchanged)."""
    try:
        return float(env.get(name, "0") or 0)
    except ValueError:
        return 0.0


def _on_unless_off(env: Mapping[str, str], name: str) -> bool:
    """On unless 0/false/no/off (stripped, any case); critic.py's old read."""
    return env.get(name, "1").strip().lower() not in {"0", "false", "no", "off"}


def _int_or_none(env: Mapping[str, str], name: str) -> Optional[int]:
    """A whole number, or None when unset, empty or not one (eval_harness.py's old
    EVAL_RUNS read: the --runs value stays)."""
    try:
        return int(env.get(name) or "")
    except ValueError:
        return None


def _secret(env: Mapping[str, str], name: str) -> Optional[SecretStr]:
    v = env.get(name)
    return SecretStr(v) if v else None


_PROVIDER_KEYS = frozenset({"GEMINI_API_KEY", "GROQ_API_KEY", "XAI_API_KEY", "ANTHROPIC_API_KEY"})


class Settings(BaseModel):
    """The API's settings. Field docs are the one-line meaning; the env name is
    the field name in upper case unless `alias` says otherwise."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    # ---- data ----------------------------------------------------------
    hospital_gold_db: str = Field(
        "medallion/hospital_gold.duckdb",
        description="HOSPITAL_GOLD_DB: the hospital Gold DuckDB file",
    )
    fhir_gold_db: str = Field(
        "medallion/fhir_gold.duckdb",
        description="FHIR_GOLD_DB: the FHIR Gold DuckDB file (optional)",
    )
    planner_schema: str = Field(
        "hospital", description="PLANNER_SCHEMA: the default dataset (lower-cased)"
    )
    # ---- auth ----------------------------------------------------------
    api_key: Optional[SecretStr] = Field(None, description="API_KEY: the owner's admin key")
    mcp_api_key: Optional[SecretStr] = Field(
        None, description="MCP_API_KEY: the shared MCP key (never falls back to API_KEY)"
    )
    allow_open_access: bool = Field(
        False, description="ALLOW_OPEN_ACCESS: run with no API_KEY (local dev only)"
    )
    ui_prefill_key: bool = Field(
        False, description="UI_PREFILL_KEY: the UI may prefill the key (E2E / local only)"
    )
    # ---- limits --------------------------------------------------------
    rate_limit_query: str = Field("20/minute", description="RATE_LIMIT_QUERY: LLM-backed routes")
    rate_limit_read: str = Field("60/minute", description="RATE_LIMIT_READ: cheap reads")
    rate_limit_public: str = Field(
        "60/minute", description="RATE_LIMIT_PUBLIC: /public/findings per client"
    )
    rate_limit_storage: str = Field(
        "memory://", description="RATE_LIMIT_STORAGE: slowapi's storage URI"
    )
    max_concurrent_runs: float = Field(
        4, description="MAX_CONCURRENT_RUNS: model-calling runs at once (at least 1)"
    )
    run_queue_wait_sec: float = Field(
        15, description="RUN_QUEUE_WAIT_SEC: wait for a run slot before 429 (at least 0)"
    )
    # ---- agent ---------------------------------------------------------
    query_mode: str = Field("graph", description="QUERY_MODE: graph | single (lower-cased)")
    agent_disabled: bool = Field(
        False, description="AGENT_DISABLED: the kill switch, read on every request"
    )
    checkpoint_db: Optional[str] = Field(
        None, description="CHECKPOINT_DB: the /query graph's SQLite checkpoints"
    )
    # ---- observability (step 1d: tracing.py, cost_tracker.py) -----------
    trace_db: str = Field("logs/traces.sqlite", description="TRACE_DB: the SQLite trace store")
    trace_max_runs: str = Field(
        "2000",
        description="TRACE_MAX_RUNS: newest traces kept (raw; tracing.py parses it, so a bad "
        "value stops the service at startup without breaking every other read)",
    )
    planner_metrics_log: str = Field(
        "logs/planner_metrics.jsonl",
        description="PLANNER_METRICS_LOG: the per-call cost and latency log",
    )
    metrics_log_max_bytes: int = Field(
        5_000_000, description="METRICS_LOG_MAX_BYTES: rotate the metrics log past this size"
    )
    metrics_log_keep: int = Field(2, description="METRICS_LOG_KEEP: rotated metrics logs kept")
    trace_otlp_endpoint: str = Field(
        "", description="TRACE_OTLP_ENDPOINT: mirror traces over OTLP here (unset: off)"
    )
    trace_otlp_project: str = Field(
        "", description="TRACE_OTLP_PROJECT: project name sent with them (unset: the default)"
    )
    trace_otlp_headers: Optional[SecretStr] = Field(
        None, description="TRACE_OTLP_HEADERS: auth headers for a hosted backend (a secret)"
    )
    # ---- answer cache (step 1f: llm_cache.py) ----------------------------
    llm_cache: bool = Field(
        True, description="LLM_CACHE: cache the model's text (0/false/no/off: off)"
    )
    llm_cache_db: str = Field(
        "logs/llm_cache.sqlite", description="LLM_CACHE_DB: the answer cache's SQLite file"
    )
    llm_cache_ttl_sec: str = Field(
        "86400",
        description="LLM_CACHE_TTL_SEC: how long an entry lives (raw; llm_cache.py parses it)",
    )
    # ---- version on every answer (step 1g: versioning.py) ----------------
    render_git_commit: str = Field("", description="RENDER_GIT_COMMIT: the commit (Render sets it)")
    github_sha: str = Field("", description="GITHUB_SHA: the commit (GitHub Actions sets it)")
    git_commit: str = Field(
        "", description="GIT_COMMIT: the commit (anything else, e.g. the image)"
    )
    # ---- failed-key throttle (step 1g: auth_failures.py) ------------------
    auth_failures_per_window: int = Field(
        10, description="AUTH_FAILURES_PER_WINDOW: refused keys per client before 429 (at least 1)"
    )
    auth_failure_window_sec: int = Field(
        300, description="AUTH_FAILURE_WINDOW_SEC: the counting window (at least 1)"
    )
    auth_failure_lockout: bool = Field(
        False, description="AUTH_FAILURE_LOCKOUT: also refuse a good key while throttled"
    )
    # ---- recorded answers (step 1h: replay.py) ----------------------------
    replay_store: Optional[str] = Field(
        None, description="REPLAY_STORE: recorded model answers (unset: the committed E2E store)"
    )
    e2e_record: bool = Field(False, description="E2E_RECORD: 1 records misses instead of failing")
    # ---- answer ratings (step 1h: feedback.py) ----------------------------
    feedback_db: str = Field(
        "logs/feedback.sqlite", description="FEEDBACK_DB: ratings file when STATE_DB_URL is unset"
    )
    feedback_retention_days: int = Field(
        90, description="FEEDBACK_RETENTION_DAYS: ratings kept (0 or less: forever)"
    )
    # ---- approval queue (step 1i: approval.py) ----------------------------
    approvals_db: str = Field(
        "logs/approvals.sqlite",
        description="APPROVALS_DB: the queue's file when STATE_DB_URL is unset",
    )
    approval_retention_days: int = Field(
        90, description="APPROVAL_RETENTION_DAYS: decided items kept (0 or less: forever)"
    )
    # ---- state store (step 1j: state_db.py, audit_store.py) -------------
    state_db_url: Optional[SecretStr] = Field(
        None, description="STATE_DB_URL: Postgres for durable state (a secret; unset: SQLite)"
    )
    pgsslmode: str = Field("", description="PGSSLMODE: libpq's own TLS mode, if set")
    state_db_sslmode: str = Field(
        "", description="STATE_DB_SSLMODE: a stronger TLS mode (verify-ca, verify-full)"
    )
    state_db_connect_timeout: int = Field(
        5, description="STATE_DB_CONNECT_TIMEOUT: seconds to wait for Postgres (at least 1)"
    )
    audit_db: str = Field("auto", description="AUDIT_DB: 0 turns the audit table off")
    # ---- model budget and per-user keys (step 1k: llm_budget.py, user_keys.py)
    llm_budget_db: str = Field(
        "logs/llm_budget.sqlite",
        description="LLM_BUDGET_DB: budget file when STATE_DB_URL is unset",
    )
    llm_daily_runs: float = Field(300, description="LLM_DAILY_RUNS: model runs per UTC day (0+)")
    llm_daily_usd: float = Field(
        1.0, description="LLM_DAILY_USD: estimated model spend per day (0+)"
    )
    llm_key_daily_runs: float = Field(
        50, description="LLM_KEY_DAILY_RUNS: model runs per user key per day (0+)"
    )
    llm_key_daily_usd: float = Field(
        0.25, description="LLM_KEY_DAILY_USD: estimated spend per user key per day (0+)"
    )
    keys_db: str = Field(
        "logs/api_keys.sqlite", description="KEYS_DB: per-user keys file when STATE_DB_URL is unset"
    )
    key_dir: str = Field("", description="KEY_DIR: where user_keys.py writes a new key's file")
    # ---- planner and critic (step 1l: nl_to_sql_planner.py, critic.py) ---
    planner_provider: str = Field(
        "", description="PLANNER_PROVIDER: who writes the SQL (unset or empty: gemini)"
    )
    planner_fallback: Optional[str] = Field(
        None, description="PLANNER_FALLBACK: retry provider (unset: groq; none/off/0: off)"
    )
    planner_min_interval_sec: float = Field(
        0.0, description="PLANNER_MIN_INTERVAL_SEC: least seconds between model calls"
    )
    gemini_model: str = Field(
        "gemini-flash-lite-latest", description="GEMINI_MODEL: the Gemini model"
    )
    anthropic_model: str = Field(
        "claude-haiku-5-5", description="ANTHROPIC_MODEL: the Anthropic model"
    )
    xai_model: str = Field("grok-3", description="XAI_MODEL: the xAI model")
    allow_replay: bool = Field(
        False, description="ALLOW_REPLAY: 1 lets PLANNER_PROVIDER=replay start (tests only)"
    )
    replay_source_provider: Optional[str] = Field(
        None, description="REPLAY_SOURCE_PROVIDER: the provider that answers record-mode misses"
    )
    critic_enabled: bool = Field(True, description="CRITIC_ENABLED: 0/false/no/off removes it")
    critic_routing: bool = Field(
        True, description="CRITIC_ROUTING: 0/false/no/off records only, never re-plans"
    )
    # ---- provider API keys (step 1m: nl_to_sql_planner.py); secrets -------
    gemini_api_key: Optional[SecretStr] = Field(None, description="GEMINI_API_KEY: Gemini's key")
    groq_api_key: Optional[SecretStr] = Field(None, description="GROQ_API_KEY: Groq's key")
    xai_api_key: Optional[SecretStr] = Field(None, description="XAI_API_KEY: xAI's key")
    anthropic_api_key: Optional[SecretStr] = Field(
        None, description="ANTHROPIC_API_KEY: Anthropic's key"
    )
    # ---- evals (step 1n: eval_harness.py, scheduled_runs.py) -------------
    eval_dataset: str = Field(
        "hospital", description="EVAL_DATASET: hospital | fhir | adversarial (lower-cased)"
    )
    eval_out_dir: str = Field("eval_runs", description="EVAL_OUT_DIR: where eval reports go")
    eval_runs: Optional[int] = Field(
        None, description="EVAL_RUNS: runs per case (unset or not a number: --runs)"
    )
    eval_subset: bool = Field(False, description="EVAL_SUBSET: 1 runs the tagged quick subset")
    eval_cases: str = Field("", description="EVAL_CASES: comma-separated case ids to run alone")
    scheduled_runs_db: str = Field(
        "logs/scheduled_runs.sqlite", description="SCHEDULED_RUNS_DB: standing-question history"
    )
    github_run_id: Optional[str] = Field(None, description="GITHUB_RUN_ID: set by Actions")
    github_server_url: str = Field(
        "https://github.com", description="GITHUB_SERVER_URL: set by Actions"
    )
    github_repository: Optional[str] = Field(None, description="GITHUB_REPOSITORY: set by Actions")
    github_step_summary: Optional[str] = Field(
        None, description="GITHUB_STEP_SUMMARY: set by Actions (the job summary file)"
    )
    # ---- service -------------------------------------------------------
    audit_log_dir: str = Field("logs", description='AUDIT_LOG_DIR: JSONL audit folder ("" = off)')
    api_docs: bool = Field(False, description="API_DOCS: serve /docs and /openapi.json")
    replica_name: str = Field(
        "", description="REPLICA_NAME: X-Served-By header (two-replica runs; unset on the deploy)"
    )

    @classmethod
    def from_env(cls, env: Optional[Mapping[str, str]] = None) -> "Settings":
        """Read every setting from `env` (default: os.environ), now."""
        e = os.environ if env is None else env
        return cls(
            hospital_gold_db=e.get("HOSPITAL_GOLD_DB", "medallion/hospital_gold.duckdb"),
            fhir_gold_db=e.get("FHIR_GOLD_DB", "medallion/fhir_gold.duckdb"),
            planner_schema=e.get("PLANNER_SCHEMA", "hospital").lower(),
            api_key=_secret(e, "API_KEY"),
            mcp_api_key=_secret(e, "MCP_API_KEY"),
            # NOT stripped, exactly as app.py read it: " true" must still refuse to
            # start rather than run with no auth (review of #197)
            allow_open_access=_flag(e, "ALLOW_OPEN_ACCESS", strip=False),
            ui_prefill_key=_flag(e, "UI_PREFILL_KEY"),
            rate_limit_query=e.get("RATE_LIMIT_QUERY", "20/minute"),
            rate_limit_read=e.get("RATE_LIMIT_READ", "60/minute"),
            rate_limit_public=e.get("RATE_LIMIT_PUBLIC", "60/minute"),
            rate_limit_storage=e.get("RATE_LIMIT_STORAGE", "memory://"),
            max_concurrent_runs=_number(e, "MAX_CONCURRENT_RUNS", 4, 1),
            run_queue_wait_sec=_number(e, "RUN_QUEUE_WAIT_SEC", 15, 0),
            query_mode=e.get("QUERY_MODE", "graph").strip().lower(),
            agent_disabled=_flag(e, "AGENT_DISABLED", _TRUE_ON),
            checkpoint_db=e.get("CHECKPOINT_DB") or None,
            audit_log_dir=e.get("AUDIT_LOG_DIR", "logs"),
            api_docs=_flag(e, "API_DOCS"),
            replica_name=e.get("REPLICA_NAME", ""),
            trace_db=e.get("TRACE_DB", "logs/traces.sqlite"),
            trace_max_runs=e.get("TRACE_MAX_RUNS", "2000"),
            planner_metrics_log=e.get("PLANNER_METRICS_LOG", "logs/planner_metrics.jsonl"),
            metrics_log_max_bytes=_nonneg_int(e, "METRICS_LOG_MAX_BYTES", 5_000_000),
            metrics_log_keep=_nonneg_int(e, "METRICS_LOG_KEEP", 2),
            trace_otlp_endpoint=e.get("TRACE_OTLP_ENDPOINT", "").strip(),
            trace_otlp_project=e.get("TRACE_OTLP_PROJECT", "").strip(),
            trace_otlp_headers=_secret(e, "TRACE_OTLP_HEADERS"),
            llm_cache=e.get("LLM_CACHE", "1").strip().lower() not in ("0", "false", "no", "off"),
            llm_cache_db=e.get("LLM_CACHE_DB", os.path.join("logs", "llm_cache.sqlite")),
            llm_cache_ttl_sec=e.get("LLM_CACHE_TTL_SEC", "86400"),
            render_git_commit=e.get("RENDER_GIT_COMMIT") or "",
            github_sha=e.get("GITHUB_SHA") or "",
            git_commit=e.get("GIT_COMMIT") or "",
            auth_failures_per_window=_int_at_least(e, "AUTH_FAILURES_PER_WINDOW", 10, 1),
            auth_failure_window_sec=_int_at_least(e, "AUTH_FAILURE_WINDOW_SEC", 300, 1),
            # lower-cased, NOT stripped, exactly as auth_failures.py read it
            auth_failure_lockout=_flag(e, "AUTH_FAILURE_LOCKOUT", strip=False),
            # None when unset: an empty REPLAY_STORE stays "", as replay.py read it
            replay_store=e.get("REPLAY_STORE"),
            e2e_record=e.get("E2E_RECORD") == "1",  # exactly "1", as before
            feedback_db=e.get("FEEDBACK_DB", "logs/feedback.sqlite"),
            feedback_retention_days=_int_or(e, "FEEDBACK_RETENTION_DAYS", 90),
            approvals_db=e.get("APPROVALS_DB", "logs/approvals.sqlite"),
            approval_retention_days=_int_or(e, "APPROVAL_RETENTION_DAYS", 90),
            state_db_url=_secret(e, "STATE_DB_URL"),  # state_db.url() strips it, as before
            pgsslmode=e.get("PGSSLMODE") or "",  # only its truthiness is used
            state_db_sslmode=e.get("STATE_DB_SSLMODE", "").strip().lower(),
            state_db_connect_timeout=_int_at_least(e, "STATE_DB_CONNECT_TIMEOUT", 5, 1),
            audit_db=e.get("AUDIT_DB", "auto").strip(),
            llm_budget_db=e.get("LLM_BUDGET_DB", "logs/llm_budget.sqlite"),
            planner_provider=e.get("PLANNER_PROVIDER") or "",
            planner_fallback=e.get("PLANNER_FALLBACK"),  # None: unset; "" still means off
            planner_min_interval_sec=_float_or_zero(e, "PLANNER_MIN_INTERVAL_SEC"),
            gemini_model=e.get("GEMINI_MODEL", "gemini-flash-lite-latest"),
            anthropic_model=e.get("ANTHROPIC_MODEL", "claude-haiku-5-5"),
            xai_model=e.get("XAI_MODEL", "grok-3"),
            allow_replay=e.get("ALLOW_REPLAY") == "1",  # exactly "1", as before
            replay_source_provider=e.get("REPLAY_SOURCE_PROVIDER"),
            critic_enabled=_on_unless_off(e, "CRITIC_ENABLED"),
            critic_routing=_on_unless_off(e, "CRITIC_ROUTING"),
            eval_dataset=e.get("EVAL_DATASET", "hospital").lower(),
            eval_out_dir=e.get("EVAL_OUT_DIR", "eval_runs"),
            eval_runs=_int_or_none(e, "EVAL_RUNS"),
            eval_subset=e.get("EVAL_SUBSET") == "1",  # exactly "1", as before
            eval_cases=e.get("EVAL_CASES", "").strip(),
            scheduled_runs_db=e.get("SCHEDULED_RUNS_DB", "logs/scheduled_runs.sqlite"),
            github_run_id=e.get("GITHUB_RUN_ID"),
            github_server_url=e.get("GITHUB_SERVER_URL", "https://github.com"),
            github_repository=e.get("GITHUB_REPOSITORY"),
            github_step_summary=e.get("GITHUB_STEP_SUMMARY"),
            gemini_api_key=_secret(e, "GEMINI_API_KEY"),
            groq_api_key=_secret(e, "GROQ_API_KEY"),
            xai_api_key=_secret(e, "XAI_API_KEY"),
            anthropic_api_key=_secret(e, "ANTHROPIC_API_KEY"),
            # llm_budget.py's old _float_env: a number of 0 or more, else the default
            llm_daily_runs=_number(e, "LLM_DAILY_RUNS", 300, 0),
            llm_daily_usd=_number(e, "LLM_DAILY_USD", 1.0, 0),
            llm_key_daily_runs=_number(e, "LLM_KEY_DAILY_RUNS", 50, 0),
            llm_key_daily_usd=_number(e, "LLM_KEY_DAILY_USD", 0.25, 0),
            keys_db=e.get("KEYS_DB", "logs/api_keys.sqlite"),
            key_dir=e.get("KEY_DIR", os.path.join(os.path.expanduser("~"), ".gca", "keys")),
        )

    def secret(self, name: str) -> Optional[str]:
        """The plain value of a secret field, for the one place that compares it."""
        v = getattr(self, name)
        return v.get_secret_value() if v is not None else None

    def env_secret(self, env_name: str) -> Optional[str]:
        """A provider API key by its environment variable's name (the planner keeps
        that name in its provider table). Only the four provider keys, spelled
        exactly, are allowed: not other secrets, not other settings."""
        if env_name not in _PROVIDER_KEYS:
            raise KeyError(f"{env_name} is not a provider key setting")
        return self.secret(env_name.lower())


def env_name(field: str) -> str:
    """The environment variable behind a field (documentation and tests)."""
    return field.upper()
