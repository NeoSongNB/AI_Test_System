"""Persistent online evaluation state, isolated from the offline execution slot."""

from contextlib import contextmanager
import json
import sqlite3
from time import time

from .store import conflict, missing, sqlite_json_text

SCHEMA = """
CREATE TABLE IF NOT EXISTS configurations (
    kind TEXT NOT NULL, id TEXT NOT NULL, revision INTEGER NOT NULL, body TEXT NOT NULL,
    PRIMARY KEY (kind, id, revision)
);
CREATE TABLE IF NOT EXISTS evidence_snapshots (
    id TEXT PRIMARY KEY, created REAL NOT NULL, body TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS evaluations (
    id TEXT PRIMARY KEY, execution_id TEXT NOT NULL, policy_id TEXT NOT NULL, policy_revision INTEGER NOT NULL,
    evaluator_version TEXT NOT NULL, snapshot_id TEXT NOT NULL REFERENCES evidence_snapshots(id),
    dedupe TEXT NOT NULL UNIQUE, state TEXT NOT NULL, created REAL NOT NULL, completed REAL,
    attempts INTEGER NOT NULL DEFAULT 0, result TEXT, manual INTEGER NOT NULL DEFAULT 0, parent_id TEXT,
    review_id TEXT, candidate_id TEXT, duration_ms REAL
);
CREATE INDEX IF NOT EXISTS evaluations_queue ON evaluations (state, created);
CREATE INDEX IF NOT EXISTS evaluations_policy ON evaluations (policy_id, created);
CREATE TABLE IF NOT EXISTS sampling_scans (
    policy_id TEXT NOT NULL, revision INTEGER NOT NULL, measured_at REAL NOT NULL,
    eligible INTEGER NOT NULL, selected INTEGER NOT NULL, dispatched INTEGER NOT NULL,
    PRIMARY KEY (policy_id, revision)
);
CREATE TABLE IF NOT EXISTS receipts (
    action TEXT NOT NULL, key TEXT NOT NULL, fingerprint TEXT NOT NULL,
    status INTEGER NOT NULL, body TEXT NOT NULL, PRIMARY KEY (action, key)
);
CREATE TABLE IF NOT EXISTS reviews (
    id TEXT PRIMARY KEY, evaluation_id TEXT NOT NULL UNIQUE REFERENCES evaluations(id) ON DELETE CASCADE,
    created REAL NOT NULL, reason TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS alerts (
    id TEXT PRIMARY KEY, rule_id TEXT NOT NULL, target TEXT NOT NULL, status TEXT NOT NULL,
    triggered REAL NOT NULL, updated REAL NOT NULL, body TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS active_alert ON alerts (rule_id, target)
    WHERE status IN ('pending', 'acknowledged');
CREATE INDEX IF NOT EXISTS alert_target ON alerts (rule_id, target, triggered);
CREATE TABLE IF NOT EXISTS observations (
    rule_id TEXT NOT NULL, target TEXT NOT NULL, revision INTEGER NOT NULL, bucket INTEGER NOT NULL,
    consecutive INTEGER NOT NULL, PRIMARY KEY (rule_id, target)
);
CREATE TABLE IF NOT EXISTS patrol_executions (
    id TEXT PRIMARY KEY, plan_id TEXT NOT NULL, revision INTEGER NOT NULL, slot TEXT NOT NULL, scheduled REAL NOT NULL,
    state TEXT NOT NULL, run_id TEXT, body TEXT NOT NULL, UNIQUE (plan_id, slot)
);
CREATE INDEX IF NOT EXISTS patrol_state ON patrol_executions (state, scheduled);
"""


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True, allow_nan=False)


class OnlineStore:
    json_text = staticmethod(sqlite_json_text)

    def __init__(self, path):
        self.path = path
        with self.connect(transaction=False) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(SCHEMA)
    def recover(self):
        with self.connect(write=True) as db:
            db.execute("UPDATE evaluations SET state='pending' WHERE state='running' AND attempts<2")
            db.execute("""UPDATE evaluations SET state='failed',result=?,completed=?
                          WHERE state='running'""", (encode({"error": "INTERRUPTED", "rubric_results": []}), time()))

    @contextmanager
    def connect(self, *, write=False, transaction=True):
        db = sqlite3.connect(self.path, timeout=5)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA foreign_keys=ON")
            if transaction:
                db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    @staticmethod
    def receipt(db, action, key, digest):
        previous = db.execute("SELECT * FROM receipts WHERE action=? AND key=?", (action, key)).fetchone()
        if previous:
            if previous["fingerprint"] != digest:
                raise conflict("IDEMPOTENCY_CONFLICT", "该幂等键已用于另一请求。")
            return previous["status"], json.loads(previous["body"])
        return None

    @staticmethod
    def remember(db, action, key, digest, response):
        status, body = response
        db.execute("INSERT INTO receipts VALUES (?,?,?,?,?)", (action, key, digest, status, encode(body)))
        return response

    @staticmethod
    def configs(db, kind):
        return [json.loads(row[0]) for row in db.execute(
            """SELECT body FROM configurations c WHERE kind=? AND revision=(SELECT max(v.revision)
               FROM configurations v WHERE v.kind=c.kind AND v.id=c.id) ORDER BY id""", (kind,))]

    @staticmethod
    def config(db, kind, identity, revision=None):
        where = "kind=? AND id=?"
        args = (kind, identity)
        if revision is not None:
            where += " AND revision=?"
            args += (revision,)
        row = db.execute(f"""SELECT body FROM configurations WHERE {where}
                             ORDER BY revision DESC LIMIT 1""", args).fetchone()
        if not row:
            raise missing("配置")
        return json.loads(row[0])

    @staticmethod
    def evaluation(db, identity):
        row = db.execute("""SELECT e.*,s.body AS snapshot FROM evaluations e JOIN evidence_snapshots s
                            ON s.id=e.snapshot_id WHERE e.id=?""", (identity,)).fetchone()
        if not row:
            raise missing("在线评测")
        return dict(row)

    @staticmethod
    def alert(db, identity):
        row = db.execute("SELECT body FROM alerts WHERE id=?", (identity,)).fetchone()
        if not row:
            raise missing("异常")
        return json.loads(row[0])

    @staticmethod
    def save_alert(db, row, target, when):
        db.execute("""INSERT INTO alerts VALUES (?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE
                      SET status=excluded.status,updated=excluded.updated,body=excluded.body""",
                   (row["alert_id"], row["rule_id"], target, row["status"], row["triggered_at"], when, encode(row)))
