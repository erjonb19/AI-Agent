"""scripts/lb.py, the two-replica balancer (backlog item 21): round robin,
a down replica skipped, the client address appended to X-Forwarded-For, and a
502 only when no replica answers."""

import importlib.util
import os

import httpx
import pytest

pytest.importorskip("starlette")
from starlette.testclient import TestClient  # noqa: E402

ROOT = os.path.join(os.path.dirname(__file__), "..", "..")
spec = importlib.util.spec_from_file_location("lb", os.path.join(ROOT, "scripts", "lb.py"))
lb = importlib.util.module_from_spec(spec)
spec.loader.exec_module(lb)


def _balancer(handler):
    rr = lb.RoundRobin(["http://a.test", "http://b.test"])
    rr.client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return TestClient(rr)


def test_requests_alternate_between_replicas_and_keep_method_path_and_body():
    seen = []

    def handler(request):
        seen.append(
            (
                request.url.host,
                request.method,
                request.url.raw_path,
                request.content,
                request.headers.get("x-forwarded-for"),
            )
        )
        return httpx.Response(201, json={"from": request.url.host}, headers={"x-served-by": "r"})

    c = _balancer(handler)
    r1 = c.post("/approvals/x?y=1", content=b'{"a": 1}')
    r2 = c.post("/approvals/x?y=1", content=b'{"a": 1}')
    assert r1.status_code == r2.status_code == 201
    assert {r1.json()["from"], r2.json()["from"]} == {"a.test", "b.test"}
    assert all(s[1:4] == ("POST", b"/approvals/x?y=1", b'{"a": 1}') for s in seen)
    assert all(s[4] == "testclient" for s in seen)  # the client's address, appended
    assert r1.headers["x-served-by"] == "r"


def test_a_replica_that_is_down_is_skipped():
    def handler(request):
        if request.url.host == "a.test":
            raise httpx.ConnectError("down")
        return httpx.Response(200, text="b")

    c = _balancer(handler)
    assert [c.get("/health").text for _ in range(4)] == ["b"] * 4


def test_no_replica_answering_is_a_502():
    def handler(request):
        raise httpx.ConnectError("down")

    r = _balancer(handler).get("/health")
    assert r.status_code == 502 and "no replica" in r.text


def test_a_forwarded_for_header_is_kept_and_extended():
    got = []

    def handler(request):
        got.append(request.headers.get("x-forwarded-for"))
        return httpx.Response(200)

    _balancer(handler).get("/health", headers={"X-Forwarded-For": "203.0.113.70"})
    assert got == ["203.0.113.70, testclient"]


def test_it_refuses_to_start_without_upstreams():
    with pytest.raises(SystemExit):
        lb.RoundRobin([])


def test_a_request_a_replica_may_have_run_is_never_sent_again():
    """A read timeout after connecting is a 502, not a retry on the other
    replica: a /query or an approval decision must not run twice."""
    calls = []

    def handler(request):
        calls.append(request.url.host)
        raise httpx.ReadTimeout("slow")

    r = _balancer(handler).post("/query", content=b"{}")
    assert r.status_code == 502 and len(calls) == 1


def test_an_oversized_body_is_refused_before_it_is_buffered():
    def handler(request):
        raise AssertionError("must not be forwarded")

    r = _balancer(handler).post("/raw-sql", content=b"x" * (lb.MAX_BODY + 1))
    assert r.status_code == 413
