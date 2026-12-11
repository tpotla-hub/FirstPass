"""LLM gateway: cache, hard budget, logging, retry, cost math, output validation.

No real API calls: a fake client stands in for anthropic.Anthropic. Spend is
logged to an llm_calls table in a throwaway schema (dropped afterwards), never
to the real one.
"""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from firstpass.config import get_settings
from firstpass.db import connect
from firstpass.llm import LLM, BudgetExceeded, LLMError, Request, cost_usd
from firstpass.llm_tasks import DupOutput, LabelOutput

SCHEMA = {"type": "object"}
GOOD = '{"labels": [{"label": "bug", "confidence": 0.8, "reason": "x"}]}'


class FakeClient:
    def __init__(self, replies, usage=(100, 0, 1000, 50)):
        self.replies, self.calls = list(replies), 0
        i, cw, cr, o = usage
        self.usage = SimpleNamespace(input_tokens=i, cache_creation_input_tokens=cw, cache_read_input_tokens=cr,
                                     output_tokens=o)
        self.messages = self

    def create(self, **params):
        self.calls += 1
        text = self.replies.pop(0)
        return SimpleNamespace(usage=self.usage, stop_reason="end_turn", _request_id=f"req_{self.calls}",
                               content=[SimpleNamespace(type="thinking", thinking=""),
                                        SimpleNamespace(type="text", text=text)])


@pytest.fixture()
def dburl():
    try:
        url = get_settings().database_url
        admin = connect(url, vector=False)
    except Exception as e:  # pragma: no cover
        pytest.skip(f"Postgres not available: {e}")
    schema = "test_llm_" + uuid.uuid4().hex[:8]
    admin.execute(f"CREATE SCHEMA {schema}")
    admin.execute(f"CREATE TABLE {schema}.llm_calls (LIKE public.llm_calls INCLUDING ALL)")
    admin.commit()
    sep = "&" if "?" in url else "?"
    yield url + f"{sep}options=-csearch_path%3D{schema}"
    admin.execute(f"DROP SCHEMA {schema} CASCADE")
    admin.commit()
    admin.close()


def make(dburl, tmp_path, replies, budget=3.0, **kw):
    llm = LLM(model="claude-haiku-5-5", budget_usd=budget, cache_dir=tmp_path, database_url=dburl, **kw)
    llm._client = FakeClient(replies) if replies is not None else None
    return llm


def req(user="issue text"):
    return Request("labels", "system prompt", user, SCHEMA, context={"labels": {"bug", "question"}})


def rows(llm):
    return llm._conn.execute("SELECT ok, cost_usd, input_tokens, cache_read_input_tokens, output_tokens "
                             "FROM llm_calls ORDER BY id").fetchall()


def test_cost_math_and_long_prompt_tier():
    u = dict(input_tokens=1_000_000, cache_creation_input_tokens=0, cache_read_input_tokens=0, output_tokens=0)
    assert cost_usd("claude-haiku-5-5", dict(u, input_tokens=10_000)) == pytest.approx(0.001)
    small = dict(input_tokens=2000, cache_creation_input_tokens=1000, cache_read_input_tokens=1000, output_tokens=400)
    assert cost_usd("claude-haiku-5-5", small) == pytest.approx((2000 * .10 + 1000 * .125 + 1000 * .01 + 400 * .5) / 1e6)
    # over 100K prompt tokens: every token at the long-prompt rates
    assert cost_usd("claude-haiku-5-5", dict(u, output_tokens=1000)) == pytest.approx(0.5 + 1000 * 2.5 / 1e6)


def test_call_logs_then_cache_is_free(dburl, tmp_path):
    llm = make(dburl, tmp_path, [GOOD])
    r = llm.call(req(), LabelOutput)
    assert not r.cached and r.parsed.scores() == {"bug": 0.8}
    assert r.cost_usd == pytest.approx((100 * .10 + 1000 * .01 + 50 * .5) / 1e6)
    again = llm.call(req(), LabelOutput)              # FakeClient has no replies left: must come from cache
    assert again.cached and again.cost_usd == 0 and again.billed_usd == pytest.approx(r.cost_usd)
    assert llm._client.calls == 1
    assert [x[0] for x in rows(llm)] == [True]       # cache hits are not logged
    # a different prompt is a different cache key
    with pytest.raises(IndexError):
        llm.call(req("other text"), LabelOutput)


def test_one_retry_on_invalid_output_and_both_calls_are_billed(dburl, tmp_path):
    llm = make(dburl, tmp_path, ["not json", GOOD])
    assert llm.call(req(), LabelOutput).parsed.labels[0].label == "bug"
    assert [x[0] for x in rows(llm)] == [False, True]
    assert all(x[1] > 0 for x in rows(llm))


def test_gives_up_after_one_retry(dburl, tmp_path):
    bad_label = '{"labels": [{"label": "wontfix", "confidence": 0.8, "reason": "x"}]}'
    llm = make(dburl, tmp_path, ["{}", bad_label])
    with pytest.raises(LLMError):
        llm.call(req(), LabelOutput)
    assert [x[0] for x in rows(llm)] == [False, False] and llm._client.calls == 2
    assert not any(tmp_path.rglob("*.json"))          # invalid output is never cached


def test_hard_budget_refuses_before_calling(dburl, tmp_path):
    llm = make(dburl, tmp_path, [GOOD], budget=0.0005)    # worst case of one call is ~$0.001
    with pytest.raises(BudgetExceeded):
        llm.call(req(), LabelOutput)
    assert llm._client.calls == 0 and rows(llm) == []


def test_budget_counts_all_recorded_spend(dburl, tmp_path):
    llm = make(dburl, tmp_path, [GOOD], budget=3.0)
    llm._conn.execute("INSERT INTO llm_calls (model, purpose, cache_key, cost_usd, ok) "
                      "VALUES ('claude-haiku-5-5', 'earlier run', 'k', 2.9995, true)")
    assert llm.spent() == pytest.approx(2.9995)
    with pytest.raises(BudgetExceeded):
        llm.call(req(), LabelOutput)
    assert llm._client.calls == 0


def test_dry_run_never_calls(dburl, tmp_path):
    llm = make(dburl, tmp_path, None, dry_run=True)
    with pytest.raises(LLMError):
        llm.call(req(), LabelOutput)
    est = llm.estimate([req(), req("b")], {"labels": 400})
    assert est["to_call"] == 2 and est["projected_usd"] > 0 and est["spent_so_far_usd"] == 0


def test_output_validation():
    ctx = {"labels": {"bug"}}
    with pytest.raises(ValidationError):
        LabelOutput.model_validate_json('{"labels": [{"label": "bug", "confidence": 1.5, "reason": ""}]}', context=ctx)
    with pytest.raises(ValidationError):
        LabelOutput.model_validate_json('{"labels": [{"label": "enhancement", "confidence": .5, "reason": ""}]}',
                                        context=ctx)
    ok = '{"candidates": [{"id": "C1", "probability": 0.6, "reason": "r"}]}'
    assert DupOutput.model_validate_json(ok, context={"ids": ["C1"]})
    with pytest.raises(ValidationError):                  # missing a candidate
        DupOutput.model_validate_json(ok, context={"ids": ["C1", "C2"]})
    with pytest.raises(ValidationError):                  # probability out of range
        DupOutput.model_validate_json('{"candidates": [{"id": "C1", "probability": 1.2, "reason": "r"}]}',
                                      context={"ids": ["C1"]})


def test_daily_cap_counts_only_today(dburl, tmp_path):
    llm = make(dburl, tmp_path, [GOOD], budget=3.0, daily_cap_usd=0.05, daily_cap_prefix="shadow_")
    llm._conn.execute("""INSERT INTO llm_calls (model, purpose, cache_key, cost_usd, called_at, ok)
                         VALUES ('m', 'shadow_labels', 'k1', 1.00, now() - interval '2 days', true),
                                ('m', 'labels', 'k2', 0.50, now(), true),
                                ('m', 'shadow_labels', 'k3', 0.049, now(), true)""")
    # only today's shadow calls count towards the daily cap
    assert abs(llm.spent_today() - 0.049) < 1e-9 and llm.spent() > 1.5
    with pytest.raises(BudgetExceeded, match="daily cap"):
        llm.call(Request("shadow_labels", "s", "u", SCHEMA, max_tokens=2000), LabelOutput)
