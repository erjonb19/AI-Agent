"""Backlog item 22: per-key daily caps on model runs (llm_budget.KeyBudget).

Same pattern as the global budget (test_llm_budget.py): worst case reserved
before the run, settled after, fail closed when the store is down; plus one
key's spending never touches another's.
"""

import os
import sys
import threading
from datetime import datetime, timedelta, timezone

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

import llm_budget  # noqa: E402
from llm_budget import BudgetExceeded, DailyBudget, KeyBudget  # noqa: E402


def _clock(start):
    t = {"now": start}
    return t, lambda: t["now"]


def _path(tmp_path):
    import state_db

    return None if state_db.is_postgres() else str(tmp_path / "keys_budget.sqlite")


@pytest.mark.parametrize("stored", [False, True])
def test_each_key_has_its_own_run_cap_and_it_resets_at_midnight(tmp_path, stored):
    t, now = _clock(datetime(2026, 11, 30, 23, 0, tzinfo=timezone.utc))
    path = _path(tmp_path) if stored else None
    b = KeyBudget(max_runs=2, max_usd=100, now=now, store_path=path)
    if not stored:
        b._store = lambda: None  # the in-memory path, whatever the suite's backend
    b.reserve("aaaaaaaaaaaa", 0.0)
    b.reserve("aaaaaaaaaaaa", 0.0)
    with pytest.raises(BudgetExceeded) as e:
        b.reserve("aaaaaaaaaaaa", 0.0)
    assert "this key's daily limit of 2" in e.value.reason and e.value.retry_after <= 3600
    b.reserve("bbbbbbbbbbbb", 0.0)  # another key is untouched
    t["now"] += timedelta(hours=2)  # the next UTC day
    b.reserve("aaaaaaaaaaaa", 0.0)
    assert b.status("aaaaaaaaaaaa")["runs"] == 1


def test_the_cost_cap_is_checked_against_the_worst_case_and_settled(tmp_path):
    _, now = _clock(datetime(2026, 11, 30, 12, tzinfo=timezone.utc))
    b = KeyBudget(max_runs=100, max_usd=0.10, now=now, store_path=_path(tmp_path))
    r = b.reserve("cccccccccccc", 0.08)
    with pytest.raises(BudgetExceeded) as e:
        b.reserve("cccccccccccc", 0.08)  # 0.16 worst case would pass the cap
    assert "$0.10" in e.value.reason
    b.settle(r, 0.01)  # it really cost a cent
    b.reserve("cccccccccccc", 0.08)  # 0.09 now fits
    assert b.status("cccccccccccc")["est_usd"] == pytest.approx(0.09)


def test_release_gives_back_a_run_that_never_started(tmp_path):
    _, now = _clock(datetime(2026, 11, 30, 12, tzinfo=timezone.utc))
    for b in (
        KeyBudget(max_runs=1, max_usd=1, now=now, store_path=_path(tmp_path)),
        DailyBudget(max_runs=1, max_usd=1, now=now, store_path=_path(tmp_path)),
    ):
        r = b.reserve("dddddddddddd", 0.5) if isinstance(b, KeyBudget) else b.reserve(0.5)
        b.release(r)
        st = b.status("dddddddddddd") if isinstance(b, KeyBudget) else b.status()
        assert (st["runs"], st["est_usd"]) == (0, 0.0), st


def test_concurrent_runs_on_one_key_never_pass_its_cap(tmp_path):
    _, now = _clock(datetime(2026, 11, 30, 12, tzinfo=timezone.utc))
    path = _path(tmp_path)
    KeyBudget(now=now, store_path=path).status("eeeeeeeeeeee")  # create the table first
    ok, refused = [], []

    def run():
        b = KeyBudget(now=now, store_path=path, max_runs=5, max_usd=100)
        try:
            b.reserve("eeeeeeeeeeee", 0.0)
            ok.append(1)
        except BudgetExceeded:
            refused.append(1)

    threads = [threading.Thread(target=run) for _ in range(20)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    assert len(ok) == 5 and len(refused) == 15


def test_an_unreachable_store_refuses_the_run(tmp_path, monkeypatch):
    _, now = _clock(datetime(2026, 11, 30, 12, tzinfo=timezone.utc))
    b = KeyBudget(now=now, store_path=str(tmp_path / "kb.sqlite"))

    def down(*a, **k):
        raise OSError("connection refused")

    monkeypatch.setattr(llm_budget._Store, "charge", down)
    with pytest.raises(BudgetExceeded) as e:
        b.reserve("ffffffffffff", 0.0)
    assert e.value.unavailable


@pytest.mark.parametrize("bad", ["", "a|b"])
def test_a_key_budget_needs_a_plain_key_id(bad):
    with pytest.raises(ValueError):
        KeyBudget().reserve(bad, 0.0)


def test_only_known_tables_reach_the_sql():
    with pytest.raises(ValueError):
        llm_budget._Store("x.sqlite", "llm_budget_day; DROP TABLE api_keys")
