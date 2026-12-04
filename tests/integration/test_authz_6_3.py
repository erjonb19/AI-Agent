"""SECURITY_STANDARDS 6.3, "Required tests", for every protected resource:

1. an unauthenticated request is rejected (401);
2. user B cannot read, update or delete user A's record (403 or 404);
3. a non-admin cannot call admin functions;
4. a user cannot change protected fields (role, owner, status) by adding them
   to the payload.

The per-route role table is in tests/integration/test_user_keys.py
(`test_each_role_is_refused_outside_its_rights`, `test_roles_hold_on_v1_paths`,
`test_an_unlisted_route_needs_admin`); this file adds the cross-user cases: one
user reaching another's approval or rating by its id, and protected fields
smuggled into a body.

The resources with an owner are an approval (its proposer, and after an
escalation its assigned reviewer) and an answer's rating (whoever gave it).
Traces and /metrics hold every user's questions, so they are admin-only.
"""

import pytest

from tests.integration.test_user_keys import (  # noqa: F401 -- fixtures
    OWNER,
    _key,
    _real_queue,
    env,
)

pytest.importorskip("httpx")


# ---- 1. unauthenticated: every protected route, every method -----------------


def test_every_protected_route_refuses_a_request_without_a_key(env):
    m, c, store, _ = env
    checked = 0
    for route in m.app.routes:
        path = getattr(route, "path", "")
        if not path or path in m.PUBLIC_ROUTES or path.startswith("/docs"):
            continue
        for method in sorted(getattr(route, "methods", None) or {"POST"}):
            if method in ("HEAD", "OPTIONS"):
                continue
            url = path.replace("{approval_id}", "a1").replace("{trace_id}", "t1")
            r = c.request(method, url, json={})
            assert r.status_code == 401, (method, url, r.status_code, r.text[:120])
            checked += 1
    assert checked >= 15, checked  # the sweep really covered the API


# ---- 2. user B and user A's approval ------------------------------------------


def test_another_analyst_cannot_read_or_decide_an_approval_by_its_id(env):
    """Ann's queued approval: Bob, an analyst, gets 403 for it by id, and so does
    a viewer -- reading and deciding approvals is a reviewer's right."""
    m, c, keys, tmp_path = env
    store, aid = _real_queue(m, tmp_path)  # proposed by "ann"
    for role in ("analyst", "viewer"):
        h = _key(keys, f"bob.{role}", role)
        assert c.get(f"/approvals/{aid}", headers=h).status_code == 403, role
        r = c.post(f"/approvals/{aid}", headers=h, json={"decision": "approve"})
        assert r.status_code == 403, (role, r.text)
    assert store.get(aid)["status"] == "pending"  # nothing changed


def test_after_an_escalation_only_the_assigned_reviewer_can_decide(env):
    """Escalated to Vera: another reviewer, Rob, is refused on that id; Vera can."""
    m, c, keys, tmp_path = env
    store, aid = _real_queue(m, tmp_path)
    keys.create("vera", "reviewer")
    rob, vera = _key(keys, "rob", "reviewer"), _key(keys, "vera", "reviewer")
    r = c.post(
        f"/approvals/{aid}", headers=rob, json={"decision": "escalate", "escalated_to": "vera"}
    )
    assert r.status_code == 200, r.text
    r = c.post(f"/approvals/{aid}", headers=rob, json={"decision": "approve"})
    assert r.status_code == 400 and store.get(aid)["status"] == "pending", r.text
    other = _key(keys, "rita", "reviewer")
    r = c.post(f"/approvals/{aid}", headers=other, json={"decision": "approve"})
    assert r.status_code == 400 and store.get(aid)["status"] == "pending", r.text
    r = c.post(f"/approvals/{aid}", headers=vera, json={"decision": "approve"})
    assert r.status_code == 200 and store.get(aid)["status"] == "approved", r.text


def test_a_reviewer_cannot_decide_as_someone_else_by_typing_their_name(env):
    """With a key, `decided_by` in the body is ignored: the key's user decides."""
    m, c, keys, tmp_path = env
    store, aid = _real_queue(m, tmp_path)
    r = c.post(
        f"/approvals/{aid}",
        headers=_key(keys, "rob", "reviewer"),
        json={"decision": "reject", "decided_by": "vera", "reason": "x"},
    )
    assert r.status_code == 200, r.text
    assert store.history(aid)[-1]["decided_by"] == "rob"


# ---- 2. user B and user A's rating --------------------------------------------


def _trace(c, h):
    r = c.post("/raw-sql", headers=h, json={"sql": "SELECT 1 AS n"})
    assert r.status_code == 200, r.text
    return r.json()["trace_id"]


@pytest.fixture
def rated(env, tmp_path, monkeypatch):
    import feedback

    monkeypatch.setattr(feedback, "FEEDBACK_DB", str(tmp_path / "feedback_6_3.sqlite"))
    m, c, keys, _ = env
    m._STATE.pop("feedback", None)
    ann = _key(keys, "ann", "analyst")
    tid = _trace(c, ann)
    assert (
        c.post("/feedback", headers=ann, json={"trace_id": tid, "rating": "up"}).status_code == 200
    )
    return m, c, keys, ann, tid


def test_another_user_cannot_overwrite_a_rating(rated):
    m, c, keys, ann, tid = rated
    bob = _key(keys, "bob", "analyst")
    r = c.post(
        "/feedback", headers=bob, json={"trace_id": tid, "rating": "down", "reason": "bob was here"}
    )
    assert r.status_code == 403, r.text
    fb = c.get("/metrics", headers=OWNER).json()["feedback"]
    assert fb["up"] == 1 and fb["down"] == 0  # Ann's rating stands


def test_the_rater_can_change_their_own_rating_and_an_admin_can_replace_any(rated):
    m, c, keys, ann, tid = rated
    r = c.post("/feedback", headers=ann, json={"trace_id": tid, "rating": "down"})
    assert r.status_code == 200, r.text
    admin = _key(keys, "ada", "admin")
    assert (
        c.post("/feedback", headers=admin, json={"trace_id": tid, "rating": "up"}).status_code
        == 200
    )


@pytest.fixture
def asked(env, tmp_path, monkeypatch):
    """Ann has asked a question (a trace) that nobody has rated yet."""
    import feedback

    monkeypatch.setattr(feedback, "FEEDBACK_DB", str(tmp_path / "feedback_asker.sqlite"))
    m, c, keys, _ = env
    m._STATE.pop("feedback", None)
    ann = _key(keys, "ann", "analyst")
    return m, c, keys, ann, _trace(c, ann)


def test_another_user_cannot_be_first_to_rate_someone_elses_answer(asked):
    """Review of #199: the rating belonged to whoever rated FIRST, so Bob could
    rate Ann's answer before her and lock her out of it. Now only the person who
    asked (or an admin) may rate an answer."""
    m, c, keys, ann, tid = asked
    bob = _key(keys, "bob", "analyst")
    r = c.post("/feedback", headers=bob, json={"trace_id": tid, "rating": "down"})
    assert r.status_code == 403, r.text
    r = c.post("/feedback", headers=ann, json={"trace_id": tid, "rating": "up"})
    assert r.status_code == 200, r.text  # Ann can still rate her own answer
    fb = c.get("/metrics", headers=OWNER).json()["feedback"]
    assert fb["up"] == 1 and fb["down"] == 0


def test_an_admin_may_rate_anyones_answer(asked):
    m, c, keys, ann, tid = asked
    admin = _key(keys, "ada", "admin")
    r = c.post("/feedback", headers=admin, json={"trace_id": tid, "rating": "down"})
    assert r.status_code == 200, r.text


def test_a_trace_with_no_asker_keeps_the_old_rule(asked):
    """A trace recorded before the asker was (or by a path that records none):
    anyone who may rate can rate it first, as before."""
    import tracing

    m, c, keys, ann, _ = asked
    with tracing.get_tracer().trace("run", mode="raw-sql") as tid:  # no asking(): no asker
        pass
    bob = _key(keys, "bob", "analyst")
    r = c.post("/feedback", headers=bob, json={"trace_id": tid, "rating": "down"})
    assert r.status_code == 200, r.text


def test_the_asker_is_recorded_when_the_trace_is_created(tmp_path):
    """Review of #206: written when the trace row is created, so there is no
    window before it is set and no separate write that can fail on its own."""
    import tracing

    t = tracing.Tracer(str(tmp_path / "traces.sqlite"), exporter=False)
    with tracing.asking("ann"), t.preserved():
        tid = t.start_trace("run")
        assert t.asker(tid) == "ann"  # before the run ends
    with t.preserved():
        assert t.asker(t.start_trace("run")) is None  # outside asking(): nobody


def test_feedback_refuses_when_the_asker_cannot_be_read(asked, monkeypatch):
    """Fail closed: an unreadable trace store is a 503, never the old rule."""
    import tracing

    m, c, keys, ann, tid = asked
    tracer = tracing.get_tracer()

    def broken(trace_id):
        raise RuntimeError("trace store unavailable")

    monkeypatch.setattr(tracer, "asker", broken)
    bob = _key(keys, "bob", "analyst")
    r = c.post("/feedback", headers=bob, json={"trace_id": tid, "rating": "down"})
    assert r.status_code == 503, r.text


def test_the_asker_is_not_in_the_trace_anyone_reads(asked):
    """The asker is kept beside the trace, never in its attrs or spans (what
    /traces returns and what the OTLP export sends)."""
    m, c, keys, _, _ = asked
    tid = _trace(c, _key(keys, "quinby_asker", "analyst"))
    body = c.get(f"/traces/{tid}", headers=OWNER).text
    assert "quinby_asker" not in body, body[:300]


def test_ratings_stored_before_the_rater_column_get_it_added(tmp_path):
    """The deploy's table predates `rated_by`: opening the store adds it."""
    import state_db
    from feedback import FeedbackStore

    path = str(tmp_path / "old_feedback.sqlite")
    with state_db.connect(path) as con:
        con.execute("DROP TABLE IF EXISTS answer_feedback")
        con.execute(
            "CREATE TABLE answer_feedback (trace_id TEXT PRIMARY KEY, rating TEXT NOT NULL, "
            "reason TEXT, rated_at TEXT NOT NULL)"
        )
        con.execute("INSERT INTO answer_feedback VALUES ('t-old', 'up', NULL, '2999-01-01')")
    s = FeedbackStore(path)
    s.rate("t-old", "down", rated_by="bob")  # a legacy row has no rater: replaceable
    with pytest.raises(PermissionError):
        s.rate("t-old", "up", rated_by="carol")  # now it is bob's
    s.rate("t-old", "up", rated_by="carol", may_replace_others=True)
    if not state_db.is_postgres():
        with state_db.connect(path) as con:
            con.execute("DROP TABLE answer_feedback")


# ---- 3. admin functions --------------------------------------------------------


@pytest.mark.parametrize("path", ["/metrics", "/traces", "/traces/t1"])
@pytest.mark.parametrize("role", ["viewer", "analyst", "reviewer"])
def test_admin_routes_refuse_every_lower_role(env, role, path):
    m, c, keys, _ = env
    assert c.get(path, headers=_key(keys, f"u.{role}", role)).status_code == 403


# ---- 4. protected fields in the payload ------------------------------------------


@pytest.mark.parametrize(
    "extra",
    [
        {"identity": "key"},
        {"assigned_to": "rob"},
        {"status": "approved"},
        {"role": "admin"},
        {"proposed_by": "rob"},
    ],
)
def test_a_decision_body_cannot_carry_protected_fields(env, extra):
    m, c, keys, tmp_path = env
    store, aid = _real_queue(m, tmp_path)
    r = c.post(
        f"/approvals/{aid}",
        headers=_key(keys, "rob", "reviewer"),
        json={"decision": "approve", **extra},
    )
    assert r.status_code == 422, (extra, r.status_code, r.text[:160])
    assert store.get(aid)["status"] == "pending"


@pytest.mark.parametrize("extra", [{"role": "admin"}, {"identity": "key"}, {"user": "ann"}])
def test_other_bodies_cannot_carry_identity_or_role(env, extra):
    m, c, keys, _ = env
    h = _key(keys, "al", "analyst")
    for path, body in (
        ("/raw-sql", {"sql": "SELECT 1 AS n"}),
        ("/feedback", {"trace_id": "t1", "rating": "up"}),
    ):
        r = c.post(path, headers=h, json={**body, **extra})
        assert r.status_code == 422, (path, extra, r.status_code, r.text[:160])
