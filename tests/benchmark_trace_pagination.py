"""Measure the Trace list query with a temporary PostgreSQL dataset."""

import argparse
import json
import sys
from pathlib import Path
from statistics import median, quantiles
from time import perf_counter

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from project_b.database import RepositoryConnection, check_schema, pool
from project_b.settings import Settings, load_local_env
from project_b.trace_store import LIST_ORDER, LIST_QUERY, TraceStore, project


def benchmark(engine, rows, samples, offset):
    check_schema(engine)
    with engine.connect() as connection:
        tx = connection.begin()
        try:
            db = RepositoryConnection(connection)
            db.execute("CREATE TEMP TABLE traces (LIKE public.traces INCLUDING ALL) ON COMMIT DROP")
            db.execute("""INSERT INTO traces (agent_id, trace_id, created_at, updated_at)
                SELECT 'benchmark-' || ((value-1) % 5), 'trace-' || value,
                       to_char(now() - value * interval '1 second', 'YYYY-MM-DD"T"HH24:MI:SS.MS"Z"'),
                       to_char(now(), 'YYYY-MM-DD"T"HH24:MI:SS.MS"Z"')
                FROM generate_series(1, ?) AS value""", (rows,))
            db.execute("ANALYZE traces")
            where, arguments = TraceStore.plan({"agent_id": "benchmark-0"})
            query = LIST_QUERY.format(where=where, order=LIST_ORDER["time"])
            params = (*arguments, 20, offset)
            plan = db.execute("EXPLAIN (ANALYZE, BUFFERS) " + query, params).fetchall()
            latency = []
            for _ in range(samples):
                start = perf_counter()
                total = db.execute("SELECT count(*) FROM traces t" + where, arguments).fetchone()[0]
                page = [project(row) for row in db.execute(query, params)]
                latency.append((perf_counter() - start) * 1000)
                if total != (rows + 4) // 5 or len(page) != min(20, max(0, total - offset)):
                    raise RuntimeError("分页结果与数据总数不一致。")
            return {"fixture_rows": rows, "matching_rows": total, "samples": samples, "offset": offset,
                    "page_size": 20, "p50_ms": round(median(latency), 3),
                    "p95_ms": round(quantiles(latency, n=20)[18], 3),
                    "plan": [row[0] for row in plan]}
        finally:
            tx.rollback()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rows", type=int, default=50000)
    parser.add_argument("--samples", type=int, default=100)
    parser.add_argument("--offset", type=int, default=500)
    args = parser.parse_args()
    if not 100 <= args.rows <= 1_000_000 or not 20 <= args.samples <= 5000 or not 0 <= args.offset <= 1_000_000:
        parser.error("rows 须在 100–1000000、samples 须在 20–5000，offset 须在 0–1000000。")
    load_local_env()
    engine = pool(Settings())
    try:
        print(json.dumps(benchmark(engine, args.rows, args.samples, args.offset), ensure_ascii=False, indent=2))
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
