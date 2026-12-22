"""Fill in missing capture dates from each photo's EXIF header (see app/capture_dates.py).

Run with:  python scripts/backfill_capture_dates.py --dry-run   (report only)
           python scripts/backfill_capture_dates.py             (write)
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.capture_dates import backfill_capture_dates  # noqa: E402
from app.config import get_config  # noqa: E402
from app.db.session import init_engine, session_scope  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dry-run", action="store_true", help="only report what would be filled in")
    args = parser.parse_args()

    config = get_config()
    init_engine(config.db_path)
    with session_scope() as session:
        counts = backfill_capture_dates(session, dry_run=args.dry_run)
    verb = "Would fill" if args.dry_run else "Filled"
    print(f"Checked {counts['checked']:,} photos without a capture date.")
    print(f"  {verb} in: {counts['filled']:,}")
    print(f"  No date in the file: {counts['no_date_in_file']:,}")
    print(f"  Unreadable / missing: {counts['unreadable']:,}")
    print(f"  Skipped, drive not connected: {counts['drive_not_connected']:,}")


if __name__ == "__main__":
    main()
