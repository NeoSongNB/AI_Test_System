"""Persist the existing Trace and online evaluation models in PostgreSQL."""

from alembic import op


revision = "0001_centers"
down_revision = None
branch_labels = None
depends_on = None

STATEMENTS = (
    """CREATE TABLE trials (
        trial_id TEXT PRIMARY KEY, run_id TEXT NOT NULL, case_id TEXT NOT NULL,
        repeat_index INTEGER NOT NULL, agent_id TEXT NOT NULL,
        UNIQUE (run_id, case_id, repeat_index)
    )""",
    """CREATE TABLE traces (
        agent_id TEXT NOT NULL, trace_id TEXT NOT NULL, trial_id TEXT REFERENCES trials(trial_id),
        run_id TEXT, case_id TEXT, turn_index INTEGER, agent_version TEXT, declared_version TEXT,
        envelope_hash TEXT, envelope JSONB, ending_hash TEXT, ending JSONB,
        sdk INTEGER NOT NULL DEFAULT 0, http INTEGER NOT NULL DEFAULT 0, imported INTEGER NOT NULL DEFAULT 0,
        observed_tokens BIGINT, has_error INTEGER NOT NULL DEFAULT 0, sealed INTEGER NOT NULL DEFAULT 0, collection_status TEXT NOT NULL DEFAULT 'missing',
        execution_status TEXT, http_status TEXT, start_time TEXT, end_time TEXT, duration_ms DOUBLE PRECISION,
        received_span_count INTEGER NOT NULL DEFAULT 0, expected_span_count INTEGER, legacy_event_count INTEGER NOT NULL DEFAULT 0, token_usage BIGINT,
        issues JSONB NOT NULL DEFAULT '[]', created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
        PRIMARY KEY (agent_id, trace_id)
    )""",
    """CREATE INDEX trace_run_trial ON traces (run_id, trial_id, turn_index)""",
    """CREATE INDEX trace_created ON traces (created_at, agent_id, trace_id)""",
    """CREATE TABLE spans (
        agent_id TEXT NOT NULL, trace_id TEXT NOT NULL, source TEXT NOT NULL, span_id TEXT NOT NULL,
        parent_span_id TEXT, name TEXT NOT NULL, type TEXT NOT NULL, seq INTEGER, payload JSONB NOT NULL, fingerprint TEXT NOT NULL,
        PRIMARY KEY (agent_id, trace_id, source, span_id),
        FOREIGN KEY (agent_id, trace_id) REFERENCES traces (agent_id, trace_id)
    )""",
    """CREATE INDEX span_types ON spans (agent_id, trace_id, type)""",
    """CREATE TABLE evidence (
        agent_id TEXT NOT NULL, trace_id TEXT NOT NULL, source TEXT NOT NULL, fingerprint TEXT NOT NULL,
        content JSONB NOT NULL, received_at TEXT NOT NULL, span_ids JSONB NOT NULL, batch_id TEXT NOT NULL,
        PRIMARY KEY (agent_id, trace_id, source, fingerprint),
        FOREIGN KEY (agent_id, trace_id) REFERENCES traces (agent_id, trace_id)
    )""",
    """CREATE TABLE trace_delivery (
        agent_id TEXT NOT NULL, trace_id TEXT NOT NULL, minute TEXT NOT NULL,
        duplicate_count BIGINT NOT NULL DEFAULT 0, conflict_count BIGINT NOT NULL DEFAULT 0,
        PRIMARY KEY (agent_id, trace_id, minute),
        FOREIGN KEY (agent_id, trace_id) REFERENCES traces (agent_id, trace_id)
    )""",
    """CREATE TABLE trace_imports (
        agent_id TEXT NOT NULL, trace_id TEXT NOT NULL, fingerprint TEXT NOT NULL,
        PRIMARY KEY (agent_id, trace_id)
    )""",
    """CREATE TABLE snapshots (
        snapshot_id TEXT PRIMARY KEY, trial_id TEXT NOT NULL REFERENCES trials(trial_id),
        created_at TEXT NOT NULL, content JSONB NOT NULL
    )""",
    """CREATE INDEX trace_agent_created ON traces (agent_id, created_at DESC, trace_id)""",
    """CREATE INDEX trace_trial_turn ON traces (trial_id, turn_index, trace_id)""",
    """CREATE TABLE configurations (
        kind TEXT NOT NULL, id TEXT NOT NULL, revision INTEGER NOT NULL, body JSONB NOT NULL,
        PRIMARY KEY (kind, id, revision)
    )""",
    """CREATE TABLE evidence_snapshots (
        id TEXT PRIMARY KEY, created DOUBLE PRECISION NOT NULL, body JSONB NOT NULL
    )""",
    """CREATE TABLE evaluations (
        id TEXT PRIMARY KEY, execution_id TEXT NOT NULL, policy_id TEXT NOT NULL, policy_revision INTEGER NOT NULL,
        evaluator_version TEXT NOT NULL, snapshot_id TEXT NOT NULL REFERENCES evidence_snapshots(id),
        dedupe TEXT NOT NULL UNIQUE, state TEXT NOT NULL, created DOUBLE PRECISION NOT NULL, completed DOUBLE PRECISION,
        attempts INTEGER NOT NULL DEFAULT 0, result JSONB, manual INTEGER NOT NULL DEFAULT 0, parent_id TEXT,
        review_id TEXT, candidate_id TEXT, duration_ms DOUBLE PRECISION
    )""",
    """CREATE INDEX evaluations_queue ON evaluations (state, created)""",
    """CREATE INDEX evaluations_policy ON evaluations (policy_id, created)""",
    """CREATE TABLE sampling_scans (
        policy_id TEXT NOT NULL, revision INTEGER NOT NULL, measured_at DOUBLE PRECISION NOT NULL,
        eligible INTEGER NOT NULL, selected INTEGER NOT NULL, dispatched INTEGER NOT NULL,
        PRIMARY KEY (policy_id, revision)
    )""",
    """CREATE TABLE receipts (
        action TEXT NOT NULL, key TEXT NOT NULL, fingerprint TEXT NOT NULL,
        status INTEGER NOT NULL, body JSONB NOT NULL, PRIMARY KEY (action, key)
    )""",
    """CREATE TABLE reviews (
        id TEXT PRIMARY KEY, evaluation_id TEXT NOT NULL UNIQUE REFERENCES evaluations(id) ON DELETE CASCADE,
        created DOUBLE PRECISION NOT NULL, reason TEXT NOT NULL
    )""",
    """CREATE TABLE alerts (
        id TEXT PRIMARY KEY, rule_id TEXT NOT NULL, target TEXT NOT NULL, status TEXT NOT NULL,
        triggered DOUBLE PRECISION NOT NULL, updated DOUBLE PRECISION NOT NULL, body JSONB NOT NULL
    )""",
    """CREATE UNIQUE INDEX active_alert ON alerts (rule_id, target)
        WHERE status IN ('pending', 'acknowledged')""",
    """CREATE INDEX alert_target ON alerts (rule_id, target, triggered)""",
    """CREATE TABLE observations (
        rule_id TEXT NOT NULL, target TEXT NOT NULL, revision INTEGER NOT NULL, bucket INTEGER NOT NULL,
        consecutive INTEGER NOT NULL, PRIMARY KEY (rule_id, target)
    )""",
    """CREATE TABLE patrol_executions (
        id TEXT PRIMARY KEY, plan_id TEXT NOT NULL, revision INTEGER NOT NULL, slot TEXT NOT NULL, scheduled DOUBLE PRECISION NOT NULL,
        state TEXT NOT NULL, run_id TEXT, body JSONB NOT NULL, UNIQUE (plan_id, slot)
    )""",
    """CREATE INDEX patrol_state ON patrol_executions (state, scheduled)""",
)

TABLES = ('trials', 'traces', 'spans', 'evidence', 'trace_delivery', 'trace_imports', 'snapshots', 'configurations', 'evidence_snapshots', 'evaluations', 'sampling_scans', 'receipts', 'reviews', 'alerts', 'observations', 'patrol_executions')


def upgrade():
    for statement in STATEMENTS:
        op.execute(statement)


def downgrade():
    for table in reversed(TABLES):
        op.drop_table(table)
