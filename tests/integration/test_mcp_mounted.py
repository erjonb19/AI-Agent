"""/mcp in the API (PLAN v2 D5): the MCP tools over Streamable HTTP, in-process.

Raw JSON-RPC through Starlette's TestClient against the real app and the
committed hospital Gold. The full client-library round trip over a real socket,
on all three transports, is tests/e2e/test_mcp_e2e.py.
"""

import importlib
import json
import os
import sys

import pytest

pytest.importorskip("mcp", reason="the MCP front door needs the mcp package")
pytest.importorskip("httpx")
from fastapi.testclient import TestClient  # noqa: E402

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

GOLD = os.path.join(os.path.dirname(__file__), "..", "..", "medallion", "hospital_gold.duckdb")
ACCEPT = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}


@pytest.fixture
def client(tmp_path, monkeypatch):
    if not os.path.exists(GOLD):
        pytest.skip("hospital Gold not built")
    for k, v in {"API_KEY": "api-key", "MCP_API_KEY": "mcp-key",
                 "TRACE_DB": tmp_path / "t.sqlite", "CHECKPOINT_DB": tmp_path / "c.sqlite",
                 "APPROVALS_DB": tmp_path / "a.sqlite", "AUDIT_LOG_DIR": tmp_path / "audit",
                 "PLANNER_METRICS_LOG": tmp_path / "m.jsonl"}.items():
        monkeypatch.setenv(k, str(v))
    import src.tools.base as tool_base
    saved = dict(tool_base._TOOL_REGISTRY)
    tool_base._TOOL_REGISTRY.pop("analytics.query_aggregate", None)
    import tracing
    tracing.set_tracer(None)
    importlib.reload(tracing)
    import app as app_module
    importlib.reload(app_module)
    try:
        with TestClient(app_module.app) as c:
            yield c
    finally:
        tracing.set_tracer(None)
        tool_base._TOOL_REGISTRY.clear()
        tool_base._TOOL_REGISTRY.update(saved)


def rpc(c, method, params=None, key="mcp-key", rid=1):
    headers = dict(ACCEPT)
    if key:
        headers["Authorization"] = f"Bearer {key}"
    body = {"jsonrpc": "2.0", "id": rid, "method": method, "params": params or {}}
    return c.post("/mcp", headers=headers, content=json.dumps(body))


INIT = {"protocolVersion": "2025-06-18", "capabilities": {},
        "clientInfo": {"name": "test", "version": "0"}}


def test_mcp_is_mounted_and_reported(client):
    h = client.get("/health").json()
    assert h["mcp_http"] is True and h["mcp_error"] is None


def test_the_mcp_key_is_required_and_the_api_key_is_not_it(client):
    assert rpc(client, "initialize", INIT, key=None).status_code == 401
    assert rpc(client, "initialize", INIT, key="api-key").status_code == 401
    r = client.post("/mcp", headers={**ACCEPT, "X-API-Key": "mcp-key"},
                    content=json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                                        "params": INIT}))
    assert r.status_code == 200 and r.json()["result"]["serverInfo"]["name"] == "guarded-runtime"


def test_tools_list_and_a_guarded_call(client):
    assert rpc(client, "initialize", INIT).status_code == 200
    names = {t["name"] for t in rpc(client, "tools/list", rid=2).json()["result"]["tools"]}
    assert {"query_analytics", "analytics_schema"} <= names

    ok = rpc(client, "tools/call", {"name": "query_analytics", "arguments": {
        "sql": "SELECT COUNT(*) AS n FROM gold_hospital_profile"}}, rid=3).json()
    text = ok["result"]["content"][0]["text"]
    assert json.loads(text)["rows"][0]["n"] > 0

    bad = rpc(client, "tools/call", {"name": "query_analytics", "arguments": {
        "sql": "SELECT * FROM information_schema.tables"}}, rid=4).json()
    assert "REFUSED" in bad["result"]["content"][0]["text"]
    assert "catalog" in bad["result"]["content"][0]["text"]


def test_mcp_calls_land_in_the_api_audit_log(client, tmp_path):
    assert rpc(client, "initialize", INIT).status_code == 200
    rpc(client, "tools/call", {"name": "query_analytics", "arguments": {
        "sql": "SELECT COUNT(*) AS n FROM gold_hospital_profile"}}, rid=5)
    lines = [json.loads(line) for f in (tmp_path / "audit").glob("*.jsonl")
             for line in f.read_text().splitlines() if line.strip()]
    assert any(e.get("capability") == "analytics.query_aggregate" for e in lines)
    # and, as for /raw-sql, the audit line holds counts, never rows
    assert all("rows" not in json.dumps(e.get("execution_result") or {}) for e in lines)



# ---- item 22: per-user keys on /mcp -----------------------------------------


@pytest.fixture
def keys(client, tmp_path):
    import app as app_module
    import user_keys

    store = user_keys.KeyStore(str(tmp_path / "keys.sqlite"))
    app_module._STATE["key_store"] = store  # the mount reads the API's store
    return store


def _audit(tmp_path):
    import app as app_module

    rt = app_module._STATE.get("runtime")
    if rt is not None and getattr(rt, "audit_logger", None) is not None:
        rt.audit_logger.flush()
    return [json.loads(line) for f in (tmp_path / "audit").glob("*.jsonl")
            for line in f.read_text().splitlines() if line.strip()]


def test_an_analyst_key_works_on_mcp_and_the_audit_names_the_user(client, keys, tmp_path):
    _, key = keys.create("mcp.analyst", "analyst")
    assert rpc(client, "initialize", INIT, key=key).status_code == 200
    ok = rpc(client, "tools/call", {"name": "query_analytics", "arguments": {
        "sql": "SELECT COUNT(*) AS n FROM gold_hospital_profile"}}, key=key, rid=2).json()
    assert json.loads(ok["result"]["content"][0]["text"])["rows"][0]["n"] > 0
    tool = [e for e in _audit(tmp_path) if e.get("capability") == "analytics.query_aggregate"]
    assert tool and all(e["principal"].startswith("user:mcp.analyst:") for e in tool)


def test_a_viewer_key_is_refused_on_mcp_and_audited(client, keys, tmp_path):
    _, key = keys.create("mcp.viewer", "viewer")
    r = rpc(client, "initialize", INIT, key=key)
    assert r.status_code == 403 and "needs analyst" in r.text
    refused = [e for e in _audit(tmp_path) if e["event_type"] == "access_refused"]
    assert refused and refused[-1]["principal"].startswith("user:mcp.viewer:")
    assert refused[-1]["context"] == {"path": "/mcp", "role": "viewer", "needed": "analyst"}


def test_a_revoked_key_is_refused_on_mcp_at_once(client, keys):
    key_id, key = keys.create("mcp.gone", "analyst")
    assert rpc(client, "initialize", INIT, key=key).status_code == 200
    keys.revoke(key_id)
    assert rpc(client, "initialize", INIT, key=key).status_code == 401


def test_an_unreadable_key_store_refuses_on_mcp(client, keys, monkeypatch):
    _, key = keys.create("mcp.down", "analyst")

    def down(*a, **k):
        raise OSError("connection refused")

    monkeypatch.setattr(keys, "lookup", down)
    assert rpc(client, "initialize", INIT, key=key).status_code == 503
    # the shared MCP key still works: only user keys need the store
    assert rpc(client, "initialize", INIT).status_code == 200


# ---- audit item 42: no fallback to API_KEY ----------------------------------


@pytest.fixture
def no_mcp_key(client, monkeypatch, tmp_path):
    """The app restarted with API_KEY but no MCP_API_KEY (the deploy until the
    owner sets one): /mcp takes per-user keys only."""
    monkeypatch.delenv("MCP_API_KEY", raising=False)
    import app as app_module
    import src.tools.base as tool_base
    import user_keys

    tool_base._TOOL_REGISTRY.pop("analytics.query_aggregate", None)
    importlib.reload(app_module)
    with TestClient(app_module.app) as c:
        store = user_keys.KeyStore(str(tmp_path / "keys2.sqlite"))
        app_module._STATE["key_store"] = store
        yield c, store


def test_without_mcp_api_key_the_api_key_does_not_open_mcp(no_mcp_key):
    c, store = no_mcp_key
    assert rpc(c, "initialize", INIT, key="api-key").status_code == 401
    assert rpc(c, "initialize", INIT, key=None).status_code == 401
    _, analyst = store.create("only.users", "analyst")
    assert rpc(c, "initialize", INIT, key=analyst).status_code == 200
