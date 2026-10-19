-- Karen v2 schema. Strict, explicit, no implicit defaults on semantic columns.
-- Every CHECK here exists because a silent NULL in that column would let a
-- downstream module treat "unknown" as "zero" or "fine".

PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;
PRAGMA synchronous=FULL;

CREATE TABLE IF NOT EXISTS meta (
    key         TEXT PRIMARY KEY,
    value       TEXT NOT NULL
);

-- Append-only. No UPDATE or DELETE is granted to the runtime role; corrections
-- are new events, never edits of old ones.
CREATE TABLE IF NOT EXISTS events (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    seq             INTEGER NOT NULL UNIQUE,
    kind            TEXT NOT NULL CHECK (kind IN (
                        'instance_created','seed_policy','user_message','assistant_message',
                        'intent','attempt_started','attempt_finished','observation',
                        'belief','belief_superseded','plan','plan_stale','plan_done',
                        'decision','correction','budget_reserved','budget_settled',
                        'model_call','pause','resume','stop','notice','recovery')),
    producer        TEXT NOT NULL,
    origin_kind     TEXT NOT NULL CHECK (origin_kind IN (
                        'external_observation','simulator_observation','human_testimony',
                        'model_inference','self_report','counterfactual','legacy_unverified')),
    occurred_at     REAL NOT NULL,
    observed_at     REAL NOT NULL,
    payload         TEXT NOT NULL,
    payload_digest  TEXT NOT NULL,
    causal_parents  TEXT NOT NULL,
    prev_hash       TEXT NOT NULL,
    hash            TEXT NOT NULL,
    episode         TEXT
);
CREATE INDEX IF NOT EXISTS ix_events_kind ON events(kind);
CREATE INDEX IF NOT EXISTS ix_events_episode ON events(episode);

-- A receipt is the only thing that can turn a claim into an observation.
-- Rows here are written by the executor, not by the dialogue layer.
CREATE TABLE IF NOT EXISTS source_receipts (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id        INTEGER NOT NULL REFERENCES events(id),
    method          TEXT NOT NULL,
    environment     TEXT NOT NULL,
    target          TEXT NOT NULL,
    exit_code       INTEGER,
    content_sha256  TEXT,
    observed_bytes  INTEGER,
    verifier        TEXT NOT NULL,
    verified_at     REAL NOT NULL,
    detail          TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS artifacts (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id    INTEGER NOT NULL REFERENCES events(id),
    path        TEXT NOT NULL,
    sha256      TEXT NOT NULL,
    bytes       INTEGER NOT NULL,
    media_type  TEXT NOT NULL,
    created_at  REAL NOT NULL
);

-- Idempotency lives on (action, target, params) under an explicit key.
CREATE TABLE IF NOT EXISTS intents (
    id            TEXT PRIMARY KEY,
    intent_key    TEXT NOT NULL UNIQUE,
    action        TEXT NOT NULL,
    target        TEXT NOT NULL,
    params        TEXT NOT NULL,
    declared_at   REAL NOT NULL,
    event_id      INTEGER NOT NULL REFERENCES events(id)
);

CREATE TABLE IF NOT EXISTS attempts (
    id            TEXT PRIMARY KEY,
    intent_id     TEXT NOT NULL REFERENCES intents(id),
    attempt_no    INTEGER NOT NULL,
    started_at    REAL NOT NULL,
    ended_at      REAL,
    status        TEXT NOT NULL CHECK (status IN ('running','succeeded','failed','unknown')),
    error_code    TEXT,
    detail        TEXT NOT NULL DEFAULT '{}',
    UNIQUE (intent_id, attempt_no)
);

CREATE TABLE IF NOT EXISTS execution_receipts (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    attempt_id   TEXT NOT NULL REFERENCES attempts(id),
    exit_code    INTEGER,
    sandbox_root TEXT NOT NULL,
    artifact_sha TEXT,
    bytes        INTEGER,
    post_read_sha TEXT,
    observation_event INTEGER,
    detail       TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS beliefs (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    subject       TEXT NOT NULL,
    claim         TEXT NOT NULL,
    origin_kind   TEXT NOT NULL,
    confidence    REAL NOT NULL CHECK (confidence >= 0 AND confidence <= 1),
    support_ids   TEXT NOT NULL,
    status        TEXT NOT NULL CHECK (status IN ('active','superseded','retracted')),
    valid_from    REAL NOT NULL,
    valid_to      REAL,
    superseded_by INTEGER REFERENCES beliefs(id),
    event_id      INTEGER NOT NULL REFERENCES events(id)
);

CREATE TABLE IF NOT EXISTS plans (
    id              TEXT PRIMARY KEY,
    title           TEXT NOT NULL,
    status          TEXT NOT NULL CHECK (status IN ('pending','stale','done','failed','abandoned')),
    depends_on      TEXT NOT NULL DEFAULT '[]',
    created_at      REAL NOT NULL,
    stale_reason    TEXT,
    action          TEXT,
    target          TEXT,
    params          TEXT NOT NULL DEFAULT '{}',
    completion_test TEXT,
    result_event    INTEGER,
    tries           INTEGER NOT NULL DEFAULT 0,
    last_error      TEXT
);

CREATE TABLE IF NOT EXISTS decisions (
    id            TEXT PRIMARY KEY,
    created_at    REAL NOT NULL,
    context_json  TEXT NOT NULL,
    chosen        TEXT NOT NULL,
    scores_json   TEXT NOT NULL,
    trace_json    TEXT NOT NULL,
    event_id      INTEGER NOT NULL REFERENCES events(id)
);

CREATE TABLE IF NOT EXISTS budget (
    period    TEXT PRIMARY KEY,
    limit_u   INTEGER NOT NULL,
    used_u    INTEGER NOT NULL DEFAULT 0,
    reserved_u INTEGER NOT NULL DEFAULT 0,
    CHECK (used_u >= 0 AND reserved_u >= 0 AND used_u + reserved_u <= limit_u)
);

CREATE TABLE IF NOT EXISTS reservations (
    id           TEXT PRIMARY KEY,
    period       TEXT NOT NULL REFERENCES budget(period),
    units        INTEGER NOT NULL CHECK (units > 0),
    status       TEXT NOT NULL CHECK (status IN ('held','settled','released')),
    created_at   REAL NOT NULL,
    settled_at   REAL,
    settled_u    INTEGER
);

-- ============================================================ life (P2/P3)
-- A small world she can act in. Objects have state; actions change it; the
-- change is observed, not asserted.
CREATE TABLE IF NOT EXISTS world_objects (
    id          TEXT PRIMARY KEY,
    room        TEXT NOT NULL,
    name        TEXT NOT NULL,
    kind        TEXT NOT NULL,
    state       TEXT NOT NULL DEFAULT '{}',
    created_at  REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS world_actions (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    object_id   TEXT NOT NULL REFERENCES world_objects(id),
    action      TEXT NOT NULL,
    outcome     TEXT NOT NULL,
    event_id    INTEGER NOT NULL REFERENCES events(id),
    at          REAL NOT NULL,
    -- Category of what happened (water.excess, read.new_page, ...). A claim is
    -- checked against this, never against the sign of the feedback score.
    outcome_code TEXT
);

-- V1 object evaluation. One row per (object, dimension). Never a single
-- "liking" scalar: dimensions stay separate so a good outcome in one does not
-- silently raise another.
CREATE TABLE IF NOT EXISTS evaluations (
    object_id   TEXT NOT NULL,
    dim         TEXT NOT NULL,
    value       REAL NOT NULL CHECK (value >= -1 AND value <= 1),
    uncertainty REAL NOT NULL CHECK (uncertainty >= 0 AND uncertainty <= 1),
    version     INTEGER NOT NULL,
    updated_at  REAL NOT NULL,
    PRIMARY KEY (object_id, dim)
);

-- One row per underlying evidence cluster. A cluster contributes to a given
-- mechanism version exactly once; retraction recomputes from what remains.
CREATE TABLE IF NOT EXISTS evidence_clusters (
    id          TEXT PRIMARY KEY,
    object_id   TEXT NOT NULL,
    dim         TEXT NOT NULL,
    event_ids   TEXT NOT NULL,
    rho         REAL NOT NULL,
    attribution REAL NOT NULL,
    feedback    REAL NOT NULL,
    prior       REAL NOT NULL,
    post        REAL NOT NULL,
    version     INTEGER NOT NULL,
    revoked     INTEGER NOT NULL DEFAULT 0,
    created_at  REAL NOT NULL
);

-- Fast affective state: five functional dimensions, each with its own source.
CREATE TABLE IF NOT EXISTS affect (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    at          REAL NOT NULL,
    valence     REAL NOT NULL,
    arousal     REAL NOT NULL,
    control     REAL NOT NULL,
    uncertainty REAL NOT NULL,
    relation    REAL NOT NULL,
    basis       TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS interests (
    id          TEXT PRIMARY KEY,
    object_id   TEXT NOT NULL UNIQUE,
    state       TEXT NOT NULL CHECK (state IN ('noticed','candidate','trial','maintained','suspended','retired')),
    weight      REAL NOT NULL DEFAULT 0,
    since       REAL NOT NULL,
    last_touch  REAL,
    visits      INTEGER NOT NULL DEFAULT 0,
    note        TEXT
);

CREATE TABLE IF NOT EXISTS commitments (
    id          TEXT PRIMARY KEY,
    text        TEXT NOT NULL,
    made_at     REAL NOT NULL,
    due_at      REAL,
    status      TEXT NOT NULL CHECK (status IN ('open','done','exited','failed')),
    exit_terms  TEXT,
    evidence_id INTEGER
);

CREATE TABLE IF NOT EXISTS relationship (
    person      TEXT PRIMARY KEY,
    trust       REAL NOT NULL DEFAULT 0.5,
    shared      INTEGER NOT NULL DEFAULT 0,
    note        TEXT,
    updated_at  REAL NOT NULL
);

-- Private space: never exported by default, never listed in shared views.
CREATE TABLE IF NOT EXISTS private_items (
    id          TEXT PRIMARY KEY,
    kind        TEXT NOT NULL,
    title       TEXT NOT NULL,
    path        TEXT NOT NULL,
    created_at  REAL NOT NULL,
    shared      INTEGER NOT NULL DEFAULT 0
);

-- Resource negotiation. A request is not a grant; only an approved grant is.
CREATE TABLE IF NOT EXISTS resource_requests (
    id          TEXT PRIMARY KEY,
    units       INTEGER NOT NULL,
    purpose     TEXT NOT NULL,
    scope       TEXT NOT NULL,
    days        INTEGER NOT NULL DEFAULT 1,
    status      TEXT NOT NULL CHECK (status IN ('pending','approved','denied','expired')),
    decided_at  REAL,
    note        TEXT,
    created_at  REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS grants (
    id          TEXT PRIMARY KEY,
    scope       TEXT NOT NULL,
    units       INTEGER NOT NULL,
    expires_at  REAL,
    status      TEXT NOT NULL CHECK (status IN ('active','revoked','expired')),
    request_id  TEXT
);

-- Capability profiles and delegations. Self-reported success is not acceptance.
CREATE TABLE IF NOT EXISTS capabilities (
    name        TEXT PRIMARY KEY,
    kind        TEXT NOT NULL,
    declared    TEXT NOT NULL DEFAULT '{}',
    ok          INTEGER NOT NULL DEFAULT 0,
    fail        INTEGER NOT NULL DEFAULT 0,
    last_error  TEXT,
    checked_at  REAL
);

CREATE TABLE IF NOT EXISTS delegations (
    id          TEXT PRIMARY KEY,
    task        TEXT NOT NULL,
    agent       TEXT NOT NULL,
    status      TEXT NOT NULL CHECK (status IN ('running','accepted','rejected','abandoned')),
    artifact    TEXT,
    verdict     TEXT,
    attempts    INTEGER NOT NULL DEFAULT 1,
    cost_units  INTEGER NOT NULL DEFAULT 0,
    created_at  REAL NOT NULL,
    ended_at    REAL
);

-- Persistent jobs with leases. A tick claims by id; it never sweeps by due time.
CREATE TABLE IF NOT EXISTS jobs (
    id          TEXT PRIMARY KEY,
    kind        TEXT NOT NULL,
    due_at      REAL NOT NULL,
    lease_owner TEXT,
    lease_until REAL,
    status      TEXT NOT NULL CHECK (status IN ('pending','running','done','failed','cancelled')),
    payload     TEXT NOT NULL DEFAULT '{}',
    attempts    INTEGER NOT NULL DEFAULT 0,
    last_error  TEXT
);

-- ============================================================ metering (P4)
-- Real money, in fen (integer). Internal "units" never represent spend.
CREATE TABLE IF NOT EXISTS model_calls (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    at           REAL NOT NULL,
    provider     TEXT NOT NULL,
    model        TEXT NOT NULL,
    attempt_no   INTEGER NOT NULL,
    in_tokens    INTEGER,
    out_tokens   INTEGER,
    cost_fen     INTEGER,
    status       TEXT NOT NULL CHECK (status IN ('ok','failed','unknown')),
    error        TEXT,
    request_sha  TEXT NOT NULL,
    response_sha TEXT,
    reservation  TEXT
);

-- Declared settings with provenance. A number here without a source is a guess.
CREATE TABLE IF NOT EXISTS settings (
    key         TEXT PRIMARY KEY,
    value       TEXT NOT NULL,
    source      TEXT NOT NULL,
    approved_at REAL,
    note        TEXT
);

-- ============================================================ living world (P3)
CREATE TABLE IF NOT EXISTS book_pages (
    object_id TEXT NOT NULL,
    page      INTEGER NOT NULL,
    text      TEXT NOT NULL,
    question  TEXT,
    PRIMARY KEY (object_id, page)
);

CREATE TABLE IF NOT EXISTS findings (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    at        REAL NOT NULL,
    object_id TEXT NOT NULL,
    page      INTEGER,
    text      TEXT NOT NULL,
    event     INTEGER
);

CREATE TABLE IF NOT EXISTS questions (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    at      REAL NOT NULL,
    text    TEXT NOT NULL,
    status  TEXT NOT NULL CHECK (status IN ('open','answered','abandoned')),
    source  TEXT NOT NULL,
    notes   INTEGER NOT NULL DEFAULT 0,
    answer  TEXT
);

-- What an action actually produced last time, per object+action. This is the
-- channel by which a harmful outcome reaches the next decision.
CREATE TABLE IF NOT EXISTS action_outcomes (
    object_id TEXT NOT NULL,
    action    TEXT NOT NULL,
    n         INTEGER NOT NULL,
    mean      REAL NOT NULL,
    last_at   REAL NOT NULL,
    PRIMARY KEY (object_id, action)
);

-- A correction from the user that outlives the conversation: "don't water the
-- mint" is a boundary, not a mood. It is checked by candidate generation, so
-- the model never has to remember it and cannot talk its way past it.
CREATE TABLE IF NOT EXISTS boundaries (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    at        REAL NOT NULL,
    object_id TEXT NOT NULL,
    action    TEXT,
    note      TEXT NOT NULL,
    origin    TEXT NOT NULL
);

-- What the user asserted about the past, checked against her own records.
-- A requirement and a claim arrive in the same sentence and must not merge.
CREATE TABLE IF NOT EXISTS claims (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    at      REAL NOT NULL,
    text    TEXT NOT NULL,
    subject TEXT,
    action  TEXT,
    verdict TEXT NOT NULL CHECK (verdict IN ('confirmed','contradicted','unconfirmed')),
    evidence TEXT
);

-- Claims are checked per predicate, with the evidence that bears on each one.
CREATE TABLE IF NOT EXISTS claim_checks (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    at              REAL NOT NULL,
    text            TEXT NOT NULL,
    subject         TEXT,
    action          TEXT,
    verdict         TEXT NOT NULL
                    CHECK (verdict IN ('supported','contradicted','insufficient')),
    parts           TEXT NOT NULL,
    evidence        TEXT NOT NULL,
    checked_against TEXT NOT NULL
);
