"""Maintenance commands:   python -m server.db backup FILE | check | stats      (database in CUTPLAN_DATA_DIR, default finals/var/jobs.db)
backup works while the server runs (SQLite online backup). Restore = stop the server and copy the backup over jobs.db."""

import argparse, json, sqlite3, sys
from pathlib import Path
from ..settings import SETTINGS
from .database import Database


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m server.db", description=__doc__.splitlines()[0])
    parser.add_argument(
        "--file", default=str(SETTINGS.data_dir / "jobs.db"), help="database file (default: CUTPLAN_DATA_DIR/jobs.db)"
    )
    sub = parser.add_subparsers(dest="command", required=True)
    b = sub.add_parser("backup", help="write a consistent copy of the database")
    b.add_argument("destination")
    sub.add_parser("check", help="integrity, foreign keys and schema version; exit code 1 when something is wrong")
    sub.add_parser("stats", help="size and row counts")
    args = parser.parse_args(argv)
    if not Path(args.file).exists():
        print(f"Không thấy tệp dữ liệu {args.file}", file=sys.stderr)
        return 2
    try:
        db = Database(Path(args.file), repair=False)
    except sqlite3.Error as e:
        print(f"Không mở được tệp: {e}", file=sys.stderr)
        return 1
    try:
        if args.command == "backup":
            print(f"Đã sao lưu vào {db.backup(Path(args.destination))}")
        elif args.command == "stats":
            print(json.dumps(db.stats(), indent=2, ensure_ascii=False))
        else:
            problems = db.check()
            print("OK" if not problems else "\n".join(problems))
            return 1 if problems else 0
    except sqlite3.Error as e:
        print(f"Lỗi cơ sở dữ liệu: {e}", file=sys.stderr)
        return 1
    finally:
        db.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
