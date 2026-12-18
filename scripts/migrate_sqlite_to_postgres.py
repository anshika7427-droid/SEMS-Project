"""
Safe SQLite -> PostgreSQL Data Migration Script for SEMS.

Preserves all existing user accounts, subjects, tasks, milestones, resources,
schedule events, study sessions, notifications, and IDs without deleting or
modifying the local SQLite database.

Usage:
    1. Set DATABASE_URL in your environment (or .env) to your PostgreSQL URL.
    2. Run schema migrations on PostgreSQL first:
           alembic upgrade head
    3. Run this script:
           python scripts/migrate_sqlite_to_postgres.py
"""
import argparse
import sys
from datetime import date, datetime
from pathlib import Path

from sqlalchemy import create_engine, inspect, select, text
from sqlalchemy.orm import Session

# Ensure project root is on sys.path
BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))

from app.database import DB_PATH, get_sync_database_url  # noqa: E402
from app.models import (  # noqa: E402
    Base,
    Milestone,
    Notification,
    Resource,
    ScheduleAnalysis,
    ScheduleEvent,
    StudySession,
    Subject,
    Task,
    User,
)

MODELS_IN_ORDER = [
    User,
    Subject,
    Task,
    Milestone,
    Resource,
    ScheduleEvent,
    ScheduleAnalysis,
    StudySession,
    Notification,
]


def _coerce_value(col_type, val):
    if val is None:
        return None
    type_name = type(col_type).__name__.lower()
    if type_name == "date" and isinstance(val, str):
        return date.fromisoformat(val.split()[0].split("T")[0])
    if type_name == "datetime" and isinstance(val, str):
        cleaned = val.replace("Z", "+00:00")
        dt = datetime.fromisoformat(cleaned)
        if dt.tzinfo is not None:
            dt = dt.replace(tzinfo=None)
        return dt
    return val


def migrate_data(sqlite_path: Path, target_db_url: str, dry_run: bool = False) -> None:
    if not sqlite_path.exists():
        raise FileNotFoundError(f"Source SQLite database not found at: {sqlite_path}")

    sync_target_url = get_sync_database_url(target_db_url)
    if sync_target_url.startswith("sqlite"):
        raise ValueError("Target DATABASE_URL must point to PostgreSQL, not SQLite.")

    src_engine = create_engine(f"sqlite:///{sqlite_path.as_posix()}")
    dst_engine = create_engine(sync_target_url)

    src_tables = set(inspect(src_engine).get_table_names())
    dst_tables = set(inspect(dst_engine).get_table_names())

    missing_dst = [m.__tablename__ for m in MODELS_IN_ORDER if m.__tablename__ not in dst_tables]
    if missing_dst:
        raise RuntimeError(
            f"Target PostgreSQL database is missing tables: {missing_dst}. "
            "Run 'alembic upgrade head' against PostgreSQL before migrating data."
        )

    with Session(src_engine) as src_sess, Session(dst_engine) as dst_sess:
        for model in MODELS_IN_ORDER:
            table_name = model.__tablename__
            if table_name not in src_tables:
                print(f"[SKIP] Table '{table_name}' does not exist in source SQLite DB.")
                continue

            existing_dst_count = dst_sess.execute(
                text(f'SELECT COUNT(*) FROM "{table_name}"')
            ).scalar_one()
            if existing_dst_count > 0:
                raise RuntimeError(
                    f"Target table '{table_name}' already contains {existing_dst_count} rows. "
                    "Aborting to prevent overwriting or duplicating existing PostgreSQL data."
                )

        total_copied = 0
        for model in MODELS_IN_ORDER:
            table_name = model.__tablename__
            if table_name not in src_tables:
                continue

            rows = src_sess.execute(select(model)).scalars().all()
            print(f"[READ] {table_name}: {len(rows)} rows found in SQLite")
            if dry_run or not rows:
                continue

            cols = list(model.__table__.columns)
            for row in rows:
                payload = {
                    col.name: _coerce_value(col.type, getattr(row, col.name))
                    for col in cols
                }
                dst_sess.add(model(**payload))
            dst_sess.flush()
            total_copied += len(rows)

            # Reset PostgreSQL sequence so future inserts auto-increment safely
            dst_sess.execute(
                text(
                    f"SELECT setval(pg_get_serial_sequence('\"{table_name}\"', 'id'), "
                    f"COALESCE((SELECT MAX(id) FROM \"{table_name}\"), 1), "
                    f"(SELECT COUNT(*) > 0 FROM \"{table_name}\"))"
                )
            )

        if dry_run:
            print("[DRY RUN] No changes written to PostgreSQL.")
            dst_sess.rollback()
        else:
            dst_sess.commit()
            print(f"[SUCCESS] Migrated {total_copied} total rows to PostgreSQL without modifying SQLite.")


def main():
    parser = argparse.ArgumentParser(description="Migrate SEMS data from SQLite to PostgreSQL.")
    parser.add_argument("--sqlite-path", type=Path, default=DB_PATH, help="Path to source SQLite DB")
    parser.add_argument(
        "--target-url",
        type=str,
        default=None,
        help="Target PostgreSQL URL (defaults to DATABASE_URL env var)",
    )
    parser.add_argument("--dry-run", action="store_true", help="Verify tables and counts without writing")
    args = parser.parse_args()

    from app.config import DATABASE_URL as ENV_DB_URL

    target_url = (args.target_url or ENV_DB_URL or "").strip()
    if not target_url:
        print("ERROR: Provide --target-url or set DATABASE_URL in environment/.env.", file=sys.stderr)
        sys.exit(1)

    migrate_data(args.sqlite_path, target_url, dry_run=args.dry_run)


if __name__ == "__main__":
    main()
