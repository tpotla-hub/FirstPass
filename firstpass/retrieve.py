"""Similar-issue retrieval: vector, keyword (BM25 over Postgres FTS), hybrid (RRF).

THE LEAKAGE RULE is enforced here, not by callers:
  1. only issues with created_at < as_of are eligible (strictly before);
  2. the query issue itself is never returned;
  3. everything returned about a candidate (labels, state, duplicate links,
     fixes, releases) is reconstructed as it was at as_of from timestamped
     events; current snapshots (issue_labels, issues.state) are never used.
  Corpus statistics for keyword search (document frequencies, average length)
  are also computed over the eligible set only.

Known limitation: titles, bodies and therefore embeddings are the *current*
text; edits made after as_of are invisible to us (REST has no body history).
"""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime

import numpy as np
import psycopg

from firstpass.labels import labels_as_of, load_label_classes

MODES = ("vector", "keyword", "hybrid", "error")
RRF_K = 60
BM25_K1, BM25_B = 1.2, 0.75
MAX_QUERY_TERMS = 64
FIELD_WEIGHT = {"A": 3, "B": 2, "C": 1, "D": 1}  # title, errors, -, body


@dataclass
class Candidate:
    number: int
    title: str
    created_at: datetime
    rank: int
    score: float                    # mode-specific (cosine, BM25, RRF)
    vector_sim: float | None = None
    vector_rank: int | None = None
    keyword_rank: int | None = None
    # --- facts as of as_of ---
    labels: set[str] = field(default_factory=set)          # all labels (aliased)
    triage_labels: set[str] = field(default_factory=set)   # TRIAGE class only
    state: str = "open"
    duplicate_of: list[int] = field(default_factory=list)  # known originals
    is_duplicate: bool = False                              # any duplicate signal
    fixed_by_prs: list[int] = field(default_factory=list)
    fixed_in: list[str] = field(default_factory=list)       # release tags


@dataclass
class Query:
    number: int | None              # None for an issue not in the DB
    created_at: datetime | None
    vector: np.ndarray
    lexemes: list[str]
    primary_error: str | None


# --------------------------------------------------------------------------
# Query construction
# --------------------------------------------------------------------------

def query_for_issue(conn: psycopg.Connection, number: int) -> Query:
    """Query built from the issue's own stored text (its embedding and FTS lexemes)."""
    row = conn.execute("""SELECT i.created_at, e.embedding, array(SELECT lexeme FROM unnest(e.fts)),
                                 p.primary_error
                          FROM issues i JOIN issue_embeddings e ON e.issue_number = i.number
                          LEFT JOIN parsed_issues p ON p.issue_number = i.number
                          WHERE i.number = %s""", (number,)).fetchone()
    if row is None:
        raise KeyError(f"issue {number} has no embedding")
    vec = row[1].to_numpy() if hasattr(row[1], "to_numpy") else row[1]
    return Query(number, row[0], np.asarray(vec, dtype=np.float32), list(row[2] or []), row[3])


def query_for_text(conn: psycopg.Connection, title: str, body: str | None) -> Query:
    """Query for a new issue that is not in the DB (live / shadow mode)."""
    from firstpass.embed import embed_texts
    from firstpass.parse import build_specs, parse_issue
    specs = build_specs([dict(name=n, content=c, first_seen_at=f, last_seen_at=l) for n, c, f, l in
                         conn.execute("SELECT name, content, first_seen_at, last_seen_at FROM issue_templates")])
    p = parse_issue(title, body, specs)
    errors = " ".join(e["normalized"] for e in p["error_lines"])
    lex = conn.execute("""SELECT array(SELECT lexeme FROM unnest(
                              setweight(to_tsvector('english', %s), 'A')
                           || setweight(to_tsvector('english', %s), 'B')
                           || setweight(to_tsvector('english', %s), 'D')))""",
                       (title, errors, p["clean_text"])).fetchone()[0]
    return Query(None, None, embed_texts([p["clean_text"]])[0], list(lex or []), p["primary_error"])


# --------------------------------------------------------------------------
# Rankers (each returns [(number, score)] best first, eligible issues only)
# --------------------------------------------------------------------------

_ELIGIBLE = "i.created_at < %(as_of)s AND i.number <> %(self)s"


def _params(q: Query, as_of: datetime, **kw) -> dict:
    return {"as_of": as_of, "self": q.number if q.number is not None else -1, **kw}


def vector_rank(conn, q: Query, as_of: datetime, pool: int, exact: bool = True) -> list[tuple[int, float]]:
    with conn.transaction():
        if exact:  # deterministic exact scan (backtests)
            conn.execute("SET LOCAL enable_indexscan = off")
        else:      # HNSW with filtering: keep scanning until enough eligible rows
            conn.execute("SET LOCAL hnsw.iterative_scan = strict_order")
            conn.execute("SET LOCAL hnsw.ef_search = 200")
        rows = conn.execute(f"""
            SELECT i.number, 1 - (e.embedding <=> %(v)s) AS sim
            FROM issue_embeddings e JOIN issues i ON i.number = e.issue_number
            WHERE {_ELIGIBLE}
            ORDER BY e.embedding <=> %(v)s, i.number LIMIT %(pool)s""",
            _params(q, as_of, v=q.vector, pool=pool)).fetchall()
        # SET LOCAL outlives the savepoint; restore defaults for later queries
        conn.execute("SET LOCAL enable_indexscan = on")
        conn.execute("SET LOCAL hnsw.iterative_scan = off")
        conn.execute("SET LOCAL hnsw.ef_search = 40")
    return [(n, float(s)) for n, s in rows]


def keyword_rank(conn, q: Query, as_of: datetime, pool: int) -> list[tuple[int, float]]:
    """BM25 over the tsvector. Field weights via lexeme weights (A title x3,
    B errors x2, D body x1). IDF and average length over eligible issues only."""
    if not q.lexemes:
        return []
    p = _params(q, as_of, lex=q.lexemes)
    stats = conn.execute(f"""
        SELECT count(*), avg(length(e.fts)) FROM issue_embeddings e JOIN issues i ON i.number = e.issue_number
        WHERE {_ELIGIBLE}""", p).fetchone()
    n_docs, avgdl = int(stats[0]), float(stats[1] or 1)
    if n_docs == 0:
        return []
    df = dict(conn.execute(f"""
        SELECT u.lexeme, count(*) FROM issue_embeddings e JOIN issues i ON i.number = e.issue_number,
               unnest(e.fts) u
        WHERE {_ELIGIBLE} AND u.lexeme = ANY(%(lex)s) GROUP BY 1""", p).fetchall())
    idf = {t: math.log(1 + (n_docs - d + 0.5) / (d + 0.5)) for t, d in df.items()}
    terms = sorted(idf, key=lambda t: (-idf[t], t))[:MAX_QUERY_TERMS]  # rarest terms carry the signal
    if not terms:
        return []
    tsq = " | ".join("'" + t.replace("'", "''") + "'" for t in terms)
    rows = conn.execute(f"""
        WITH q(lexeme, idf) AS (SELECT * FROM unnest(%(terms)s::text[], %(idfs)s::float8[])),
        cand AS (
            SELECT i.number, e.fts FROM issue_embeddings e JOIN issues i ON i.number = e.issue_number
            WHERE {_ELIGIBLE} AND e.fts @@ to_tsquery('simple', %(tsq)s))
        SELECT c.number,
               sum(q.idf * t.tf * (%(k1)s + 1) /
                   (t.tf + %(k1)s * (1 - %(b)s + %(b)s * length(c.fts) / %(avgdl)s))) AS score
        FROM cand c CROSS JOIN LATERAL unnest(c.fts) u
        JOIN q ON q.lexeme = u.lexeme
        CROSS JOIN LATERAL (
            SELECT sum(CASE w WHEN 'A' THEN %(wa)s WHEN 'B' THEN %(wb)s ELSE 1 END)::float8 AS tf
            FROM unnest(u.weights) w) t
        GROUP BY c.number ORDER BY score DESC, c.number LIMIT %(pool)s""",
        {**p, "terms": terms, "idfs": [idf[t] for t in terms], "tsq": tsq, "k1": BM25_K1,
         "b": BM25_B, "avgdl": avgdl, "wa": FIELD_WEIGHT["A"], "wb": FIELD_WEIGHT["B"],
         "pool": pool}).fetchall()
    return [(n, float(s)) for n, s in rows]


def error_rank(conn, q: Query, as_of: datetime, pool: int) -> list[tuple[int, float]]:
    """Exact normalized primary-error match, most recent first (baseline)."""
    if not q.primary_error:
        return []
    rows = conn.execute(f"""
        SELECT i.number FROM parsed_issues p JOIN issues i ON i.number = p.issue_number
        WHERE {_ELIGIBLE} AND p.primary_error = %(err)s
        ORDER BY i.created_at DESC, i.number LIMIT %(pool)s""",
        _params(q, as_of, err=q.primary_error, pool=pool)).fetchall()
    return [(n, 1.0) for (n,) in rows]


def rrf(*ranked: list[tuple[int, float]], k: int = RRF_K) -> list[tuple[int, float]]:
    """Reciprocal rank fusion: score = sum over lists of 1 / (k + rank)."""
    score: dict[int, float] = defaultdict(float)
    for lst in ranked:
        for r, (n, _) in enumerate(lst, 1):
            score[n] += 1.0 / (k + r)
    return sorted(score.items(), key=lambda kv: (-kv[1], kv[0]))


# --------------------------------------------------------------------------
# Facts about candidates, as of as_of
# --------------------------------------------------------------------------

def state_as_of(events: list[dict], closed_at: datetime | None, as_of: datetime) -> str:
    """open/closed at as_of from closed/reopened events; falls back to
    closed_at when the timeline has no close events (some old issues)."""
    evs = sorted((e for e in events if e["event"] in ("closed", "reopened") and e["created_at"]
                  and e["created_at"] < as_of), key=lambda e: e["created_at"])
    if evs:
        return "closed" if evs[-1]["event"] == "closed" else "open"
    has_any = any(e["event"] in ("closed", "reopened") for e in events)
    return "closed" if (not has_any and closed_at is not None and closed_at < as_of) else "open"


def facts_as_of(conn, numbers: list[int], as_of: datetime) -> dict[int, dict]:
    """Labels, state, duplicate links, fixes and releases for `numbers` as of as_of."""
    if not numbers:
        return {}
    classes = load_label_classes()
    out = {n: dict(labels=set(), triage_labels=set(), state="open", duplicate_of=[], is_duplicate=False,
                   fixed_by_prs=[], fixed_in=[]) for n in numbers}
    lev = defaultdict(list)
    for i, n, l, a, c in conn.execute("""SELECT id, issue_number, label, action, created_at FROM label_events
                                         WHERE issue_number = ANY(%s) AND created_at < %s""", (numbers, as_of)):
        lev[n].append(dict(id=i, label=l, action=a, created_at=c))
    tev = defaultdict(list)
    for n, ev, c in conn.execute("""SELECT issue_number, event, created_at FROM timeline_events
                                    WHERE issue_number = ANY(%s) AND event IN ('closed','reopened')""", (numbers,)):
        tev[n].append(dict(event=ev, created_at=c))  # all, so state_as_of knows events exist
    closed_at = dict(conn.execute("SELECT number, closed_at FROM issues WHERE number = ANY(%s)", (numbers,)).fetchall())
    for n in numbers:
        out[n]["labels"] = labels_as_of(lev[n], as_of)
        out[n]["triage_labels"] = labels_as_of(lev[n], as_of, classes, "TRIAGE")
        out[n]["state"] = state_as_of(tev[n], closed_at.get(n), as_of)
    # A duplicate link is known once its signal AND (if any) the comment naming the original exist.
    for n, d in conn.execute("""
            SELECT d.issue_number,
                   CASE WHEN d.target_evidence IS NULL OR c.created_at < %s THEN d.duplicate_of END
            FROM duplicate_links d
            LEFT JOIN comments c ON d.target_evidence LIKE 'comment:%%'
                 AND c.id = split_part(d.target_evidence, ':', 2)::bigint
            WHERE d.issue_number = ANY(%s) AND d.created_at IS NOT NULL AND d.created_at < %s""",
            (as_of, numbers, as_of)):
        out[n]["is_duplicate"] = True       # the signal itself is known
        if d is not None and d not in out[n]["duplicate_of"]:
            out[n]["duplicate_of"].append(d)  # the original only once its naming comment exists
    for n, pr in conn.execute("""
            SELECT f.issue_number, f.pr_number FROM issue_fixes f JOIN pull_requests p ON p.number = f.pr_number
            WHERE f.issue_number = ANY(%s) AND f.created_at < %s AND p.merged_at < %s""",
            (numbers, as_of, as_of)):
        if pr not in out[n]["fixed_by_prs"]:
            out[n]["fixed_by_prs"].append(pr)
    for n, tag in conn.execute("""
            SELECT DISTINCT issue_number, release_tag FROM issue_releases
            WHERE issue_number = ANY(%s) AND released_at IS NOT NULL AND released_at < %s""",
            (numbers, as_of)):
        out[n]["fixed_in"].append(tag)
    return out


# --------------------------------------------------------------------------
# Public entry point
# --------------------------------------------------------------------------

def search(conn: psycopg.Connection, issue: int | Query, k: int = 10, as_of: datetime | None = None,
           mode: str = "hybrid", pool: int = 100, exact: bool = True) -> list[Candidate]:
    """Top-k similar past issues for `issue` (an issue number in the DB, or a
    Query from query_for_text) as known at `as_of`.

    as_of defaults to the query issue's created_at (what a bot would have known
    the moment the issue was opened). Required for issues not in the DB.
    """
    if mode not in MODES:
        raise ValueError(f"mode must be one of {MODES}")
    q = query_for_issue(conn, issue) if isinstance(issue, int) else issue
    as_of = as_of or q.created_at
    if as_of is None:
        raise ValueError("as_of is required for an issue that is not in the database")

    vec = vector_rank(conn, q, as_of, pool, exact) if mode in ("vector", "hybrid") else []
    kw = keyword_rank(conn, q, as_of, pool) if mode in ("keyword", "hybrid") else []
    ranked = {"vector": vec, "keyword": kw, "hybrid": rrf(vec, kw) if mode == "hybrid" else [],
              "error": error_rank(conn, q, as_of, pool) if mode == "error" else []}[mode][:k]
    numbers = [n for n, _ in ranked]
    if not numbers:
        return []

    meta = {n: (t, c) for n, t, c in conn.execute(
        "SELECT number, title, created_at FROM issues WHERE number = ANY(%s)", (numbers,))}
    sims = dict(conn.execute("SELECT issue_number, 1 - (embedding <=> %s) FROM issue_embeddings "
                             "WHERE issue_number = ANY(%s)", (q.vector, numbers)).fetchall())
    vpos = {n: r for r, (n, _) in enumerate(vec, 1)}
    kpos = {n: r for r, (n, _) in enumerate(kw, 1)}
    facts = facts_as_of(conn, numbers, as_of)
    out = []
    for r, (n, s) in enumerate(ranked, 1):
        title, created = meta[n]
        # Defence in depth: the SQL already filters; never let a violation through silently.
        if not (created < as_of and n != q.number):
            raise AssertionError(f"leakage: issue {n} created {created} returned for as_of {as_of}")
        out.append(Candidate(number=n, title=title, created_at=created, rank=r, score=s,
                             vector_sim=float(sims[n]) if n in sims else None,
                             vector_rank=vpos.get(n), keyword_rank=kpos.get(n), **facts[n]))
    return out
