"""The API and the UI end to end, in a real browser, on recorded LLM responses (PLAN v2 7a).

A real `uvicorn app:app` serves the committed hospital Gold with
PLANNER_PROVIDER=replay: every plan and critic call is answered from
tests/e2e/recordings/llm.json, a miss fails loudly, and nothing reaches a
provider. Chromium (pytest-playwright) drives the UI.

    1 ask             question -> answer, the SQL, and its trace
                      (plan -> critic -> guard -> execute)
    2 guard denial    a question whose recorded SQL reads a bronze table: the
                      refusal names the rule, and the retries are in the trace
    7 answers         the landing view (item 9): three tabs, every question
                      answers with a number, the definitions, the limits, and
                      the other views and raw controls hidden until Advanced
    8 first visit     no key saved or prefilled (the deployed case): one click
                      to a numeric answer, no failed request, no console error
    3 approval        Review: draft & pause -> pending -> approve as a named
                      reviewer -> committed, the decision in the trace
      escalation      escalate -> still pending, now owned by someone else
    5 API             401 without a key; /traces returns the run

Run with RUN_E2E=1 (tests/e2e/conftest.py). Re-record: tests/e2e/README.md.
"""

import os
import socket
import subprocess
import sys
import time

import httpx
import pytest

pytestmark = pytest.mark.e2e

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
KEY = "e2e-api-key"

ASK = "How many hospitals have an overall star rating of exactly 5?"
DENY = "Show every column of bronze_patient for the first ten patients."
PROPOSE = "Which hospitals have the worst heart failure readmission rates?"
ESCALATE = "Which hospitals have the longest emergency department waits?"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


REPLICAS = os.environ.get("E2E_REPLICAS", "1") == "2"   # item 21: two replicas behind scripts/lb.py
MCP_KEY = "e2e-mcp-key"


def _wait(base, proc, logfile, deadline=90):
    end = time.time() + deadline
    while True:
        try:
            return httpx.get(base + "/health", timeout=2).json()
        except httpx.HTTPError:
            if proc.poll() is not None or time.time() > end:
                proc.kill()
                raise RuntimeError(open(logfile).read())
            time.sleep(0.5)


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    """One API process; or, with E2E_REPLICAS=2, two replicas behind the round-
    robin balancer (scripts/lb.py), sharing one Postgres (E2E_STATE_DB_URL) for
    approvals, checkpoints, keys and feedback, and one trace file, so every
    test below runs through either replica (item 21)."""
    tmp = tmp_path_factory.mktemp("api")
    env = {**os.environ,
           "PLANNER_PROVIDER": "replay", "ALLOW_REPLAY": "1", "API_KEY": KEY, "QUERY_MODE": "graph",
           "MCP_API_KEY": MCP_KEY, "UI_PREFILL_KEY": "1",
           "PLANNER_MIN_INTERVAL_SEC": os.environ.get("PLANNER_MIN_INTERVAL_SEC", "0"),
           "TRACE_DB": str(tmp / "traces.sqlite"), "CHECKPOINT_DB": str(tmp / "cp.sqlite"),
           "APPROVALS_DB": str(tmp / "approvals.sqlite"), "AUDIT_LOG_DIR": str(tmp / "audit"),
           "PLANNER_METRICS_LOG": str(tmp / "metrics.jsonl"), "PLANNER_SCHEMA": "hospital",
           "FEEDBACK_DB": str(tmp / "feedback.sqlite")}
    env.pop("STATE_DB_URL", None)
    procs = []
    names = ["a", "b"] if REPLICAS else [None]
    if REPLICAS:
        url = os.environ.get("E2E_STATE_DB_URL", "")
        if not url:
            pytest.fail("E2E_REPLICAS=2 needs E2E_STATE_DB_URL (a Postgres the replicas share)")
        env.update({"STATE_DB_URL": url, "FORWARDED_ALLOW_IPS": "127.0.0.1"})
    bases = []
    for name in names:   # one after the other: the first creates the shared tables
        port = _free_port()
        # each replica its own JSONL audit folder (its retention sweep is per folder)
        penv = dict(env, REPLICA_NAME=name, AUDIT_LOG_DIR=str(tmp / f"audit-{name}")) if name else env
        logfile = tmp / f"server-{name or 'one'}.log"
        proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "app:app", "--port", str(port)],
                                cwd=ROOT, env=penv, stdout=open(logfile, "w"),
                                stderr=subprocess.STDOUT)
        procs.append(proc)
        base = f"http://127.0.0.1:{port}"
        h = _wait(base, proc, logfile)
        assert h["planner_enabled"] and h["query_mode"] == "graph", h
        bases.append(base)
    if REPLICAS:
        port = _free_port()
        logfile = tmp / "lb.log"
        lb = subprocess.Popen([sys.executable, "scripts/lb.py", "--port", str(port)], cwd=ROOT,
                              env=dict(os.environ, LB_UPSTREAMS=",".join(bases)),
                              stdout=open(logfile, "w"), stderr=subprocess.STDOUT)
        procs.append(lb)
        base = f"http://127.0.0.1:{port}"
        _wait(base, lb, logfile)
    else:
        base = bases[0]
    yield base
    for proc in procs:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()


def _ask(page, base, question):
    page.goto(base + "/ui")
    page.click("nav button[data-v='ask']")     # /ui lands on the Overview
    page.wait_for_selector("#q")
    page.fill("#q", question)
    page.click("#go")
    page.wait_for_selector("#answer .trust .pill", timeout=60_000)   # the result, not the loading card
    return page.locator("#answer")


def _open_trace(page):
    if page.get_attribute("#advBtn", "aria-pressed") != "true":
        page.click("#advBtn")                   # trace links are an Advanced control
    page.click("#toTrace")
    page.wait_for_selector("#traceDetail .wf .sp", timeout=30_000)
    return [t.strip().lstrip("↳").strip() for t in page.locator("#traceDetail .wf .sp .n").all_inner_texts()]


def test_1_ask_answers_and_shows_its_trace(page, server):
    ans = _ask(page, server, ASK)
    assert "answered" in ans.inner_text().lower()
    page.click("#answer details.audit summary")
    assert "gold_hospital_profile" in page.locator("#answer details.audit pre").first.inner_text()
    names = _open_trace(page)
    for step in ("plan", "critic", "guard", "execute"):
        assert step in names, names


def test_1b_a_thumbs_down_is_saved_with_its_reason(page, server):
    """Item 24: rate an answer down in the UI; /metrics counts it."""
    _ask(page, server, ASK)
    page.click("#rateDown")
    page.fill("#rateWhy", "expected the count for one state")
    page.click("#rateSend")
    page.wait_for_selector("#rate:has-text('Thanks, noted')", timeout=10_000)
    fb = httpx.get(server + "/metrics", headers={"X-API-Key": KEY}, timeout=10).json()["feedback"]
    assert fb["down"] >= 1, fb


def test_2_a_guard_denial_names_the_rule_and_the_retries_are_traced(page, server):
    ans = _ask(page, server, DENY)
    text = ans.inner_text().lower()
    assert "refused" in text and "allowlist" in text
    assert "blocked at the boundary" in text     # every attempt was the guard's denial
    names = _open_trace(page)
    assert names.count("guard") >= 2 and "retry" in names, names


def _advanced_on(page):
    if page.get_attribute("#advBtn", "aria-pressed") != "true":
        page.click("#advBtn")


def _review(page, base, who):
    page.goto(base + "/ui")
    _advanced_on(page)                         # Review sits behind Advanced (item 9, D3a)
    page.click("nav button[data-v='review']")
    page.wait_for_selector("#reviewer")
    page.fill("#reviewer", who)
    page.dispatch_event("#reviewer", "change")


def _propose(page, question):
    page.fill("#propQ", question)
    page.click("#propGo")
    page.wait_for_selector(f"#queue .card:has-text(\"{question}\")", timeout=60_000)
    return page.locator(f"#queue .card:has-text(\"{question}\")")


def test_3_approval_commits_and_records_the_reviewer(page, server):
    _review(page, server, "e2e.analyst")          # proposes ...
    card = _propose(page, PROPOSE)
    assert "awaiting decision" in card.inner_text().lower()
    assert "proposed by e2e.analyst" in card.inner_text().lower()
    # ... and cannot approve their own proposal (audit item 32)
    card.locator("button[data-act='approve']").click()
    page.wait_for_selector(f"#queue .card:has-text(\"{PROPOSE}\") >> text=cannot be decided by the person",
                           timeout=30_000)
    page.goto(server + "/ui")
    _advanced_on(page)
    page.click("nav button[data-v='review']")
    page.fill("#reviewer", "e2e.reviewer")        # someone else decides it
    page.dispatch_event("#reviewer", "change")
    card = page.locator(f"#queue .card:has-text(\"{PROPOSE}\")")
    card.locator("button[data-act='approve']").click()
    # a selector wait, not wait_for_function: the page's CSP (item 33) forbids
    # evaluating JavaScript from a string, which is what wait_for_function does
    page.wait_for_selector(f"#queue .card:has-text(\"{PROPOSE}\")", state="detached",
                           timeout=60_000)
    # the decision is on the trace, under the reviewer's name
    traces = httpx.get(server + "/traces", headers={"X-API-Key": KEY}).json()["traces"]
    t = next(t for t in traces if t["name"] == "approval" and t["attrs"].get("question") == PROPOSE)
    full = httpx.get(f"{server}/traces/{t['trace_id']}", headers={"X-API-Key": KEY}).json()
    decisions = [s for s in full["spans"] if s["name"] == "approval.decision"]
    assert decisions and decisions[-1]["attrs"]["decision"] == "approve"
    assert full["attrs"].get("committed") is True


def test_3b_escalation_reassigns_and_stays_pending(page, server):
    _review(page, server, "e2e.nurse")
    card = _propose(page, ESCALATE)
    page.fill("#reviewer", "e2e.charge")         # the proposer may not decide it (audit item 32)
    page.dispatch_event("#reviewer", "change")
    card.locator("button[data-act='esc-open']").click()
    card.locator("input[id^='escto-']").fill("dr.oncall")
    card.locator("button[data-act='escalate']").click()
    page.wait_for_selector(f"#queue .card:has-text(\"{ESCALATE}\"):has-text(\"dr.oncall\")",
                           timeout=30_000)
    pending = httpx.get(server + "/approvals", headers={"X-API-Key": KEY}).json()["pending"]
    item = next(i for i in pending if i.get("question") == ESCALATE)
    assert item["assigned_to"] == "dr.oncall"


def test_5_api_needs_the_key_and_traces_the_run(server):
    assert httpx.post(server + "/query", json={"question": ASK}).status_code == 401
    r = httpx.post(server + "/query", json={"question": ASK}, headers={"X-API-Key": KEY},
                   timeout=60).json()
    assert r["allowed"] and r["trace_id"]
    # a missing critic recording would only make the critic `unavailable` (it
    # fails open), so check its verdict came from a recording
    assert r["critic"] == "approve", r.get("critic")
    t = httpx.get(f"{server}/traces/{r['trace_id']}", headers={"X-API-Key": KEY}).json()
    assert [s["name"] for s in t["spans"]][:2] == ["plan", "critic"]


def test_6_every_recorded_critic_call_is_replayed(server):
    # The denied question is planned and reviewed on every attempt: each critic
    # verdict must be a recorded one, never `unavailable` from a ReplayMiss.
    r = httpx.post(server + "/query", json={"question": DENY}, headers={"X-API-Key": KEY},
                   timeout=60).json()
    verdicts = [s.get("verdict") for s in r.get("trajectory") or [] if s.get("step") == "critic"]
    assert verdicts and "unavailable" not in verdicts, verdicts


def test_7_answers_is_the_landing_view_with_three_tabs(page, server):
    page.goto(server + "/ui")
    assert page.locator("#v-overview").is_visible()
    visible = [b.inner_text().strip() for b in page.locator("nav button").all() if b.is_visible()]
    assert visible == ["Answers", "Ask", "About"], visible
    assert page.locator("#ovDefs dt").count() >= 6 and page.locator("#ovDefs").is_visible()
    assert "limits" in page.locator("#ovHow").inner_text().lower()
    # every fixed question answers with a number
    for i in range(page.locator("#ovQuestions button").count()):
        page.click(f"#ovQuestions button >> nth={i}")
        page.wait_for_selector("#ovAnswer .metric", timeout=30_000)
        text = page.locator("#ovAnswer").inner_text()
        assert any(ch.isdigit() for ch in text) and "Unavailable" not in text
    # the raw controls and the other views are hidden until Advanced is switched on
    assert not page.locator("nav button[data-v='review']").is_visible()
    page.click("nav button[data-v='ask']")
    assert not page.locator("#segBackend").is_visible()
    page.click("#advBtn")
    assert page.locator("#segBackend").is_visible()
    assert page.locator("nav button[data-v='traces']").is_visible()
    page.click("#advBtn")
    assert not page.locator("#segBackend").is_visible()


def test_8_a_first_time_visitor_with_no_key_gets_an_answer_in_one_click(page, server):
    """The deployed case (item 9's done-when): no key saved and none prefilled, as on
    Render. The page must reach a useful answer in at most two clicks, show the
    definitions on the first screen, have the cold-start note, and make no call
    that fails (the nightly live check fails on any console error)."""
    def no_prefill(route):
        resp = route.fetch()
        cfg = resp.json()
        cfg["prefill_key"], cfg["auth_required"] = None, True
        route.fulfill(response=resp, json=cfg)

    failed, errors = [], []
    page.on("response", lambda r: r.status >= 400 and failed.append((r.status, r.url)))
    page.on("console", lambda m: m.type == "error" and errors.append(m.text))
    page.route("**/ui-config", no_prefill)
    page.goto(server + "/ui")
    page.evaluate("localStorage.clear()")
    page.reload(wait_until="networkidle")
    assert page.locator("#ovDefs").is_visible()            # definitions on the first screen
    assert page.locator("#coldNote").count() == 1          # the cold-start note exists
    page.click("#ovQuestions button >> nth=0")             # click 1
    page.wait_for_selector("#ovAnswer .metric", timeout=30_000)
    text = page.locator("#ovAnswer").inner_text()
    assert any(ch.isdigit() for ch in text) and "Unavailable" not in text
    assert failed == [] and errors == [], (failed, errors)


@pytest.mark.skipif(not REPLICAS, reason="two replicas only (E2E_REPLICAS=2, item 21)")
def test_9_two_replicas_share_approvals_traces_and_mcp(server):
    """Item 21's Done-when: a request routed to either replica sees the same
    approvals and traces, and /mcp works through the balancer too."""
    h = {"X-API-Key": KEY}
    seen = {httpx.get(server + "/health").headers.get("x-served-by") for _ in range(6)}
    assert seen == {"a", "b"}, seen       # the balancer reaches both
    p = httpx.post(server + "/propose", headers=h, json={"question": PROPOSE,
                                                         "proposed_by": "e2e-proposer"},
                   timeout=60).json()
    assert p["status"] == "pending_approval", p
    for path in (f"/approvals/{p['approval_id']}", f"/traces/{p['trace_id']}"):
        served = set()
        for _ in range(6):
            r = httpx.get(server + path, headers=h, timeout=10)
            assert r.status_code == 200, (path, r.status_code, r.text[:200])
            served.add(r.headers.get("x-served-by"))
        assert served == {"a", "b"}, (path, served)
    # the decision on one replica resumes the graph parked by the other
    d = httpx.post(server + f"/approvals/{p['approval_id']}", headers=h, timeout=60,
                   json={"decision": "reject", "decided_by": "e2e-reviewer",
                         "reason": "two-replica check"}).json()
    assert d["status"] == "resumed" and d["still_pending"] is False and not d["committed"], d
    assert d["approval_record"]["status"] == "rejected", d["approval_record"]
    rpc = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
           "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                      "clientInfo": {"name": "e2e", "version": "0"}}}
    mh = {"Authorization": f"Bearer {MCP_KEY}", "Accept": "application/json, text/event-stream"}
    served = set()
    for _ in range(4):
        r = httpx.post(server + "/mcp", headers=mh, json=rpc, timeout=10)
        assert r.status_code == 200, r.text[:200]
        served.add(r.headers.get("x-served-by"))
    assert served == {"a", "b"}, served
    call = {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
            "params": {"name": "query_analytics",
                       "arguments": {"sql": "SELECT count(*) AS n FROM gold_hospital_profile"}}}
    import json as _json
    for _ in range(2):   # a guarded tool call through either replica
        out = httpx.post(server + "/mcp", headers=mh, json=call, timeout=30).json()
        assert _json.loads(out["result"]["content"][0]["text"])["rows"][0]["n"] > 0, out
