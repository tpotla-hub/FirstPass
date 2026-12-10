"""Embed every parsed issue locally and build the full-text vectors.

  uv run python scripts/embed_issues.py           # only issues missing or on an older model/parse_version
  uv run python scripts/embed_issues.py --force   # re-embed everything
"""

from __future__ import annotations

import argparse
import sys
import time

from firstpass.db import connect, init_db
from firstpass.embed import MODEL_NAME, embed_texts, max_tokens, token_lengths

FTS_SQL = """
UPDATE issue_embeddings e SET fts =
    setweight(to_tsvector('english', i.title), 'A')
 || setweight(to_tsvector('english', coalesce((
        SELECT string_agg(x->>'normalized', ' ') FROM jsonb_array_elements(p.error_lines) x), '')), 'B')
 || setweight(to_tsvector('english', p.clean_text), 'D')
FROM issues i JOIN parsed_issues p ON p.issue_number = i.number
WHERE e.issue_number = i.number
"""


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--batch-size", type=int, default=32)
    args = ap.parse_args()
    init_db()
    t0 = time.time()
    with connect() as conn:
        where = "" if args.force else """WHERE NOT EXISTS (SELECT 1 FROM issue_embeddings e
            WHERE e.issue_number = p.issue_number AND e.model = %(m)s AND e.parse_version = p.parse_version)"""
        rows = conn.execute(f"SELECT p.issue_number, p.parse_version, p.clean_text FROM parsed_issues p {where} "
                            "ORDER BY p.issue_number", {"m": MODEL_NAME}).fetchall()
        print(f"{len(rows)} issues to embed with {MODEL_NAME}")
        if rows:
            texts = [r[2] for r in rows]
            limit = max_tokens()
            lens = token_lengths(texts)
            vecs = embed_texts(texts, batch_size=args.batch_size)
            with conn.transaction(), conn.cursor() as cur:
                cur.executemany(
                    """INSERT INTO issue_embeddings (issue_number, model, parse_version, embedding, truncated)
                       VALUES (%s, %s, %s, %s, %s)
                       ON CONFLICT (issue_number) DO UPDATE SET model = EXCLUDED.model,
                         parse_version = EXCLUDED.parse_version, embedding = EXCLUDED.embedding,
                         truncated = EXCLUDED.truncated, embedded_at = now()""",
                    [(r[0], MODEL_NAME, r[1], v, n > limit) for r, v, n in zip(rows, vecs, lens)])
            trunc = sum(n > limit for n in lens)
            print(f"embedded {len(rows)} in {time.time() - t0:.0f}s; {trunc} ({100 * trunc / len(rows):.0f}%) "
                  f"longer than {limit} tokens (truncated); median length {sorted(lens)[len(lens) // 2]} tokens")
        with conn.transaction():
            conn.execute(FTS_SQL)
        print(f"fts rebuilt; total rows {conn.execute('SELECT count(*) FROM issue_embeddings').fetchone()[0]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
