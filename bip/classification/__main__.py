"""Run the classification refresh on a local SQLite file.

    python -m bip.classification refresh --db /path/to/copy.sqlite3 [--no-isolation-forest]

The database is migrated (additive v30-v32) and the refresh writes only the new tables.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from sqlalchemy import URL, create_engine

from bip.classification.pipeline import refresh
from bip.db.engine import migrate


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="bip.classification")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("refresh")
    r.add_argument("--db", required=True)
    r.add_argument("--no-isolation-forest", action="store_true")
    a = ap.parse_args(argv)
    path = Path(a.db)
    if not path.exists():
        print(f"no such database: {path}", file=sys.stderr)
        return 2
    eng = create_engine(URL.create("sqlite+pysqlite", database=str(path)))
    migrate(eng)
    stats = refresh(eng, use_isolation_forest=not a.no_isolation_forest)
    print(json.dumps(stats, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
