"""MCP over HTTP: the API-key and Origin checks in front of the MCP app (PLAN v2 item 5).

The middleware is exercised through a tiny Starlette app, so this needs no MCP
session: what is under test is who gets through to the endpoint at all.
"""

import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

pytest.importorskip("mcp", reason="the MCP front door needs the mcp package")
pytest.importorskip("httpx")
from starlette.applications import Starlette  # noqa: E402
from starlette.routing import Route  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

import mcp_server as M  # noqa: E402


async def _ok(scope, receive, send):
    await send({"type": "http.response.start", "status": 200, "headers": []})
    await send({"type": "http.response.body", "body": b"through"})


def client(key, origins=None, open_access=False):
    app = Starlette(routes=[Route("/mcp", endpoint=M.MCPAuth(_ok, key, origins or [],
                                                              open_access=open_access),
                                  methods=["POST"])])
    return TestClient(app)


def test_no_key_and_a_wrong_key_are_401():
    c = client("s3cret")
    r = c.post("/mcp")
    assert r.status_code == 401 and r.headers["www-authenticate"] == "Bearer"
    assert c.post("/mcp", headers={"X-API-Key": "nope"}).status_code == 401
    assert c.post("/mcp", headers={"Authorization": "Bearer nope"}).status_code == 401
    assert c.post("/mcp", headers={"Authorization": "Basic s3cret"}).status_code == 401


def test_both_header_forms_get_through():
    c = client("s3cret")
    assert c.post("/mcp", headers={"X-API-Key": "s3cret"}).text == "through"
    assert c.post("/mcp", headers={"Authorization": "Bearer s3cret"}).text == "through"
    assert c.post("/mcp", headers={"authorization": "bearer s3cret"}).text == "through"


def test_a_foreign_browser_origin_is_refused_even_with_the_key():
    c = client("s3cret")
    r = c.post("/mcp", headers={"X-API-Key": "s3cret", "Origin": "https://evil.example"})
    assert r.status_code == 403


def test_local_and_listed_origins_are_allowed():
    c = client("s3cret", ["https://claude.ai"])
    for origin in ("http://localhost:6274", "http://127.0.0.1", "https://claude.ai"):
        r = c.post("/mcp", headers={"X-API-Key": "s3cret", "Origin": origin})
        assert r.status_code == 200, origin
    # a lookalike is not a prefix match
    assert not M.origin_allowed("http://localhost.evil.example", [])


def test_open_access_lets_requests_through_but_still_checks_origin():
    c = client(None, open_access=True)
    assert c.post("/mcp").text == "through"
    assert c.post("/mcp", headers={"Origin": "https://evil.example"}).status_code == 403


def test_there_is_no_fallback_to_api_key_and_the_keys_must_differ(monkeypatch):
    """Audit item 42: MCP_API_KEY only, never API_KEY, and not equal to it."""
    monkeypatch.delenv("MCP_API_KEY", raising=False)
    monkeypatch.setenv("API_KEY", "api")
    assert M.mcp_key() is None
    monkeypatch.setenv("MCP_API_KEY", "api")
    assert M.mcp_key() is None  # the same secret as API_KEY is ignored
    monkeypatch.setenv("MCP_API_KEY", "mcp")
    assert M.mcp_key() == "mcp"


def test_no_shared_key_is_closed_not_open():
    """A missing MCP key never means open access: only per-user keys get in."""
    c = client(None)
    assert c.post("/mcp").status_code == 401
    assert c.post("/mcp", headers={"X-API-Key": "anything"}).status_code == 401
    assert c.post("/mcp", headers={"X-API-Key": ""}).status_code == 401


def test_http_refuses_to_start_with_only_the_api_key(monkeypatch):
    monkeypatch.delenv("MCP_API_KEY", raising=False)
    monkeypatch.setenv("API_KEY", "api")
    monkeypatch.delenv("ALLOW_OPEN_ACCESS", raising=False)
    with pytest.raises(SystemExit, match="REFUSING TO START"):
        M.resolve_http_key()


def test_http_refuses_to_start_without_a_key(monkeypatch):
    monkeypatch.delenv("MCP_API_KEY", raising=False)
    monkeypatch.delenv("API_KEY", raising=False)
    monkeypatch.delenv("ALLOW_OPEN_ACCESS", raising=False)
    with pytest.raises(SystemExit, match="REFUSING TO START"):
        M.resolve_http_key()
    monkeypatch.setenv("ALLOW_OPEN_ACCESS", "true")
    assert M.resolve_http_key() is None


def test_registration_reuses_a_capability_that_is_already_registered():
    # mounted in the API, analytics.query_aggregate is already registered; the
    # MCP server must reuse it rather than raise
    import src.tools.base as tool_base
    existing = tool_base.get_tool(M.EchoTool().name)
    if existing is None:
        M.runtime.register_tool(M.EchoTool())
    M._ensure_registered(M.runtime, M.EchoTool())   # no ValueError


def test_requests_past_the_limit_get_429():
    clock = [0.0]
    limit = M.RateLimit(per_minute=3, clock=lambda: clock[0])
    app = Starlette(routes=[Route("/mcp", endpoint=M.MCPAuth(_ok, "k", [], limit), methods=["POST"])])
    c = TestClient(app)
    codes = [c.post("/mcp", headers={"X-API-Key": "k"}).status_code for _ in range(4)]
    assert codes == [200, 200, 200, 429]
    clock[0] = 61.0                      # a new window
    assert c.post("/mcp", headers={"X-API-Key": "k"}).status_code == 200


def test_a_rejected_key_does_not_spend_the_limit():
    limit = M.RateLimit(per_minute=1)
    app = Starlette(routes=[Route("/mcp", endpoint=M.MCPAuth(_ok, "k", [], limit), methods=["POST"])])
    c = TestClient(app)
    for _ in range(5):
        assert c.post("/mcp", headers={"X-API-Key": "bad"}).status_code == 401
    assert c.post("/mcp", headers={"X-API-Key": "k"}).status_code == 200


def test_a_websocket_is_refused_not_passed_through():
    import asyncio
    sent, reached = [], []

    async def app(scope, receive, send):
        reached.append(1)

    async def send(msg):
        sent.append(msg)

    asyncio.run(M.MCPAuth(app, "k", [])({"type": "websocket", "headers": []}, None, send))
    assert reached == [] and sent == [{"type": "websocket.close", "code": 1008}]


def test_mounted_calls_use_the_host_lock(monkeypatch):
    # the API's DuckDB connection is not thread-safe; mounted, every tool call
    # must hold the API's lock
    import threading
    lock = threading.Lock()
    seen = []

    class Rt:
        audit_logger = None

        def execute_tool(self, cap, params):
            seen.append(lock.locked())
            from types import SimpleNamespace
            return SimpleNamespace(allowed=True, result=SimpleNamespace(success=True, output="x",
                                                                         error=None))

    monkeypatch.setattr(M, "runtime", Rt())
    M.attach_host(audit_logger="AUDIT", lock=lock)
    try:
        assert M.call_guarded("demo.echo", {"text": "hi"})[0] is True
        assert seen == [True] and M.runtime.audit_logger == "AUDIT"
    finally:
        M._EXEC_LOCK = None


def test_under_open_access_the_limit_keys_on_the_peer_not_a_header():
    limit = M.RateLimit(per_minute=2)
    app = Starlette(routes=[Route("/mcp", endpoint=M.MCPAuth(_ok, None, [], limit, open_access=True),
                                  methods=["POST"])])
    c = TestClient(app)
    codes = [c.post("/mcp", headers={"X-API-Key": f"made-up-{i}"}).status_code for i in range(3)]
    assert codes == [200, 200, 429]


@pytest.mark.anyio
async def test_a_tool_waiting_on_the_host_lock_does_not_freeze_the_event_loop(anyio_backend):
    # /propose holds the API's lock across an LLM call. A tool waiting on it
    # must wait on a worker thread, not on the loop that serves /health.
    import threading
    import time
    import anyio

    M.register_demo_tools()   # echo is a demo tool (hidden unless MCP_DEMO_TOOLS=1, item 69)
    lock = threading.Lock()
    lock.acquire()
    threading.Timer(0.6, lock.release).start()
    M.attach_host(lock=lock)
    try:
        ticks = []

        async def ticker():
            for _ in range(10):
                t = time.monotonic()
                await anyio.sleep(0.02)
                ticks.append(time.monotonic() - t)

        async with anyio.create_task_group() as tg:
            tg.start_soon(ticker)              # ticking first, so a blocked loop shows
            await anyio.sleep(0.05)
            tg.start_soon(M.mcp.call_tool, "echo", {"text": "hi"})
        assert max(ticks) < 0.3, ticks          # the loop kept turning while the tool waited
    finally:
        M.attach_host()
        if lock.locked():
            lock.release()


@pytest.fixture
def anyio_backend():
    return "asyncio"


def test_standalone_mcp_takes_user_keys_from_its_own_store(tmp_path, monkeypatch):
    """Item 22: without a host API the MCP server opens the key store itself;
    an analyst key gets through, a viewer gets 403, and each key has its own
    rate-limit bucket (never the shared one)."""
    import user_keys

    store = user_keys.KeyStore(str(tmp_path / "keys.sqlite"))
    monkeypatch.setattr(M, "_KEY_STORE", lambda: store)
    _, analyst = store.create("solo.analyst", "analyst")
    _, viewer = store.create("solo.viewer", "viewer")
    limit = M.RateLimit(per_minute=1)
    app = Starlette(routes=[Route("/mcp", endpoint=M.MCPAuth(_ok, "shared", [], limit),
                                  methods=["POST"])])
    c = TestClient(app)
    assert c.post("/mcp", headers={"Authorization": f"Bearer {analyst}"}).status_code == 200
    assert c.post("/mcp", headers={"X-API-Key": viewer}).status_code == 403
    assert c.post("/mcp", headers={"X-API-Key": "shared"}).status_code == 200  # own bucket
    assert c.post("/mcp", headers={"X-API-Key": analyst}).status_code == 429


def test_the_standalone_server_names_the_user_on_every_audit_event(tmp_path, monkeypatch):
    """Review of #189: the standalone app carries the request context too, so a
    per-user key's principal reaches what the tool sees."""
    import user_keys
    from src.runtime import request_context

    store = user_keys.KeyStore(str(tmp_path / "keys.sqlite"))
    monkeypatch.setattr(M, "_KEY_STORE", lambda: store)
    _, analyst = store.create("solo.audit", "analyst")
    seen = {}

    async def tool(scope, receive, send):
        seen.update(request_context.current() or {})
        await _ok(scope, receive, send)

    import contextlib

    class _NoManager:  # the real session manager is not under test here
        @contextlib.asynccontextmanager
        async def run(self):
            yield

    monkeypatch.setattr(M, "build_http_handler", lambda key, open_access=False: (_NoManager(), M.MCPAuth(tool, key, [])))
    with TestClient(M.build_standalone_app("shared")) as c:
        assert c.post("/mcp", headers={"X-API-Key": analyst}).status_code == 200
    assert seen.get("principal", "").startswith("user:solo.audit:"), seen
