"""
One-time (re-runnable) setup of the combined averages spreadsheet named by AVERAGES_SHEET_ID:

1. Seeds empty semester tracker tabs with the production header.
2. Runs the full roster sync so every student row exists (counts arrive with the daily sync).
3. Rebuilds the 'Section Analytics' tab: per-section averages and medians as live formulas,
   with all charts placed below the tables.

Re-running replaces the 'Section Analytics' tab; the tracker tabs are only ever added to.
"""

import logging
import sys

import gspread

from leetcode_tracker.config import COMBINED_TEST_SHEET_ID, ID_SYNC_PAIRS
from leetcode_tracker.section_analytics import (
    ANALYTICS_TAB,
    SemesterSource,
    build_analytics_rows,
    chart_requests,
    ensure_tracker_header,
    extract_sections,
    format_requests,
)
from leetcode_tracker.tracker import GoogleSheetsTracker

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[logging.StreamHandler()],
)
logger = logging.getLogger(__name__)


def seed_tracker_tabs(tracker: GoogleSheetsTracker) -> list:
    """Seed headers, returning (prod_ws, test_ws) per configured pair."""
    pairs = []
    for prod_id, prod_ws_title, test_id, test_ws_title in ID_SYNC_PAIRS:
        prod_ws = tracker.resolve_worksheet(tracker.client.open_by_key(prod_id), prod_ws_title)
        test_ws = tracker.client.open_by_key(test_id).worksheet(test_ws_title)
        if ensure_tracker_header(test_ws, prod_ws.row_values(1)):
            logger.info(f"Seeded header row in '{test_ws_title}'.")
        pairs.append((prod_ws, test_ws))
    return pairs


def rebuild_analytics_tab(ss, sources) -> None:
    rows, layouts = build_analytics_rows(sources)
    width = max(len(r) for r in rows)

    try:
        ss.del_worksheet(ss.worksheet(ANALYTICS_TAB))
        logger.info(f"Removed existing '{ANALYTICS_TAB}' tab.")
    except gspread.exceptions.WorksheetNotFound:
        pass

    ws = ss.add_worksheet(ANALYTICS_TAB, rows=max(len(rows) + 120, 200), cols=max(width, 26))
    ws.update(rows, "A1", value_input_option="USER_ENTERED")
    ss.batch_update({"requests": format_requests(ws.id, layouts, width) + chart_requests(ws.id, layouts)})
    logger.info(f"Built '{ANALYTICS_TAB}' with {len(layouts)} semester block(s) and charts below.")


def main() -> int:
    if not COMBINED_TEST_SHEET_ID:
        logger.error("AVERAGES_SHEET_ID is not set; nothing to set up.")
        return 1

    tracker = GoogleSheetsTracker()
    tracker.authenticate()

    pairs = seed_tracker_tabs(tracker)
    tracker.sync_student_roster()

    sources = []
    for prod_ws, test_ws in pairs:
        sections = extract_sections(prod_ws.get_all_values())
        header = tuple(h.strip() for h in test_ws.row_values(1))
        logger.info(f"'{test_ws.title}': {len(sections)} section(s) {', '.join(sections)}")
        sources.append(SemesterSource(tab=test_ws.title, sections=sections, header=header))

    rebuild_analytics_tab(tracker.client.open_by_key(COMBINED_TEST_SHEET_ID), sources)
    return 0


if __name__ == "__main__":
    sys.exit(main())
