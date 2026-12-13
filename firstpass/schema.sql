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

-- Every distinct version of each issue template (from git history).
-- first_seen_at / last_seen_at: commit dates of the first and last commit whose
-- tree contained this exact blob.
CREATE TABLE IF NOT EXISTS issue_templates (
    blob_sha      text PRIMARY KEY,
    name          text NOT NULL,                   -- file name, e.g. bug_report.md
    content       text NOT NULL,
    first_seen_at timestamptz,
    last_seen_at  timestamptz
);

-- Ground-truth triage labels at creation + window_days (see firstpass/labels.py).
-- Rows are the LOOSE rule; source='maintainer' rows alone are the STRICT rule
-- (strict is a subset of loose by construction).
CREATE TABLE IF NOT EXISTS label_truth (
    issue_number integer NOT NULL REFERENCES issues (number) ON DELETE CASCADE,
    label        text NOT NULL,
    labeled_at   timestamptz NOT NULL,
    actor        text,
    window_days  integer NOT NULL,
    source       text NOT NULL DEFAULT 'maintainer',  -- maintainer | template_confirmed
    PRIMARY KEY (issue_number, label)
);
ALTER TABLE label_truth ADD COLUMN IF NOT EXISTS source text NOT NULL DEFAULT 'maintainer';

-- Per label and rule: example count and whether it is predictable (>= 15).
DROP TABLE IF EXISTS label_truth_summary;
CREATE TABLE IF NOT EXISTS label_truth_stats (
    label       text NOT NULL,
    rule        text NOT NULL,                      -- loose | strict
    label_class text NOT NULL,
    examples    integer NOT NULL,
    predictable boolean NOT NULL,
    PRIMARY KEY (label, rule)
);

-- Parsed title+body (never comments). Reparse when parse_version changes.
CREATE TABLE IF NOT EXISTS parsed_issues (
    issue_number            integer PRIMARY KEY REFERENCES issues (number) ON DELETE CASCADE,
    parse_version           integer NOT NULL,
    parsed_at               timestamptz NOT NULL DEFAULT now(),
    error_lines             jsonb NOT NULL,        -- [{type, raw, normalized}]
    primary_error           text,                  -- normalized; the error to match on
    traceback_signature     text,
    pymupdf_version         text,
    pymupdf_version_source  text,
    mupdf_version           text,
    python_version          text,
    os                      text,
    code_block_count        integer NOT NULL,
    code_blocks             jsonb NOT NULL,
    has_attachment          boolean NOT NULL,
    has_pdf                 boolean NOT NULL,
    has_image               boolean NOT NULL,
    attachments             jsonb NOT NULL,        -- [{kind, url}]
    template                text,                  -- matched template name@first-seen date
    template_sections       jsonb,                 -- {heading: filled|empty|placeholder|missing}
    required_missing        text[],
    clean_text              text NOT NULL
);
CREATE INDEX IF NOT EXISTS parsed_issues_error_idx ON parsed_issues (primary_error);

-- Retrieval index: one row per issue. `embedding` = local sentence-transformers
-- vector of parsed_issues.clean_text (title + cleaned body); `fts` = full-text
-- vector over title (A), normalized error strings (B) and clean_text (D).
-- Vector size is fixed by the column type; changing model dimension needs a migration.
CREATE TABLE IF NOT EXISTS issue_embeddings (
    issue_number  integer PRIMARY KEY REFERENCES issues (number) ON DELETE CASCADE,
    model         text NOT NULL,
    parse_version integer NOT NULL,
    embedding     vector(384) NOT NULL,
    fts           tsvector,
    truncated     boolean NOT NULL DEFAULT false,  -- text longer than the model's max tokens
    embedded_at   timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS issue_embeddings_hnsw ON issue_embeddings
    USING hnsw (embedding vector_cosine_ops);
CREATE INDEX IF NOT EXISTS issue_embeddings_fts ON issue_embeddings USING gin (fts);

-- Every real LLM API call (cache hits are not logged: they cost nothing).
-- No foreign keys, so a data reload (TRUNCATE ... CASCADE) never wipes spend history.
CREATE TABLE IF NOT EXISTS llm_calls (
    id                          bigserial PRIMARY KEY,
    called_at                   timestamptz NOT NULL DEFAULT now(),
    model                       text NOT NULL,
    purpose                     text NOT NULL,
    cache_key                   text NOT NULL,
    input_tokens                integer NOT NULL DEFAULT 0,
    cache_creation_input_tokens integer NOT NULL DEFAULT 0,
    cache_read_input_tokens     integer NOT NULL DEFAULT 0,
    output_tokens               integer NOT NULL DEFAULT 0,
    cost_usd                    numeric(12, 6) NOT NULL DEFAULT 0,
    latency_ms                  integer,
    stop_reason                 text,
    ok                          boolean NOT NULL,
    error                       text,
    request_id                  text
);

-- ---------------------------------------------------------------------------
-- Shadow mode (scripts/shadow.py). No foreign keys to issues: a full history
-- reload (TRUNCATE ... CASCADE) must never wipe predictions or outcomes.
-- ---------------------------------------------------------------------------

-- Poller state: ETag / Last-Modified of the issues list, last `since`, etc.
CREATE TABLE IF NOT EXISTS shadow_state (
    key        text PRIMARY KEY,
    value      jsonb NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT now()
);

-- One prediction per issue and pipeline version, made once, at first sight.
CREATE TABLE IF NOT EXISTS shadow_predictions (
    id               bigserial PRIMARY KEY,
    issue_number     integer NOT NULL,
    pipeline_version text NOT NULL,
    mode             text NOT NULL,                -- live | backfill
    predicted_at     timestamptz NOT NULL DEFAULT now(),
    as_of            timestamptz NOT NULL,          -- data cut-off used (live: prediction time; backfill: creation)
    issue_created_at timestamptz NOT NULL,
    title            text,
    label_scores     jsonb,                         -- {label: probability} from the LLM classifier
    plan             jsonb,                         -- policy.Plan.as_dict()
    draft_reply      text,                          -- what would have been posted (never posted)
    post             boolean NOT NULL DEFAULT false,
    neighbours       integer[],
    cost_usd         numeric(12, 6) NOT NULL DEFAULT 0,
    error            text,
    UNIQUE (issue_number, pipeline_version)
);

-- What maintainers actually did, refreshed on every poll that sees the issue updated.
CREATE TABLE IF NOT EXISTS shadow_outcomes (
    issue_number         integer PRIMARY KEY,
    refreshed_at         timestamptz NOT NULL DEFAULT now(),
    first_action_at      timestamptz,               -- first maintainer comment, label or close
    first_reply_at       timestamptz,
    first_reply_id       bigint,
    asked                text[],                    -- fields asked for in the first maintainer reply
    triage_labels        text[],                    -- truth rule (loose) at creation + 7 days, so far
    labels_added         text[],                    -- every label a maintainer added (any time)
    state                text,
    state_reason         text,
    closed_at            timestamptz
);

-- Score of a prediction against the outcome; provisional until creation + 7 days.
CREATE TABLE IF NOT EXISTS shadow_scores (
    prediction_id  bigint PRIMARY KEY REFERENCES shadow_predictions (id) ON DELETE CASCADE,
    issue_number   integer NOT NULL,
    scored_at      timestamptz NOT NULL DEFAULT now(),
    final          boolean NOT NULL,                -- true once creation + 7 days has passed
    reason         text NOT NULL,                   -- maintainer_acted | seven_days
    details        jsonb NOT NULL                   -- per-label tp/fp/fn, ask hits, posted
);
CREATE INDEX IF NOT EXISTS shadow_predictions_issue ON shadow_predictions (issue_number);

-- --------------------------------------------------------------------------
-- GitHub App (webhook server). Issues of installed repos are NOT stored in `issues`
-- (that table is the knowledge base, KB_REPO); they live here, keyed by (repo, number).
-- --------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS app_deliveries (
    delivery_id   text PRIMARY KEY,              -- X-GitHub-Delivery (redeliveries reuse it)
    event         text NOT NULL,
    action        text,
    repo          text,
    issue_number  integer,
    received_at   timestamptz NOT NULL DEFAULT now(),
    outcome       text
);

CREATE TABLE IF NOT EXISTS app_issues (
    repo              text NOT NULL,             -- lower-case owner/name
    issue_number      integer NOT NULL,
    mode              text NOT NULL CHECK (mode IN ('shadow', 'suggest')),
    -- claimed -> stored (shadow) | silent | posted | already_commented | budget | error
    status            text NOT NULL,
    title             text,
    issue_created_at  timestamptz,
    pipeline_version  text,
    label_scores      jsonb,
    plan              jsonb,
    draft_reply       text,
    neighbours        integer[],
    cost_usd          numeric(12, 6),
    error             text,
    comment_id        bigint,
    comment_url       text,
    created_at        timestamptz NOT NULL DEFAULT now(),
    updated_at        timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (repo, issue_number)
);
