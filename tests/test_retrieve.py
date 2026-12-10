"""Retrieval and THE LEAKAGE RULE.

Pure-function tests always run. The integration tests build a throwaway schema
in the local Postgres (docker) with synthetic issues and are skipped if the DB
is unreachable. They are designed to FAIL if any future issue, the query issue
itself, a future label, or a future duplicate/fix/release fact can come back.
"""

import uuid
from datetime import datetime, timedelta, timezone

import numpy as np
import pytest

from firstpass import retrieve
from firstpass.db import SCHEMA_FILE

T0 = datetime(2024, 1, 1, tzinfo=timezone.utc)


def d(days):
    return T0 + timedelta(days=days)


# ---- pure ------------------------------------------------------------------------

def test_rrf_combines_and_orders():
    out = retrieve.rrf([(1, .9), (2, .8), (3, .7)], [(3, 9.), (1, 5.)])
    assert [n for n, _ in out] == [1, 3, 2]


def test_state_as_of():
    evs = [dict(event="closed", created_at=d(5)), dict(event="reopened", created_at=d(8)),
           dict(event="closed", created_at=d(12))]
    assert retrieve.state_as_of(evs, d(12), d(4)) == "open"
    assert retrieve.state_as_of(evs, d(12), d(6)) == "closed"
    assert retrieve.state_as_of(evs, d(12), d(9)) == "open"
    assert retrieve.state_as_of(evs, d(12), d(12)) == "open"   # strictly before
    assert retrieve.state_as_of([], d(3), d(4)) == "closed"    # no events: fall back to closed_at
    assert retrieve.state_as_of([], d(3), d(2)) == "open"


# ---- integration: synthetic corpus in a temporary schema ---------------------------

def _vec(seed, base=None, noise=0.0):
    rng = np.random.default_rng(seed)
    v = base.copy() if base is not None else rng.normal(size=384)
    v = v + noise * rng.normal(size=384)
    return (v / np.linalg.norm(v)).astype(np.float32)


@pytest.fixture(scope="module")
def db():
    try:
        from firstpass.db import connect
        conn = connect()
    except Exception as e:  # pragma: no cover
        pytest.skip(f"Postgres not available: {e}")
    schema = "test_" + uuid.uuid4().hex[:10]
    conn.execute(f"CREATE SCHEMA {schema}")
    conn.execute(f"SET search_path TO {schema}, public")
    conn.execute(SCHEMA_FILE.read_text())

    q = _vec(1)
    text = "get_text crashes with segmentation fault on scanned pdf"
    # number: (created, vector, text)
    issues = {
        1: (d(1), _vec(2, q, 0.3), text),                # similar, past
        2: (d(2), _vec(3, q, 0.5), text),                # similar, past
        3: (d(3), _vec(4), "unrelated feature request about fonts"),
        4: (d(10), q, text),                             # THE QUERY
        5: (d(10), q, text),                             # created exactly at as_of: not eligible
        6: (d(20), q, text),                             # future clone of the query
    }
    for n, (c, v, txt) in issues.items():
        conn.execute("INSERT INTO issues (number, title, body, state, author, created_at, updated_at) "
                     "VALUES (%s, %s, %s, 'open', 'u', %s, %s)", (n, txt, txt, c, c))
        conn.execute("""INSERT INTO parsed_issues (issue_number, parse_version, error_lines, primary_error,
                        code_block_count, code_blocks, has_attachment, has_pdf, has_image, attachments, clean_text)
                        VALUES (%s, 1, '[]', 'Crash: segmentation fault', 0, '[]', false, false, false, '[]', %s)""",
                     (n, txt))
        conn.execute("INSERT INTO issue_embeddings (issue_number, model, parse_version, embedding, fts) "
                     "VALUES (%s, 'test', 1, %s, setweight(to_tsvector('english', %s), 'A'))", (n, v, txt))
    # Labels on candidate 1: 'bug' before as_of, then swapped to 'not a bug' after as_of.
    for eid, lab, act, when in [(1, "bug", "labeled", d(2)), (2, "bug", "unlabeled", d(15)),
                                (3, "not a bug", "labeled", d(15)), (4, "documentation bug", "labeled", d(9))]:
        conn.execute("INSERT INTO label_events VALUES (%s, 1, %s, %s, 'maint', %s)", (eid, lab, act, when))
    # Candidate 2: closed before as_of; marked duplicate of #1 AFTER as_of; label resolved via late comment.
    conn.execute("INSERT INTO timeline_events (id, issue_number, event, created_at) VALUES ('c1', 2, 'closed', %s)", (d(5),))
    conn.execute("INSERT INTO comments VALUES (900, 2, 'maint', 'MEMBER', 'see #1', %s, %s)", (d(11), d(11)))
    conn.execute("INSERT INTO duplicate_links VALUES (2, 1, 'comment', 'comment:900:1', 'comment:900', 'maint', 'MEMBER', %s)", (d(11),))
    conn.execute("INSERT INTO duplicate_links VALUES (2, 1, 'label', 'event:77', 'comment:900', 'maint', NULL, %s)", (d(6),))
    # Candidate 1: fixed by a PR merged after as_of; released after as_of.
    conn.execute("INSERT INTO pull_requests (number, title, state, created_at, updated_at, merged_at) "
                 "VALUES (50, 'fix', 'closed', %s, %s, %s)", (d(8), d(16), d(16)))
    conn.execute("INSERT INTO issue_fixes VALUES (1, 50, 'pr_body', %s)", (d(8),))
    conn.execute("INSERT INTO issue_releases VALUES (1, '9.9', 'release_notes', %s)", (d(17),))
    conn.execute("INSERT INTO issue_releases VALUES (1, 'next', 'changes_txt', NULL)")
    yield conn
    conn.rollback()  # nothing was committed: the schema and its data disappear
    conn.close()


@pytest.mark.parametrize("mode", ["vector", "keyword", "hybrid", "error"])
def test_no_future_issue_and_no_self(db, mode):
    as_of = d(10)  # == created_at of the query (#4) and of #5
    res = retrieve.search(db, 4, k=10, mode=mode)
    nums = [c.number for c in res]
    assert nums, "expected some past candidates"
    assert 4 not in nums, "query issue returned"
    assert 5 not in nums, "issue created exactly at as_of returned (must be strictly before)"
    assert 6 not in nums, "FUTURE issue returned"
    assert all(c.created_at < as_of for c in res)


def test_explicit_as_of_earlier_shrinks_corpus(db):
    res = retrieve.search(db, 4, k=10, mode="hybrid", as_of=d(2))
    assert [c.number for c in res] == [1]


def test_candidate_facts_are_as_of_not_current(db):
    res = {c.number: c for c in retrieve.search(db, 4, k=10, mode="vector")}
    c1, c2 = res[1], res[2]
    # labels: 'bug' (d2) and aliased 'documentation issue' (d9); the d15 swap is in the future
    assert c1.labels == {"bug", "documentation issue"}
    assert "not a bug" not in c1.labels, "FUTURE label returned"
    # fix PR merged and release published after as_of; 'next' has no date
    assert c1.fixed_by_prs == [] and c1.fixed_in == []
    # #2 was closed at d5 -> closed; its label-signal (d6) is known, but the original
    # was only named in a comment at d11 -> duplicate_of must be empty at d10
    assert c2.state == "closed"
    assert c2.is_duplicate is True
    assert c2.duplicate_of == [], "FUTURE duplicate target returned"


def test_facts_appear_once_time_passes(db):
    # Same corpus, later as_of: the future facts become visible (sanity check of the test itself).
    res = {c.number: c for c in retrieve.search(db, 6, k=10, mode="vector")}  # query #6, as_of d20
    assert res[1].labels == {"not a bug", "documentation issue"}
    assert res[1].fixed_by_prs == [50] and res[1].fixed_in == ["9.9"]
    assert res[2].duplicate_of == [1]
    assert 4 in res and 5 in res
