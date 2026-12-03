#!/usr/bin/env python3
# =============================================================================
# @file:         tools/compare_yield_runs_readonly.py
# @brief:        Read-only equality check: derived run reader vs the exact history query.
# @details:      Responsibilities: compare, slot by slot, the rows returned by
#                `core.yield_engine._interval_history_query` (the production reader)
#                with the rows returned by `core.yield_runs.reader_query` (the
#                derived-runs reader on top of `yield_run_boundaries`).
#                Main API: main(), compare_window(), describe_mismatch()
#                Side effects: SELECT only, inside one READ ONLY transaction.
# @dependencies: internal: core.db.connection, core.yield_engine, core.yield_runs
#                | external: psycopg
# @notes:        Never writes, never runs DDL, never commits, and never reads
#                YIELD_DERIVED_RUNS_ENABLED (the derived SQL is built directly).
#                Intended for an already-activated COPY database only.
#                Mismatch output reports row position and column NAMES, never values.
# =============================================================================

"""Read-only equality check between the derived run reader and the exact history query.

Both sides are SELECTs executed in the same READ ONLY transaction, so the script
cannot modify data even if a query were mis-built.

Exit codes:
  0  every compared window is identical
  1  at least one mismatch
  2  derived state is missing, empty or not ready
  3  the session was not read-only
"""

from __future__ import annotations

import argparse
import sys
import time

import psycopg

from core.db.connection import ConnectionAdapter
from core.yield_engine import _interval_history_query
from core.yield_runs import reader_query

# Output column order of `_interval_history_query`; used only to name differing
# columns in mismatch reports. Values themselves are never printed.
COLUMNS = (
    "printer_ip",
    "color",
    "usage_counter",
    "toner_level",
    "raw_level",
    "source",
    "valid",
    "reject_reason",
    "timestamp",
    "cartridge_key",
    "full_color",
    "print_total",
)

_SNAPSHOT_SQL = """SELECT to_regclass('yield_run_meta') IS NOT NULL
    AND to_regclass('yield_run_slots') IS NOT NULL
    AND to_regclass('yield_run_boundaries') IS NOT NULL"""

_READY_SQL = "SELECT ready AND version = 1 FROM yield_run_meta WHERE singleton"


def describe_mismatch(legacy, derived):
    """Describe where two result lists differ, without printing any payload."""
    if len(legacy) != len(derived):
        return f"rows legacy={len(legacy)} derived={len(derived)}"
    for position, (expected, actual) in enumerate(zip(legacy, derived)):
        if expected == actual:
            continue
        if len(expected) != len(actual):
            return (f"row={position} "
                    f"width legacy={len(expected)} derived={len(actual)}")
        changed = [name for name, left, right in zip(COLUMNS, expected, actual)
                   if left != right]
        return f"row={position} columns={'|'.join(changed)}"
    return "row=none columns=none"


def compare_window(conn, options, tag):
    """Compare one window; return (equal, printed_line)."""
    legacy_sql, legacy_params = _interval_history_query(conn, **options)
    derived_sql, derived_params = reader_query(
        legacy_sql,
        legacy_params,
        ip=options.get("ip"),
        color=options.get("color"),
        limit=options.get("limit", 400),
    )

    started = time.perf_counter()
    legacy = conn.execute(legacy_sql, legacy_params).fetchall()
    legacy_seconds = time.perf_counter() - started

    started = time.perf_counter()
    derived = conn.execute(derived_sql, derived_params).fetchall()
    derived_seconds = time.perf_counter() - started

    timing = (f"rows={len(legacy)} legacy={legacy_seconds:.2f}s "
              f"derived={derived_seconds:.3f}s")
    if legacy == derived:
        return True, f"{tag} EQUAL {timing}"
    return False, f"{tag} MISMATCH {describe_mismatch(legacy, derived)} {timing}"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="Read-only comparison of the derived yield-run reader "
                    "against _interval_history_query. COPY database only."
    )
    parser.add_argument("--dsn", required=True,
                        help="PostgreSQL DSN of the COPY database (never a live writer)")
    parser.add_argument("--limit", type=int, default=400,
                        help="runs per slot to compare (default 400)")
    parser.add_argument("--limit-slots", type=int, default=0,
                        help="compare only the first N history slots")
    parser.add_argument("--statement-timeout", type=int, default=300,
                        help="per-statement timeout in seconds (default 300)")
    parser.add_argument("--include-bulk", action="store_true",
                        help="also compare the whole-fleet read (heavy full window)")
    args = parser.parse_args(argv)

    raw = psycopg.connect(args.dsn, autocommit=False)
    try:
        # Session-level guarantee: PostgreSQL itself rejects any write below.
        raw.read_only = True
        conn = ConnectionAdapter(raw, backend="postgresql")
        conn.execute(
            "SELECT set_config('statement_timeout', ?, true)",
            (f"{max(1, int(args.statement_timeout))}s",),
        )

        present = conn.execute(_SNAPSHOT_SQL).fetchone()[0]
        marker = conn.execute(_READY_SQL).fetchall()
        if not present or marker != [(True,)]:
            print("NOT_ACTIVATED_OR_NOT_READY: derived run tables are missing, "
                  "empty or not ready; nothing to compare")
            return 2

        slots = conn.execute(
            "SELECT DISTINCT printer_ip, LOWER(color) FROM toner_snapshots_v2 "
            "ORDER BY 1, 2"
        ).fetchall()
        if args.limit_slots and args.limit_slots > 0:
            slots = slots[: args.limit_slots]
        print(f"scope=history_reader_only slots={len(slots)} limit={args.limit}",
              flush=True)

        failures = 0
        for ordinal, (ip, color) in enumerate(slots, 1):
            equal, line = compare_window(
                conn,
                {"ip": ip, "color": color, "limit": args.limit},
                f"[{ordinal}/{len(slots)}] {ip}/{color}",
            )
            print(line, flush=True)
            failures += 0 if equal else 1

        # Non-default limits and the color-only filter on the first two slots.
        for ip, color in slots[:2]:
            for limit in (0, 1, 3, 1000):
                equal, line = compare_window(
                    conn,
                    {"ip": ip, "color": color, "limit": limit},
                    f"[limit={limit}] {ip}/{color}",
                )
                print(line, flush=True)
                failures += 0 if equal else 1
            equal, line = compare_window(conn, {"color": color, "limit": args.limit},
                                         f"[color-only] {color}")
            print(line, flush=True)
            failures += 0 if equal else 1

        if args.include_bulk:
            equal, line = compare_window(conn, {"limit": args.limit}, "[bulk]")
            print(line, flush=True)
            failures += 0 if equal else 1

        # Prove the session could not have written anything.
        mode = str(conn.execute(
            "SELECT current_setting('transaction_read_only')").fetchone()[0]).lower()
        if mode not in {"on", "true"}:
            print("SESSION_NOT_READ_ONLY")
            return 3

        print("RESULT", "EQUAL" if failures == 0 else f"MISMATCH({failures})")
        return 0 if failures == 0 else 1
    finally:
        # Read-only work only; rollback keeps the copy untouched.
        try:
            raw.rollback()
        except Exception:
            pass
        raw.close()


if __name__ == "__main__":
    sys.exit(main())
