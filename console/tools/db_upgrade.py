"""Bring the database schema up to date; the compose ``migrate`` one-shot runs it.

    python3 tools/db_upgrade.py

It runs alone, before the app starts, so creating tables never races between
processes:

* **Fresh database** (no device table): create the whole schema from the models and
  stamp it at the migration head.
* **Stamped database:** ``alembic upgrade head``.

Exit codes: 0 up to date, 1 migration failed.
"""
from __future__ import annotations

import sys
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

MIGRATIONS = str(Path(__file__).resolve().parents[1] / "migrations")


def say(message: str) -> None:
    # print, not logging: alembic's env.py runs fileConfig(), which disables the
    # loggers that already exist.
    print(f"db_upgrade: {message}", file=sys.stderr, flush=True)


def main() -> int:
    from flask_migrate import stamp, upgrade
    from sqlalchemy import inspect

    from app import app, db

    with app.app_context():
        try:
            if "device" not in set(inspect(db.engine).get_table_names()):
                say("Empty database: creating the schema and stamping it at head")
                db.create_all()
                stamp(directory=MIGRATIONS)
            else:
                upgrade(directory=MIGRATIONS)
        except Exception:
            traceback.print_exc()
            say("Migration FAILED; the app will not start. Fix it, or restore a backup.")
            return 1
    say("the database schema is up to date")
    return 0


if __name__ == "__main__":
    sys.exit(main())
