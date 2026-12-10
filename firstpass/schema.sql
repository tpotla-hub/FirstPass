-- firstpass schema. Idempotent: applied by firstpass.db.init_db() on every run.
-- Every row that describes something happening carries a timestamp, so the
-- backtest can reconstruct "what was known at time T".

CREATE EXTENSION IF NOT EXISTS vector;

-- Issues only. Pull requests live in pull_requests.
CREATE TABLE IF NOT EXISTS issues (
    number             integer PRIMARY KEY,
    title              text NOT NULL,
    body               text,
    state              text NOT NULL,              -- open / closed
    state_reason       text,                       -- completed / not_planned / duplicate / reopened / NULL
    author             text,
    author_association text,
    created_at         timestamptz NOT NULL,
    updated_at         timestamptz NOT NULL,
    closed_at          timestamptz,
    comment_count      integer NOT NULL DEFAULT 0,
    is_pull_request    boolean NOT NULL DEFAULT false CHECK (NOT is_pull_request)
);
CREATE INDEX IF NOT EXISTS issues_created_at_idx ON issues (created_at);

CREATE TABLE IF NOT EXISTS pull_requests (
    number           integer PRIMARY KEY,
    title            text NOT NULL,
    body             text,
    state            text NOT NULL,
    author           text,
    created_at       timestamptz NOT NULL,
    updated_at       timestamptz NOT NULL,
    closed_at        timestamptz,
    merged_at        timestamptz,
    merge_commit_sha text
);

-- Comments on issues (PR conversation comments are not stored).
CREATE TABLE IF NOT EXISTS comments (
    id                 bigint PRIMARY KEY,
    issue_number       integer NOT NULL REFERENCES issues (number) ON DELETE CASCADE,
    author             text,
    author_association text,
    body               text,
    created_at         timestamptz NOT NULL,
    updated_at         timestamptz
);
CREATE INDEX IF NOT EXISTS comments_issue_idx ON comments (issue_number, created_at);

CREATE TABLE IF NOT EXISTS labels (
    name        text PRIMARY KEY,
    description text,
    color       text
);

-- Current labels (a snapshot: NOT safe for backtesting; use label_events).
CREATE TABLE IF NOT EXISTS issue_labels (
    issue_number integer NOT NULL REFERENCES issues (number) ON DELETE CASCADE,
    label        text NOT NULL,
    PRIMARY KEY (issue_number, label)
);

-- Label history from the timeline: which labels existed on an issue at time T.
CREATE TABLE IF NOT EXISTS label_events (
    id           bigint PRIMARY KEY,               -- GitHub event id
    issue_number integer NOT NULL REFERENCES issues (number) ON DELETE CASCADE,
    label        text NOT NULL,
    action       text NOT NULL CHECK (action IN ('labeled', 'unlabeled')),
    actor        text,
    created_at   timestamptz NOT NULL
);
CREATE INDEX IF NOT EXISTS label_events_issue_idx ON label_events (issue_number, created_at);

-- Other timeline events we use for derivations (closed, reopened,
-- marked_as_duplicate, cross-referenced, referenced, ...).
CREATE TABLE IF NOT EXISTS timeline_events (
    id             text PRIMARY KEY,               -- event id, or node_id/synthetic key when id is absent
    issue_number   integer NOT NULL REFERENCES issues (number) ON DELETE CASCADE,
    event          text NOT NULL,
    actor          text,
    created_at     timestamptz,
    commit_id      text,
    state_reason   text,
    source_repo    text,                           -- cross-referenced: repo of the referencing issue/PR
    source_number  integer,
    source_is_pr   boolean
);
CREATE INDEX IF NOT EXISTS timeline_events_issue_idx ON timeline_events (issue_number, event);

-- Every duplicate signal, one row per source; sources may disagree.
-- source: state_reason | marked_as_duplicate | comment | label
-- duplicate_of is NULL when the original could not be determined;
-- target_evidence records where duplicate_of came from (e.g. comment:<id>).
CREATE TABLE IF NOT EXISTS duplicate_links (
    issue_number       integer NOT NULL REFERENCES issues (number) ON DELETE CASCADE,
    duplicate_of       integer,
    source             text NOT NULL,
    evidence           text NOT NULL,              -- event / comment id that produced the row
    target_evidence    text,
    actor              text,
    actor_association  text,
    created_at         timestamptz,
    PRIMARY KEY (issue_number, source, evidence)
);

-- Databases created before target_evidence existed.
ALTER TABLE duplicate_links ADD COLUMN IF NOT EXISTS target_evidence text;

-- source: closing_reference | pr_body | cross_reference
CREATE TABLE IF NOT EXISTS issue_fixes (
    issue_number integer NOT NULL REFERENCES issues (number) ON DELETE CASCADE,
    pr_number    integer NOT NULL REFERENCES pull_requests (number) ON DELETE CASCADE,
    source       text NOT NULL,
    created_at   timestamptz,                      -- when the signal appeared
    PRIMARY KEY (issue_number, pr_number, source)
);

CREATE TABLE IF NOT EXISTS releases (
    tag          text PRIMARY KEY,
    name         text,
    published_at timestamptz,
    body         text,
    prerelease   boolean NOT NULL DEFAULT false,
    draft        boolean NOT NULL DEFAULT false
);

-- Release that shipped a fix. source: release_notes | changes_txt | pr_merge
-- release_tag is 'next' for fixes listed under "Changes in next version".
CREATE TABLE IF NOT EXISTS issue_releases (
    issue_number integer NOT NULL REFERENCES issues (number) ON DELETE CASCADE,
    release_tag  text NOT NULL,
    source       text NOT NULL,
    released_at  timestamptz,
    PRIMARY KEY (issue_number, release_tag, source)
);

-- Who counts as a maintainer (derived; see firstpass/derive.py).
CREATE TABLE IF NOT EXISTS maintainers (
    login  text PRIMARY KEY,
    reason text NOT NULL
);

CREATE TABLE IF NOT EXISTS repo_docs (
    path       text PRIMARY KEY,
    content    text NOT NULL,
    sha        text,
    fetched_at timestamptz NOT NULL
);
