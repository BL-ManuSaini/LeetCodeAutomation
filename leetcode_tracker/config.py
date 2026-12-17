import os
from datetime import datetime, timedelta, timezone
from typing import Dict, Mapping, Set

import requests
from requests.adapters import HTTPAdapter

LEETCODE_GRAPHQL_URL = "https://leetcode.com/graphql/"
CONFIG_FILE = "gsheet_config.json"
BATCH_SIZE = 35
# Active window rolling days
ACTIVE_WINDOW_DAYS = 7
# Runs within this many hours after the semester start only record baselines, so the
# first in-term run never credits solves made before the start (e.g. late on the eve).
BASELINE_GRACE_HOURS = 6

IST = timezone(timedelta(hours=5, minutes=30))
DEFAULT_TRACKING_START_DATE = "2027-01-04"  # Monday


def ist_midnight_ts(date_str: str) -> int:
    """Converts a YYYY-MM-DD string to the epoch timestamp of 00:00:00 IST on that date."""
    try:
        parsed = datetime.strptime(str(date_str).strip(), "%Y-%m-%d")
    except ValueError:
        raise ValueError(
            f"Invalid date {date_str!r}: expected format YYYY-MM-DD (e.g. 2027-01-04)"
        ) from None
    return int(parsed.replace(tzinfo=IST).timestamp())


def first_tuesday_on_or_after(ts: int) -> int:
    """Returns IST midnight of the first Tuesday on or after the IST date of ts."""
    day = datetime.fromtimestamp(ts, IST).date()
    days_ahead = (1 - day.weekday()) % 7  # Tuesday == 1
    target = day + timedelta(days=days_ahead)
    return int(datetime(target.year, target.month, target.day, tzinfo=IST).timestamp())


def _env_value(env: Mapping[str, str], key: str) -> str:
    """Returns the stripped env value; empty or whitespace-only counts as unset."""
    return (env.get(key) or "").strip()


def build_semester_schedule(env: Mapping[str, str]) -> Dict[str, Dict]:
    """Builds semester start dates and weekly cycle anchors from environment-style settings.

    TRACKING_START_DATE applies to every semester; TRACKING_START_DATE_4TH_SEM and
    TRACKING_START_DATE_6TH_SEM override it per semester. Empty values are ignored.
    """
    common = _env_value(env, "TRACKING_START_DATE") or DEFAULT_TRACKING_START_DATE
    start_4th = ist_midnight_ts(_env_value(env, "TRACKING_START_DATE_4TH_SEM") or common)
    start_6th = ist_midnight_ts(_env_value(env, "TRACKING_START_DATE_6TH_SEM") or common)
    common_start = ist_midnight_ts(common)

    def keyed(v4: int, v6: int) -> Dict[str, int]:
        return {
            "4th Semester": v4,
            "6th Semester": v6,
            "2nd Year": v4,
            "3rd Year": v6,
            "2nd_Year": v4,  # Backward compatibility for test suites
            "3rd_Year": v6,
        }

    return {
        "start_dates": keyed(start_4th, start_6th),
        "anchors": keyed(
            first_tuesday_on_or_after(start_4th), first_tuesday_on_or_after(start_6th)
        ),
        "default_start": common_start,
        "default_anchor": first_tuesday_on_or_after(common_start),
    }


_SCHEDULE = build_semester_schedule(os.environ)
# Semester start timestamps (00:00:00 IST)
SEMESTER_START_DATES = _SCHEDULE["start_dates"]
# Per-semester Tuesday anchors for the weekly progress cycle (Week 1 = Tue..Mon)
WEEKLY_CYCLE_ANCHORS = _SCHEDULE["anchors"]
# Default fallback anchor and start (common tracking start date)
WEEKLY_CYCLE_ANCHOR_TS = _SCHEDULE["default_anchor"]
TRAINING_START_TS = _SCHEDULE["default_start"]

SERVICE_ACCOUNT_FILE = os.environ.get("GOOGLE_SERVICE_ACCOUNT_FILE", "service-account.json")

# Production semester spreadsheets
PROD_SHEET_ID_4TH_SEM = "1NiClw6QCcCrpp-cIFcnDgO0GNxXwpysLlhFKZb2yfvU"
PROD_SHEET_ID_6TH_SEM = "1P5sRZXaVJmlmKxOIJ5GuUQmciYh5AoMCJk3dghsNPhs"

# Combined averages (test) spreadsheet; empty until created and supplied via AVERAGES_SHEET_ID
COMBINED_TEST_SHEET_ID = os.environ.get("AVERAGES_SHEET_ID", "").strip()

# ID Synchronization Pairs: [(prod_id, prod_ws, test_id, test_ws), ...]
ID_SYNC_PAIRS = (
    [
        (PROD_SHEET_ID_4TH_SEM, "LeetCodeTracker", COMBINED_TEST_SHEET_ID, "4th Sem Tracker"),
        (PROD_SHEET_ID_6TH_SEM, "LeetCodeTracker", COMBINED_TEST_SHEET_ID, "6th Sem Tracker"),
    ]
    if COMBINED_TEST_SHEET_ID
    else []
)

SPREADSHEETS_DEFAULT = [
    sheet_id
    for sheet_id in (PROD_SHEET_ID_4TH_SEM, PROD_SHEET_ID_6TH_SEM, COMBINED_TEST_SHEET_ID)
    if sheet_id
]
SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive",
]

# Use a persistent session for connection pooling
session = requests.Session()
adapter = HTTPAdapter(pool_connections=25, pool_maxsize=25)
session.mount("https://", adapter)
session.mount("http://", adapter)

# Blacklist of non-student usernames or reserved keywords
BLACKLIST: Set[str] = {
    "problemset",
    "contest",
    "discuss",
    "explore",
    "store",
    "premium",
    "irregular",
    "unknown",
    "none",
    "null",
    "n/a",
    "na",
    "nil",
    "-",
    "--",
    "no",
    "noid",
    "no id",
    "not available",
    "not_available",
    "absent",
    "dummy",
    "invalid",
    "icp",
}

# Allow dynamic spreadsheets overriding (for testing)
spreadsheets = list(SPREADSHEETS_DEFAULT)
