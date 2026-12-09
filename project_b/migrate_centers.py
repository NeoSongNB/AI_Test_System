"""Back up and import the two historical SQLite centers into PostgreSQL."""

import argparse
import json
import re
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory

from sqlalchemy.exc import SQLAlchemyError

from .database import ONLINE_WRITE_LOCK, TRACE_WRITE_LOCK, RepositoryConnection, check_schema, pool
from .settings import Settings, load_local_env
from .store import lock_directory, read_json


TABLES = {
    "traces.sqlite3": ("trials", "traces", "spans", "evidence", "trace_delivery", "trace_imports", "snapshots"),
    "online.sqlite3": ("configurations", "evidence_snapshots", "evaluations", "sampling_scans", "receipts",
                       "reviews", "alerts", "observations", "patrol_executions"),
}
JSON_FIELDS = {
    "traces": {"envelope", "ending", "issues"}, "spans": {"payload"}, "evidence": {"content", "span_ids"},
    "snapshots": {"content"}, "configurations": {"body"}, "evidence_snapshots": {"body"},
    "evaluations": {"result"}, "receipts": {"body"}, "alerts": {"body"}, "patrol_executions": {"body"},
}


class MigrationError(ValueError):
    pass


def readonly(path):
    return closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True))


def make_backups(source, destination):
    backed_up = {}
    for filename in TABLES:
        original = source / filename
        if original.is_file():
            target = destination / filename
            with readonly(original) as db, closing(sqlite3.connect(target)) as copy:
                db.backup(copy)
            backed_up[filename] = target
    if not backed_up:
        raise MigrationError("源目录没有可迁移的 Trace 或在线评测数据库。")
    return backed_up


def comparable(table, columns, row):
    return tuple(json.loads(value) if value is not None and column in JSON_FIELDS.get(table, ()) else value
                 for column, value in zip(columns, row))


def import_table(source, target, table, dry_run):
    definitions = source.execute(f"PRAGMA table_info({table})").fetchall()
    columns = [col[1] for col in definitions]
    primary = [index for _, index in sorted((col[-1], index) for index, col in enumerate(definitions) if col[-1])]
    if not primary or any(not re.fullmatch(r"[a-z_][a-z0-9_]*", col) for col in columns):
        raise MigrationError(f"源表结构无法识别（{table}）。")
    names = ",".join(f'"{col}"' for col in columns)
    where = " AND ".join(f'"{columns[index]}"=?' for index in primary)
    select = f"SELECT {names} FROM {table} WHERE {where}"
    params = ",".join("?" for _ in columns)
    insert = f"INSERT INTO {table} ({names}) VALUES ({params})"
    counts = {"source_rows": 0, "new_rows": 0, "matching_rows": 0}
    for values in source.execute(f"SELECT {names} FROM {table}"):
        counts["source_rows"] += 1
        key = tuple(values[index] for index in primary)
        existing = target.execute(select, key).fetchone()
        expected = comparable(table, columns, values)
        if existing is not None:
            if comparable(table, columns, existing) != expected:
                raise MigrationError(f"目标库已有同主键、内容不同的记录（{table}）。")
            counts["matching_rows"] += 1
            continue
        counts["new_rows"] += 1
        if not dry_run:
            target.execute(insert, values)
            written = target.execute(select, key).fetchone()
            if written is None or comparable(table, columns, written) != expected:
                raise MigrationError(f"目标记录核对失败（{table}）。")
    return counts


def check_source(db, filename, root):
    if db.execute("PRAGMA quick_check").fetchone() != ("ok",) or db.execute("PRAGMA foreign_key_check").fetchone():
        raise MigrationError(f"源库完整性校验失败（{filename}）。")
    table = "trials" if filename == "traces.sqlite3" else "patrol_executions"
    for (run_id,) in db.execute(f"SELECT DISTINCT run_id FROM {table} WHERE run_id IS NOT NULL"):
        if not isinstance(run_id, str) or not re.fullmatch(r"[0-9a-f]{32}", run_id):
            raise MigrationError(f"源库包含无效的 Run 引用（{filename}）。")
        status = root / "runs" / run_id / "status.json"
        if not status.is_file() or read_json(status).get("run_id") != run_id:
            raise MigrationError(f"源库引用了缺失的历史 Run（{filename}）。")


def migrate(root, backup_dir, engine, *, dry_run):
    if not root.is_dir():
        raise MigrationError("历史数据目录不存在。")
    check_schema(engine)
    writer = lock_directory(root)
    try:
        copies = make_backups(root, backup_dir)
        report = {}
        with engine.begin() as connection:
            target = RepositoryConnection(connection)
            target.execute("SELECT pg_advisory_xact_lock(?)", (ONLINE_WRITE_LOCK,))
            target.execute("SELECT pg_advisory_xact_lock(?)", (TRACE_WRITE_LOCK,))
            for filename, path in copies.items():
                with readonly(path) as source:
                    check_source(source, filename, root)
                    report[filename] = {name: import_table(source, target, name, dry_run)
                                        for name in TABLES[filename]}
        return report
    finally:
        writer.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, type=Path)
    parser.add_argument("--backup-dir", type=Path)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    if not args.dry_run and args.backup_dir is None:
        parser.error("正式迁移须指定一个新的 --backup-dir。")

    load_local_env()
    engine = pool(Settings())
    try:
        if args.dry_run:
            with TemporaryDirectory(prefix="project-b-centers-") as temporary:
                report = migrate(args.source.resolve(), Path(temporary), engine, dry_run=True)
        else:
            backup_dir = args.backup_dir.resolve()
            backup_dir.mkdir(parents=True, exist_ok=False)
            report = migrate(args.source.resolve(), backup_dir, engine, dry_run=False)
        print(json.dumps({"dry_run": args.dry_run, "tables": report}, ensure_ascii=False, indent=2))
    except (MigrationError, FileExistsError, RuntimeError) as error:
        parser.exit(1, f"{error}\n")
    except (SQLAlchemyError, sqlite3.Error, OSError, ValueError):
        parser.exit(1, "历史数据迁移未提交。请检查版本、数据库连通性、输入格式和备份路径。\n")
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
