"""Shadow mode: scoring rules, running metrics, and the read-only conditional poller."""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from firstpass.config import get_settings
from firstpass.db import connect
from firstpass.shadow import Shadow, score_prediction, summarize

T0 = datetime(2026, 12, 1, tzinfo=timezone.utc)
PLAN = dict(post=True, labels=[dict(label="bug", confidence=0.8, similar=[1])],
            missing=[dict(field="reproduction", name="sample file")])


def test_not_scored_before_action_or_seven_days():
    assert score_prediction(PLAN, T0, None, T0 + timedelta(days=2)) is None
    assert score_prediction(PLAN, T0, dict(first_action_at=None), T0 + timedelta(days=6)) is None


def test_scored_when_maintainer_acts_and_final_after_seven_days():
    out = dict(first_action_at=T0 + timedelta(hours=3), first_reply_at=T0 + timedelta(hours=3),
               triage_labels=["upstream bug"], asked=["reproduction"])
    s = score_prediction(PLAN, T0, out, T0 + timedelta(days=1))
    assert s["reason"] == "maintainer_acted" and not s["final"]
    d = s["details"]
    # upstream bug is merged into bug, as the policy suggests it
    assert (d["label_tp"], d["label_fp"], d["label_fn"], d["ask_hits"]) == (1, 0, 0, 1)
    s2 = score_prediction(PLAN, T0, dict(first_action_at=None, triage_labels=["question"]), T0 + timedelta(days=8))
    assert s2["final"] and s2["reason"] == "seven_days"
    assert (s2["details"]["label_tp"], s2["details"]["label_fp"], s2["details"]["label_fn"]) == (0, 1, 1)
    m = summarize([s, s2])
    assert m["label_precision"] == 0.5 and m["label_recall"] == 0.5 and m["ask_precision"] == 0.5 and m["final"] == 1


class GetOnlyClient:
    """Fake GitHub client exposing only get(); any other HTTP verb would fail loudly."""

    def __init__(self, pages):
        self.pages, self.requests = list(pages), []
        self.rate = SimpleNamespace(calls=0, remaining=5000)

    def get(self, url, params=None, headers=None):
        self.requests.append((url, dict(params or {}), dict(headers or {})))
        self.rate.calls += 1
        status, body, hdrs = self.pages.pop(0)
        return SimpleNamespace(status_code=status, json=lambda: body, headers=hdrs)

    def __getattr__(self, name):            # post/patch/put/delete do not exist
        raise AssertionError(f"shadow mode must only GET, tried {name}")


@pytest.fixture()
def conn():
    try:
        c = connect(get_settings().database_url, vector=False)
    except Exception as e:  # pragma: no cover
        pytest.skip(f"Postgres not available: {e}")
    schema = "test_shadow_" + uuid.uuid4().hex[:8]
    c.execute(f"CREATE SCHEMA {schema}")
    c.execute(f"CREATE TABLE {schema}.shadow_state (LIKE public.shadow_state INCLUDING ALL)")
    c.execute(f"CREATE TABLE {schema}.issues (LIKE public.issues INCLUDING ALL)")
    c.execute(f"SET search_path = {schema}")
    c.commit()
    yield c
    c.execute("SET search_path = public")
    c.execute(f"DROP SCHEMA {schema} CASCADE")
    c.commit()
    c.close()


def test_poller_uses_conditional_get_and_skips_prs(conn, monkeypatch):
    monkeypatch.setattr("firstpass.shadow.next_link", lambda r: None)
    items = [dict(number=1, updated_at="2026-12-10T10:00:00Z"),
             dict(number=2, updated_at="2026-12-10T11:00:00Z", pull_request={})]
    client = GetOnlyClient([(200, items, {"etag": 'W/"abc"', "last-modified": "Thu, 10 Dec 2026 11:00:00 GMT"}),
                            (304, [], {})])
    sh = Shadow(conn, client, "o/r")
    sh.set_state("issues_list", {"since": "2026-12-01T00:00:00Z"})
    got = sh.poll_issues()
    assert client.requests[0][1]["since"] == "2026-12-01T00:00:00Z" and not client.requests[0][2]
    assert [i["number"] for i in got] == [1]                       # PR skipped
    st = sh.state("issues_list")
    assert st["since"] == "2026-12-10T11:00:00Z" and st["etag"] == 'W/"abc"'
    # unchanged repo: the next poll sends the same URL with If-None-Match and gets a free 304
    assert sh.poll_issues() == []
    url, params, headers = client.requests[-1]
    assert params["since"] == "2026-12-10T11:00:00Z" and headers["If-None-Match"] == 'W/"abc"'
    assert headers["If-Modified-Since"].startswith("Thu, 10 Dec 2026")
    assert sh.state("issues_list")["last_status"] == 304


def test_labels_unscored_without_maintainer_type_label():
    out = dict(first_action_at=T0 + timedelta(hours=1), first_reply_at=T0 + timedelta(hours=1),
               triage_labels=[], asked=[])
    d = score_prediction(PLAN, T0, out, T0 + timedelta(days=8))["details"]
    assert not d["has_truth"] and d["labels"] == {} and d["label_fp"] == 0
    assert summarize([dict(final=True, details=d)])["label_precision"] is None
