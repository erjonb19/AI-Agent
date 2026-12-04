"""Backlog item 18, step 1c: create_app() builds the API around the module's
router. `uvicorn app:app` keeps working, and nothing about routing, auth or the
middleware stack changes."""

import pytest

pytest.importorskip("httpx")


@pytest.fixture
def m(monkeypatch):
    monkeypatch.setenv("API_KEY", "unit-test-key-only")
    import app

    return app


def _table(a):
    return [(getattr(r, "path", None), sorted(getattr(r, "methods", None) or [])) for r in a.routes]


def test_create_app_builds_a_new_app_with_the_same_routes(m):
    fresh = m.create_app()
    assert fresh is not m.app
    assert _table(fresh) == _table(m.app)
    assert "/query" in [p for p, _ in _table(fresh)] and "/mcp" in [p for p, _ in _table(fresh)]


def test_every_api_route_still_carries_the_key_check(m):
    """The check moved from the app to the router: each route must still have it,
    or a route would answer without a key (refused requests are what the 401
    sweep in test_authz_6_3.py proves end to end)."""
    from fastapi.routing import APIRoute

    routes = [r for r in m.app.routes if isinstance(r, APIRoute)]
    assert len(routes) >= 20
    for r in routes:
        calls = [d.call for d in r.dependant.dependencies]
        assert m.require_key_unless_public in calls, r.path


def test_the_middleware_order_is_unchanged(m):
    names = [mw.cls.__name__ for mw in m.create_app().user_middleware]
    assert names == [
        "RequestContext",
        "_SecurityHeaders",
        "_BodySizeLimit",
        "_APIVersionPrefix",
        "_AgentKillSwitch",
        "SlowAPIMiddleware",
    ], names


def test_docs_follow_the_settings_passed_in(m):
    from settings import Settings

    on = m.create_app(Settings.from_env({"API_DOCS": "1"}))
    off = m.create_app(Settings.from_env({}))
    assert on.openapi_url == "/openapi.json" and off.openapi_url is None
