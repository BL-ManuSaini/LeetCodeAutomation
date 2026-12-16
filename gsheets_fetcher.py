"""
LeetCode Student Tracking Automation (v3.1)
High-performance automation engine designed to synchronize student LeetCode progress
directly into centralized Google Spreadsheets.
"""

import logging
from datetime import datetime
from typing import Dict, List, Optional, Tuple

# Set up logging configuration
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[logging.StreamHandler()],
)
logger = logging.getLogger(__name__)

# Import from the modularised package to keep full backward compatibility
from leetcode_tracker.config import spreadsheets
from leetcode_tracker.client import LeetCodeClient
from leetcode_tracker.tracker import GoogleSheetsTracker

# ==========================================
#   Global / Backward-Compatible wrappers
# ==========================================


def get_username_from_url(url: str) -> Optional[str]:
    """Exposed for backward compatibility."""
    return LeetCodeClient.get_username(url)


def fetch_leetcode_stats_batch(
    usernames: List[str],
) -> Dict[str, Tuple[Optional[Dict[str, int]], Optional[datetime], Optional[str]]]:
    """Exposed for backward compatibility. Return format: {username: (counts, last_submission, error)}"""
    client = LeetCodeClient()
    stats_dict = client.fetch_stats_batch(usernames)
    return {
        user: (stats.counts, stats.last_submission, stats.error)
        for user, stats in stats_dict.items()
    }


def update_google_spreadsheet() -> None:
    """Exposed for backward compatibility."""
    leetcode_client = LeetCodeClient()
    tracker = GoogleSheetsTracker()
    # Pass the module-level 'spreadsheets' list to support dynamic rebinding/mutations
    tracker.run_sync(leetcode_client, spreadsheets)


if __name__ == "__main__":
    update_google_spreadsheet()
