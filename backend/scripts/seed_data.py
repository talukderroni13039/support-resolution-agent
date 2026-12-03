"""Create and fill the database. Run from `backend/`: `uv run python scripts/seed_data.py`.

Wipes existing data. Dates are relative to now, so re-run it if the demo data has aged.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.core.clock import SystemClock  # noqa: E402
from src.core.config import get_settings  # noqa: E402
from src.core.database import get_engine  # noqa: E402
from src.seeding import reset_and_seed  # noqa: E402


def main() -> None:
    counts = reset_and_seed(get_engine(), SystemClock())
    print(f"Seeded {get_settings().database_url}")
    for name, count in counts.items():
        print(f"  {name}: {count}")


if __name__ == "__main__":
    main()
