"""
Runs the full student roster sync (LeetCode ID, Name, Section, new/renamed students)
from Production to Test sheets.
"""

import logging
from leetcode_tracker.tracker import GoogleSheetsTracker

# Set up logging configuration
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[logging.StreamHandler()],
)

logger = logging.getLogger(__name__)


def sync_ids():
    logger.info("Running full roster sync (IDs, names, sections, new/renamed students)...")
    tracker = GoogleSheetsTracker()
    tracker.authenticate()
    tracker.sync_student_roster()


if __name__ == "__main__":
    sync_ids()
