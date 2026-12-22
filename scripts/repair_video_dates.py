"""File videos under the date they were recorded, not the date they were last saved.

Run with:  python scripts/repair_video_dates.py           (dry run: report only)
           python scripts/repair_video_dates.py --apply   (write)

Writes nothing but the capture_date column, and never a video file. The dry run opens
the database read-only.
"""

from __future__ import annotations

import argparse
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from app.capture_dates import repair_video_dates  # noqa: E402
from app.config import get_config  # noqa: E402
from app.db.session import init_engine, session_scope  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--apply", action="store_true", help="write the dates (default: only report)")
    args = parser.parse_args()

    db_path = get_config().db_path
    if not db_path.is_file():
        sys.exit(f"No database at {db_path}")
    if args.apply:
        init_engine(db_path)
        with session_scope() as session:
            counts = repair_video_dates(session, dry_run=False)
    else:
        uri = f"{db_path.resolve().as_uri()}?mode=ro"
        engine = create_engine("sqlite://", creator=lambda: sqlite3.connect(uri, uri=True))
        with Session(engine) as session:
            counts = repair_video_dates(session)
    verb = "Changed" if args.apply else "Would change"
    print(f"Checked {counts['checked']:,} videos.")
    print(f"  {verb}: {counts['changed']:,}")
    print(f"    to another year: {counts['other_year']:,}")
    print(f"    to another day in the same year: {counts['other_day']:,}")
    print(f"    only the time of day: {counts['other_time']:,}")
    print(f"    had no date: {counts['had_no_date']:,}")
    print(f"  Already right: {counts['already_right']:,}")
    print(f"  No Apple recording date (left as is): {counts['no_apple_date']:,}")
    print(f"  Unreadable / missing: {counts['unreadable']:,}")
    print(f"  Skipped, drive not connected: {counts['drive_not_connected']:,}")
    if not args.apply:
        print("Dry run: nothing was written. Run again with --apply to change the dates.")


if __name__ == "__main__":
    main()
