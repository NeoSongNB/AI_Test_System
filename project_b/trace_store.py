"""SQLite repository for Trace evidence, associations and immutable snapshots."""

from contextlib import contextmanager
from datetime import datetime, timezone
import json
import sqlite3
from uuid import uuid4

from .store import ApiError, conflict, missing, sqlite_json_kind, sqlite_json_text
from .trace_protocol import canonical, digest, scrub, scrub_wire

MAX_SPANS = 4096
MAX_TRACE_BYTES = 8 * 1024 * 1024

SCHEMA = """
CREATE TABLE IF NOT EXISTS trials (
    trial_id TEXT PRIMARY KEY, run_id TEXT NOT NULL, case_id TEXT NOT NULL,
    repeat_index INTEGER NOT NULL, agent_id TEXT NOT NULL,
    UNIQUE (run_id, case_id, repeat_index)
);
CREATE TABLE IF NOT EXISTS traces (
    agent_id TEXT NOT NULL, trace_id TEXT NOT NULL, trial_id TEXT REFERENCES trials(trial_id),
    run_id TEXT, case_id TEXT, turn_index INTEGER, agent_version TEXT, declared_version TEXT,
    envelope_hash TEXT, envelope TEXT, ending_hash TEXT, ending TEXT,
    sdk INTEGER NOT NULL DEFAULT 0, http INTEGER NOT NULL DEFAULT 0, imported INTEGER NOT NULL DEFAULT 0,
    observed_tokens INTEGER, has_error INTEGER NOT NULL DEFAULT 0, sealed INTEGER NOT NULL DEFAULT 0, collection_status TEXT NOT NULL DEFAULT 'missing',
    execution_status TEXT, http_status TEXT, start_time TEXT, end_time TEXT, duration_ms REAL,
    received_span_count INTEGER NOT NULL DEFAULT 0, expected_span_count INTEGER, legacy_event_count INTEGER NOT NULL DEFAULT 0, token_usage INTEGER,
    issues TEXT NOT NULL DEFAULT '[]', created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
    PRIMARY KEY (agent_id, trace_id)
);
CREATE INDEX IF NOT EXISTS trace_run_trial ON traces (run_id, trial_id, turn_index);
CREATE INDEX IF NOT EXISTS trace_created ON traces (created_at, agent_id, trace_id);
CREATE TABLE IF NOT EXISTS spans (
    agent_id TEXT NOT NULL, trace_id TEXT NOT NULL, source TEXT NOT NULL, span_id TEXT NOT NULL,
    parent_span_id TEXT, name TEXT NOT NULL, type TEXT NOT NULL, seq INTEGER, payload TEXT NOT NULL, fingerprint TEXT NOT NULL,
    PRIMARY KEY (agent_id, trace_id, source, span_id),
    FOREIGN KEY (agent_id, trace_id) REFERENCES traces (agent_id, trace_id)
);
CREATE INDEX IF NOT EXISTS span_types ON spans (agent_id, trace_id, type);
CREATE TABLE IF NOT EXISTS evidence (
    agent_id TEXT NOT NULL, trace_id TEXT NOT NULL, source TEXT NOT NULL, fingerprint TEXT NOT NULL,
    content TEXT NOT NULL, received_at TEXT NOT NULL, span_ids TEXT NOT NULL, batch_id TEXT NOT NULL,
    PRIMARY KEY (agent_id, trace_id, source, fingerprint),
    FOREIGN KEY (agent_id, trace_id) REFERENCES traces (agent_id, trace_id)
);
CREATE TABLE IF NOT EXISTS trace_delivery (
    agent_id TEXT NOT NULL, trace_id TEXT NOT NULL, minute TEXT NOT NULL,
    duplicate_count INTEGER NOT NULL DEFAULT 0, conflict_count INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (agent_id, trace_id, minute),
    FOREIGN KEY (agent_id, trace_id) REFERENCES traces (agent_id, trace_id)
);
CREATE TABLE IF NOT EXISTS trace_imports (
    agent_id TEXT NOT NULL, trace_id TEXT NOT NULL, fingerprint TEXT NOT NULL,
    PRIMARY KEY (agent_id, trace_id)
);
CREATE TABLE IF NOT EXISTS snapshots (
    snapshot_id TEXT PRIMARY KEY, trial_id TEXT NOT NULL REFERENCES trials(trial_id),
    created_at TEXT NOT NULL, content TEXT NOT NULL
);
"""

FILTERS = {"agent_id", "agent_version", "run_id", "trial_id", "case_id", "trace_id",
           "source", "execution_status", "collection_status", "start", "end", "span_type", "q"}
DETAIL_FIELDS = ("agent_id", "trace_id", "agent_version", "declared_version", "run_id", "trial_id", "case_id",
                 "turn_index", "created_at", "updated_at", "execution_status", "collection_status",
                 "start_time", "end_time", "duration_ms", "received_span_count", "expected_span_count",
                 "legacy_event_count", "token_usage", "has_error")
LIST_ORDER = {"time": "t.created_at DESC", "duration": "t.duration_ms DESC NULLS LAST, t.created_at DESC"}
LIST_QUERY = "SELECT t.* FROM traces t{where} ORDER BY {order}, t.agent_id, t.trace_id LIMIT ? OFFSET ?"


def stamp():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def sources(row):
    return [label for label in ("sdk", "http", "import") if row["imported" if label == "import" else label]]


def project(row):
    return {**{key: row[key] for key in DETAIL_FIELDS}, "sources": sources(row),
            "span_count": row["received_span_count"] + row["legacy_event_count"]}


def graph_issues(spans):
    """Classify each component once even for long chains or cycles."""
    parents = {row["span_id"]: row["parent_span_id"] for row in spans}
    result, resolved = {}, {}
    for span, parent in parents.items():
        if parent is not None and parent not in parents:
            result[span] = "missing_parent"
        current, chain = span, {}
        while current in parents and current not in resolved and current not in chain:
            chain[current] = len(chain)
            current = parents[current]
        issue = resolved.get(current)
        if current in chain:
            issue = "cycle"
            for member in list(chain)[chain[current]:]:
                result[member] = "cycle"
        elif current is not None and current not in parents:
            issue = "unreachable"
        for member in chain:
            resolved[member] = issue
            if issue:
                result.setdefault(member, issue)
    return result


def span_tokens(span):
    value = (span.get("metadata") or {}).get("token_usage")
    if isinstance(value, dict):
        value = value.get("total_tokens")
    return value if type(value) is int and 0 <= value <= 2**53 else None


def span_view(row, issues):
    value = json.loads(row["payload"])
    view = {**value, "source": row["source"], "integrity_issue": issues.get(row["span_id"]) if row["seq"] is None else None}
    if row["seq"] is None:
        metadata = value.get("metadata", {})
        for field in ("model_name", "tool_name", "skill_name"):
            if isinstance(metadata.get(field), str):
                view[field] = metadata[field]
        if (tokens := span_tokens(value)) is not None:
            view["token_usage"] = tokens
    return view


class TraceStore:
    json_text = staticmethod(sqlite_json_text)
    json_kind = staticmethod(sqlite_json_kind)
    raw_evidence_bytes_sql = "length(CAST(content AS BLOB))"
    storage_error = sqlite3.Error

    def __init__(self, path):
        self.path = path
        with self.connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(SCHEMA)

    @contextmanager
    def connect(self, write=False, snapshot=False):
        db = sqlite3.connect(self.path, timeout=5)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("PRAGMA synchronous=FULL")
            if write or snapshot:
                db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def trial(self, run_id, case_id, repeat_index, agent_id):
        with self.connect(write=True) as db:
            db.execute("INSERT INTO trials VALUES (?,?,?,?,?) ON CONFLICT(run_id,case_id,repeat_index) DO NOTHING",
                       (uuid4().hex, run_id, case_id, repeat_index, agent_id))
            return db.execute("SELECT trial_id FROM trials WHERE run_id=? AND case_id=? AND repeat_index=?",
                              (run_id, case_id, repeat_index)).fetchone()[0]

    def reserve(self, agent_id, trace_id, trial_id, version, turn):
        when = stamp()
        with self.connect(write=True) as db:
            db.execute("""INSERT INTO traces
                         (agent_id, trace_id, trial_id, run_id, case_id, turn_index, agent_version, created_at, updated_at)
                         SELECT agent_id, ?, trial_id, run_id, case_id, ?, ?, ?, ? FROM trials
                         WHERE trial_id=? AND agent_id=?""", (trace_id, turn, version, when, when, trial_id, agent_id))

    @staticmethod
    def find(db, key):
        return db.execute("SELECT * FROM traces WHERE agent_id=? AND trace_id=?", key).fetchone()

    @staticmethod
    def span_rows(db, key):
        return db.execute("""SELECT * FROM spans WHERE agent_id=? AND trace_id=?
                           ORDER BY source, seq, span_id""", key).fetchall()

    @staticmethod
    def trace_conflict(key):
        error = conflict("TRACE_CONFLICT", "Trace identity, context or immutable record conflicts.")
        error.trace_key = key
        return error

    def ingest(self, batch, secrets):
        try:
            with self.connect(write=True) as db:
                return self.apply_batch(db, batch, secrets)
        except ApiError as exc:
            if exc.body["error"]["code"] == "TRACE_CONFLICT":
                self.record_delivery_conflict(exc.trace_key)
            raise

    @staticmethod
    def record_delivery(db, key, minute, duplicates, conflicts):
        db.execute("""INSERT INTO trace_delivery VALUES (?,?,?,?,?) ON CONFLICT(agent_id,trace_id,minute)
                      DO UPDATE SET duplicate_count=trace_delivery.duplicate_count+excluded.duplicate_count,
                      conflict_count=trace_delivery.conflict_count+excluded.conflict_count""",
                   (*key, minute, duplicates, conflicts))

    def record_delivery_conflict(self, key):
        # The failed evidence transaction has already rolled back.
        try:
            with self.connect(write=True) as db:
                if self.find(db, key):
                    self.record_delivery(db, key, stamp()[:16], 0, 1)
        except self.storage_error:
            # Preserve the Collector's conflict response if diagnostic storage is unavailable.
            pass

    def apply_batch(self, db, batch, secrets, *, imported=False):
        counts = dict(accepted_spans=0, duplicate_spans=0, accepted_ends=0, duplicate_ends=0)
        changed = set()
        when, batch_id = stamp(), uuid4().hex
        for item in batch["traces"]:
            key = item["agent_id"], item["trace_id"]
            envelope = {k: v for k, v in item.items() if k not in {"spans", "end"}}
            envelope.update(run_id=item.get("run_id"), trial_id=item.get("trial_id"))
            envelope_hash = digest(envelope)
            row = self.find(db, key)
            if row is None:
                if envelope["run_id"] is not None:
                    raise self.trace_conflict(key)
                db.execute("""INSERT INTO traces (agent_id,trace_id,agent_version,imported,created_at,updated_at)
                              VALUES (?,?,?,?,?,?)""", (*key, scrub(envelope.get("agent_version"), secrets),
                                                        int(imported), when, when))
                row = self.find(db, key)
            if (bool(row["imported"]) != imported
                    or (row["run_id"], row["trial_id"]) != (envelope["run_id"], envelope["trial_id"])
                    or (row["envelope_hash"] and row["envelope_hash"] != envelope_hash)):
                raise self.trace_conflict(key)

            safe = scrub_wire(item, secrets)
            changed_item = not row['envelope_hash']
            db.execute("""UPDATE traces SET sdk=?, envelope_hash=?, envelope=?, declared_version=?
                          WHERE agent_id=? AND trace_id=?""",
                       (int(not imported), envelope_hash, canonical({k: v for k, v in safe.items() if k not in {'spans', 'end'}}),
                        safe.get("agent_version"), *key))
            source = "import" if imported else "sdk"
            duplicates = 0
            for span, clean in zip(item["spans"], safe["spans"]):
                count = self.put_span(db, key, source, clean, digest(span))
                counts["accepted_spans" if count else "duplicate_spans"] += 1
                duplicates += not count
                changed_item |= count
            if "end" in item:
                fingerprint = digest(item["end"])
                if row["ending_hash"] and row["ending_hash"] != fingerprint:
                    raise self.trace_conflict(key)
                counts["duplicate_ends" if row["ending_hash"] else "accepted_ends"] += 1
                duplicates += bool(row["ending_hash"])
                changed_item |= row["ending_hash"] is None
                db.execute("UPDATE traces SET ending=?, ending_hash=? WHERE agent_id=? AND trace_id=?",
                           (canonical(safe["end"]), fingerprint, *key))
            if duplicates and not imported:
                self.record_delivery(db, key, when[:16], duplicates, 0)
            if changed_item:
                self.evidence(db, key, source, digest(item), safe, when, batch_id,
                              [span["span_id"] for span in safe["spans"]])
                changed.add(key)
        for key in changed:
            self.refresh(db, key, when, strict=True)
        return counts

    def put_span(self, db, key, source, span, fingerprint):
        identity = (*key, source, span["span_id"])
        previous = db.execute("""SELECT fingerprint FROM spans
                                 WHERE agent_id=? AND trace_id=? AND source=? AND span_id=?""", identity).fetchone()
        if previous:
            if previous[0] != fingerprint:
                raise self.trace_conflict(key)
            return False
        db.execute("INSERT INTO spans VALUES (?,?,?,?,?,?,?,?,?,?)",
                   (*identity, span.get("parent_span_id"), span["name"], span["type"],
                    span.get("seq"), canonical(span), fingerprint))
        return True

    @staticmethod
    def evidence(db, key, source, fingerprint, value, when, batch_id, span_ids):
        db.execute("INSERT INTO evidence VALUES (?,?,?,?,?,?,?,?) ON CONFLICT DO NOTHING",
                   (*key, source, fingerprint, canonical(value), when, canonical(span_ids), batch_id))

    def legacy(self, key, events, status, secrets, *, tokens=None, raw=None):
        with self.connect(write=True) as db:
            self.apply_legacy(db, key, events, status, secrets, tokens=tokens, raw=raw)

    def apply_legacy(self, db, key, events, status, secrets, *, imported=False, declared=None, tokens=None, raw=None):
        when = stamp()
        if imported and self.find(db, key) is None:
            db.execute("""INSERT INTO traces (agent_id,trace_id,agent_version,imported,created_at,updated_at)
                          VALUES (?,?,?,1,?,?)""", (*key, scrub(str((declared or {}).get("agent_version") or ""), secrets) or None, when, when))
        if events is not None:
            safe = scrub(events, secrets)
            source = "import-legacy" if imported else "http"
            for original, event in zip(events, safe):
                data = event["data"]
                name = next((data.get(field) for field in ("name", "tool_name", "tool")
                             if isinstance(data.get(field), str) and data[field]), event["type"])
                span = {"span_id": "legacy-" + digest(original["id"])[:40], "event_id": event["id"],
                        "seq": event["seq"], "name": name, "type": event["type"], "legacy": True,
                        "metadata": {"event_type": event["type"]}, "event": event}
                for field in ("input", "output", "error", "status"):
                    if field in data:
                        span[field] = data[field]
                self.put_span(db, key, source, span, digest(original))
            content = {"events": safe, "declared": scrub(declared or {}, secrets)}
            if raw is not None:
                content["source_payload"] = scrub(raw, secrets)
            self.evidence(db, key, source, digest(content), content, when, uuid4().hex,
                          ["legacy-" + digest(event["id"])[:40] for event in events])
        db.execute("UPDATE traces SET http=?, http_status=?, observed_tokens=? WHERE agent_id=? AND trace_id=?",
                   (int(events is not None and not imported), status, tokens, *key))
        self.refresh(db, key, when)


    def import_traces(self, groups, secrets, preview, association=None):
        result = []
        with self.connect(write=True) as db:
            db.execute("SAVEPOINT preview_import")
            trial = None
            if association:
                trial = db.execute("SELECT * FROM trials WHERE run_id=? AND trial_id=?", association).fetchone()
                if trial is None:
                    raise missing("Trial")
            for group in groups:
                key = group["key"]
                if trial is not None and trial["agent_id"] != key[0]:
                    raise self.trace_conflict(key)
                fingerprint = digest({"group": group, "association": association})
                previous = db.execute("SELECT fingerprint FROM trace_imports WHERE agent_id=? AND trace_id=?",
                                      key).fetchone()
                if previous and previous[0] != fingerprint:
                    raise self.trace_conflict(key)
                duplicate = previous is not None
                if not duplicate:
                    if self.find(db, key) is not None:
                        raise self.trace_conflict(key)
                    if "items" in group:
                        self.apply_batch(db, {"traces": group["items"]}, secrets, imported=True)
                        for original, rewritten in zip(group["original"], group["items"]):
                            clean = scrub(original, secrets)
                            self.evidence(db, key, "import-original", digest(original),
                                          {"original": clean, "declared": scrub(group["declared"], secrets)},
                                          stamp(), uuid4().hex, [span["span_id"] for span in rewritten["spans"]])
                    if "events" in group:
                        self.apply_legacy(db, key, group["events"], None, secrets,
                                          imported=True, declared=group["declared"])
                    self.refresh(db, key, stamp(), strict=True)
                    if trial is not None:
                        db.execute("""UPDATE traces SET run_id=?, trial_id=?, case_id=?
                                      WHERE agent_id=? AND trace_id=?""",
                                   (trial["run_id"], trial["trial_id"], trial["case_id"], *key))
                    db.execute("INSERT INTO trace_imports VALUES (?,?,?)", (*key, fingerprint))
                result.append({"trace": project(self.find(db, key)), "declared": scrub(group["declared"], secrets),
                               "duplicate": duplicate})
            if preview:
                db.execute("ROLLBACK TO preview_import")
            db.execute("RELEASE preview_import")
        return result

    def refresh(self, db, key, when, strict=False):
        row = self.find(db, key)
        stored = self.span_rows(db, key)
        normalized = [span for span in stored if span["seq"] is None]
        legacy_count = len(stored) - len(normalized)
        raw_size = db.execute(f"""SELECT coalesce(sum({self.raw_evidence_bytes_sql}),0)
                                FROM evidence WHERE agent_id=? AND trace_id=?""", key).fetchone()[0]
        if len(stored) > MAX_SPANS or raw_size > MAX_TRACE_BYTES:
            raise self.trace_conflict(key)
        end = json.loads(row["ending"]) if row["ending"] else {}
        expected, received = end.get("expected_span_count"), len(normalized)
        if strict and expected is not None and received > expected:
            raise self.trace_conflict(key)
        issues = graph_issues(normalized)
        if row["envelope_hash"]:
            if not end and not row["sealed"]:
                # A finished child can arrive while its parent is still running.
                status = "collecting"
            elif not end or issues or expected != received:
                status = "partial"
            else:
                status = "complete" if received else "empty"
        elif row["http"] or row["imported"]:
            status = "complete" if legacy_count else "empty"
        else:
            status = "missing"
        payloads = [json.loads(span["payload"]) for span in normalized]
        tokens = row["observed_tokens"]
        if tokens is None and status == "complete":
            roots = [span for span in payloads if span["parent_span_id"] is None]
            if len(roots) == 1:
                tokens = span_tokens(roots[0])
        start = min((span["start_time"] for span in payloads), default=None)
        bounds = [span["end_time"] for span in payloads]
        if end:
            bounds.append(end["end_time"])
        finish = max(bounds, default=None)
        elapsed = (datetime.fromisoformat(finish.replace("Z", "+00:00"))
                   - datetime.fromisoformat(start.replace("Z", "+00:00"))).total_seconds() * 1000 if start else None
        has_error = any(json.loads(span["payload"]).get("status") in ("failed", "error", "cancelled") for span in stored)
        db.execute("""UPDATE traces SET collection_status=?, execution_status=?, start_time=?, end_time=?,
                     duration_ms=?, received_span_count=?, expected_span_count=?, legacy_event_count=?, token_usage=?, has_error=?, issues=?,
                     updated_at=? WHERE agent_id=? AND trace_id=?""",
                   (status, row["http_status"] or end.get("status"), start, finish, round(elapsed, 3) if elapsed is not None else None,
                    received, expected, legacy_count, tokens, int(has_error), canonical(issues), when, *key))

    @staticmethod
    def plan(filters):
        clauses, args = [], []
        for key, value in filters.items():
            if key == "source":
                column = {"sdk": "sdk", "http": "http", "import": "imported"}[value]
                clauses.append(f"t.{column}=1")
            elif key == "agent_version":
                clauses.append("(t.agent_version=? OR t.declared_version=?)")
                args.extend((value, value))
            elif key == "span_type":
                clauses.append("""EXISTS (SELECT 1 FROM spans s WHERE s.agent_id=t.agent_id
                                  AND s.trace_id=t.trace_id AND lower(s.type)=lower(?))""")
                args.append(value)
            elif key == "q":
                clauses.append("""(lower(t.trace_id) LIKE lower(?) ESCAPE '!' OR lower(t.agent_id) LIKE lower(?) ESCAPE '!'
                                  OR lower(t.case_id) LIKE lower(?) ESCAPE '!' OR EXISTS (SELECT 1 FROM spans s
                                  WHERE s.agent_id=t.agent_id AND s.trace_id=t.trace_id
                                    AND lower(s.name) LIKE lower(?) ESCAPE '!'))""")
                escaped = value.replace("!", "!!").replace("%", "!%").replace("_", "!_")
                args.extend([f"%{escaped}%"] * 4)
            elif key in {"start", "end"}:
                clauses.append("t.created_at >= ?" if key == "start" else "t.created_at <= ?")
                args.append(value)
            else:
                if key not in FILTERS:
                    raise ValueError("invalid filter")
                clauses.append(f"t.{key}=?")
                args.append(value)
        return (" WHERE " + " AND ".join(clauses) if clauses else ""), args

    def query(self, filters, offset, limit, sort):
        where, args = self.plan(filters)
        with self.connect(snapshot=True) as db:
            total = db.execute("SELECT count(*) FROM traces t" + where, args).fetchone()[0]
            rows = db.execute(LIST_QUERY.format(where=where, order=LIST_ORDER[sort]), (*args, limit, offset))
            return {"items": [project(row) for row in rows], "total": total, "offset": offset, "limit": limit}

    def summary(self, filters):
        where, args = self.plan(filters)
        with self.connect() as db:
            row = db.execute("""SELECT count(*) AS trace_count,
                              count(*) FILTER (WHERE collection_status IN ('complete','empty')) AS complete_count,
                              count(*) FILTER (WHERE execution_status IN ('failed','error','cancelled') OR
                                                   collection_status='partial' OR has_error=1) AS anomaly_count,
                              avg(duration_ms) AS average_duration_ms,
                              coalesce(sum(received_span_count+legacy_event_count),0) AS span_count
                              FROM traces t""" + where, args).fetchone()
        return {**dict(row), "complete_rate": row["complete_count"] / row["trace_count"] if row["trace_count"] else None}

    def detail(self, db, key, *, wire=False):
        row = self.find(db, key)
        if row is None:
            raise missing("Trace")
        issues = json.loads(row["issues"])
        envelope = json.loads(row["envelope"]) if row["envelope"] else {}
        detail = {**project(row), "metadata": envelope.get("metadata"), "issues": issues,
                  "spans": [span_view(span, issues) for span in self.span_rows(db, key)]}
        if wire:
            detail["_wire"] = {"envelope": envelope, "end": json.loads(row["ending"]) if row["ending"] else None}
        return detail

    def read(self, key, snapshot_id=None, *, wire=False):
        if snapshot_id:
            snapshot = self.read_snapshot(snapshot_id)
            for trace in snapshot["traces"]:
                if (trace["agent_id"], trace["trace_id"]) == key:
                    return trace if wire else {k: v for k, v in trace.items() if k != "_wire"}
            raise missing("Trace 快照")
        with self.connect(snapshot=True) as db:
            return self.detail(db, key, wire=wire)

    def raw(self, key, offset, limit):
        with self.connect(snapshot=True) as db:
            return self.raw_page(db, key, offset, limit)

    def raw_page(self, db, key, offset, limit):
        if not self.find(db, key):
            raise missing("Trace")
        total = db.execute("SELECT count(*) FROM evidence WHERE agent_id=? AND trace_id=?", key).fetchone()[0]
        sql = """SELECT source, fingerprint, content, received_at, span_ids, batch_id FROM evidence
                 WHERE agent_id=? AND trace_id=? ORDER BY received_at, source, fingerprint"""
        rows = db.execute(sql + " LIMIT ? OFFSET ?", (*key, limit, offset)) if limit >= 0 else db.execute(sql, key)
        return {"items": [{**dict(row), "content": json.loads(row["content"]), "span_ids": json.loads(row["span_ids"])}
                          for row in rows], "total": total, "offset": offset, "limit": limit}

    def export(self, key, snapshot_id=None):
        if not snapshot_id:
            with self.connect(snapshot=True) as db:
                detail = self.detail(db, key)
                return detail, self.raw_page(db, key, 0, -1)["items"]
        detail = self.read(key, snapshot_id, wire=True)
        wire = detail.pop("_wire", {})
        envelope = wire.get("envelope")
        spans = detail["spans"]
        evidence = []
        if envelope:
            fields = {"span_id", "parent_span_id", "name", "type", "start_time", "end_time",
                      "duration_ms", "status", "input", "output", "error", "metadata"}
            sdk = [{k: v for k, v in span.items() if k in fields} for span in spans if span["source"] == "sdk"]
            for offset in range(0, len(sdk), 128):
                evidence.append({"source": "sdk", "content": {**envelope, "spans": sdk[offset:offset + 128]}})
            if wire.get("end"):
                evidence.append({"source": "sdk", "content": {**envelope, "spans": [], "end": wire["end"]}})
        if "http" in detail["sources"]:
            evidence.append({"source": "http", "content": {"events": [span["event"] for span in spans
                                                                     if span["source"] == "http"]}})
        return detail, evidence

    def trial_traces(self, run_id, trial_id):
        with self.connect(snapshot=True) as db:
            if not db.execute("SELECT 1 FROM trials WHERE run_id=? AND trial_id=?", (run_id, trial_id)).fetchone():
                raise missing("Trial")
            return [project(row) for row in db.execute("""SELECT * FROM traces WHERE trial_id=?
                                                        ORDER BY turn_index""", (trial_id,))]

    def snapshot(self, run_id, trial_id, seal=False):
        with self.connect(write=True) as db:
            trial = db.execute("SELECT * FROM trials WHERE run_id=? AND trial_id=?", (run_id, trial_id)).fetchone()
            if trial is None:
                raise missing("Trial")
            keys = [tuple(row) for row in db.execute("""SELECT agent_id,trace_id FROM traces WHERE trial_id=? AND imported=0
                                                      ORDER BY turn_index""", (trial_id,))]
            when = stamp()
            if seal:
                db.execute("UPDATE traces SET sealed=1 WHERE trial_id=? AND imported=0", (trial_id,))
                for key in keys:
                    self.refresh(db, key, when)
            snapshot_id = uuid4().hex
            snapshot = {**dict(trial), "snapshot_id": snapshot_id, "created_at": when,
                        "traces": [self.detail(db, key, wire=True) for key in keys]}
            db.execute("INSERT INTO snapshots VALUES (?,?,?,?)", (snapshot_id, trial_id, when, canonical(snapshot)))
            return snapshot

    def read_snapshot(self, snapshot_id):
        with self.connect() as db:
            row = db.execute("SELECT content FROM snapshots WHERE snapshot_id=?", (snapshot_id,)).fetchone()
        if row is None:
            raise missing("Trace 快照")
        return json.loads(row[0])
