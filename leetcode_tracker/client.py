import json
import logging
import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Dict, List, Optional, Tuple

from leetcode_tracker.config import LEETCODE_GRAPHQL_URL, BLACKLIST, session, TRAINING_START_TS
from leetcode_tracker.models import LeetCodeStats

logger = logging.getLogger(__name__)


class LeetCodeClient:
    """Client for fetching and parsing student statistics from the LeetCode GraphQL API."""

    def __init__(self) -> None:
        self.session = session

    @staticmethod
    def get_username(url: Optional[str]) -> Optional[str]:
        """Intelligently extracts LeetCode username from full URLs, plain text, or profile formats."""
        if not url or not isinstance(url, str):
            return None
        url = url.strip()

        username = None
        # Case 1: "Username - LeetCode Profile" (with optional trailing links)
        if re.search(r" - LeetCode Profile", url, re.IGNORECASE):
            username = re.sub(r" - LeetCode Profile.*", "", url, flags=re.IGNORECASE).strip()

        # Case 2: Standard LeetCode URL (case-insensitive, with or without scheme)
        elif re.search(r"leetcode\.com", url, re.IGNORECASE):
            match = re.search(r"leetcode\.com/(?:u/)?([^/?#\s]+)", url, re.IGNORECASE)
            if match:
                username = match.group(1)

        # Case 3: Plain username (no spaces or slashes)
        elif " " not in url and "/" not in url:
            username = url

        if username and username.lower() in BLACKLIST:
            return None
        return username

    def fetch_private_profile_counts(
        self, username: str
    ) -> Tuple[str, Optional[Dict[str, int]]]:
        """Worker function to fetch overall solved counts for private/restricted profiles.

        Returns (username, None) on any failure so callers never mistake a failed fetch for zero solves.
        """
        query = "query($u: String!) { matchedUser(username: $u) { submitStats { acSubmissionNum { difficulty count } } } }"
        for attempt in range(2):
            try:
                resp = self.session.post(
                    LEETCODE_GRAPHQL_URL,
                    json={"query": query, "variables": {"u": username}},
                    timeout=15,
                )
                if resp.status_code == 200:
                    d = (resp.json().get("data") or {}).get("matchedUser")
                    if d:
                        counts = {
                            item["difficulty"]: item["count"]
                            for item in d["submitStats"]["acSubmissionNum"]
                        }
                        return username, counts
                break
            except Exception as e:
                logger.debug(
                    f"Attempt {attempt + 1} private fetch failed for {username}: {e}"
                )
                if attempt == 0:
                    time.sleep(1)

        # Signal failure explicitly; zeros would overwrite real data downstream
        return username, None

    def fetch_solved_since_start(
        self, username: str, start_ts: int = TRAINING_START_TS
    ) -> int:
        """Fetches last 100 AC submissions and returns the count of unique questions solved after start_ts."""
        query = """
        query recentAcSubmissions($username: String!, $limit: Int) {
          recentAcSubmissionList(username: $username, limit: $limit) {
            titleSlug
            timestamp
          }
        }
        """
        try:
            resp = self.session.post(
                LEETCODE_GRAPHQL_URL,
                json={
                    "query": query,
                    "variables": {"username": username, "limit": 100},
                },
                timeout=20,
            )
            if resp.status_code == 200:
                submissions = (
                    resp.json().get("data", {}).get("recentAcSubmissionList", [])
                )
                if not submissions:
                    return 0

                unique_solved = {
                    sub["titleSlug"]
                    for sub in submissions
                    if int(sub["timestamp"]) >= start_ts
                }
                return len(unique_solved)
        except Exception as e:
            logger.error(f"  Lookback error for {username}: {e}")
        return 0

    def fetch_daily_unique_solved(
        self, username: str, start_ts: int, end_ts: int
    ) -> int:
        """Fetches last 100 AC submissions and returns the count of unique questions solved between start_ts and end_ts."""
        query = """
        query recentAcSubmissions($username: String!, $limit: Int) {
          recentAcSubmissionList(username: $username, limit: $limit) {
            titleSlug
            timestamp
          }
        }
        """
        try:
            resp = self.session.post(
                LEETCODE_GRAPHQL_URL,
                json={
                    "query": query,
                    "variables": {"username": username, "limit": 100},
                },
                timeout=20,
            )
            if resp.status_code == 200:
                submissions = (
                    resp.json().get("data", {}).get("recentAcSubmissionList", [])
                )
                if not submissions:
                    return 0

                unique_solved = {
                    sub["titleSlug"]
                    for sub in submissions
                    if start_ts <= int(sub["timestamp"]) < end_ts
                }
                return len(unique_solved)
        except Exception as e:
            logger.error(f"  Daily unique solved lookup error for {username}: {e}")
        return 0

    def fetch_daily_unique_solved_batch(
        self, usernames: List[str], start_ts: int, end_ts: int
    ) -> Dict[str, int]:
        """Fetches daily unique solved counts for a batch of usernames in a single request."""
        if not usernames:
            return {}

        results: Dict[str, int] = {u: 0 for u in usernames}

        # Build query parts using aliases
        query_parts = []
        variables = {}
        for i, username in enumerate(usernames):
            alias = f"user{i}"
            query_parts.append(
                f"{alias}: recentAcSubmissionList(username: $u{i}, limit: 100) {{ "
                f"  titleSlug "
                f"  timestamp "
                f"}}"
            )
            variables[f"u{i}"] = username

        full_query = (
            "query("
            + ", ".join([f"$u{i}: String!" for i in range(len(usernames))])
            + ") { "
            + " ".join(query_parts)
            + " }"
        )

        for attempt in range(3):
            try:
                response = self.session.post(
                    LEETCODE_GRAPHQL_URL,
                    json={"query": full_query, "variables": variables},
                    timeout=30,
                )
                if response.status_code != 200:
                    if attempt < 2:
                        time.sleep(2)
                        continue
                    
                    # Fallback to individual fetching if batch HTTP fails
                    logger.warning(
                        f"Batch lookback query failed (HTTP {response.status_code}). Falling back to individual lookups..."
                    )
                    for u in usernames:
                        results[u] = self.fetch_daily_unique_solved(u, start_ts, end_ts)
                    return results

                resp_data = response.json()
                data = resp_data.get("data", {})
                alias_to_user = {f"user{i}": u for i, u in enumerate(usernames)}

                for alias, submissions in data.items():
                    username = alias_to_user.get(alias)
                    if not username or submissions is None:
                        continue
                    
                    unique_solved = {
                        sub["titleSlug"]
                        for sub in submissions
                        if start_ts <= int(sub["timestamp"]) < end_ts
                    }
                    results[username] = len(unique_solved)
                
                break
            except Exception as e:
                if attempt < 2:
                    time.sleep(2)
                else:
                    logger.error(f"Batch lookback query exception: {e}. Falling back to individual...")
                    for u in usernames:
                        results[u] = self.fetch_daily_unique_solved(u, start_ts, end_ts)
                    return results

        return results

    def fetch_stats_batch(self, usernames: List[str]) -> Dict[str, LeetCodeStats]:
        """Fetches LeetCode statistics for a batch of usernames in a single GraphQL request."""
        if not usernames:
            return {}

        results: Dict[str, LeetCodeStats] = {}
        valid_usernames: List[str] = []

        # Pre-check against Blacklist and invalid placeholders
        for u in usernames:
            if u.lower() in BLACKLIST or u.lower().startswith("__invalid_id_"):
                results[u] = LeetCodeStats(error="INVALID")
            else:
                valid_usernames.append(u)
                results[u] = LeetCodeStats()

        if not valid_usernames:
            return results

        # Build query parts using aliases
        query_parts = []
        variables = {}
        for i, username in enumerate(valid_usernames):
            alias = f"user{i}"
            query_parts.append(
                f"{alias}: matchedUser(username: $u{i}) {{ "
                f"  submitStats {{ "
                f"    acSubmissionNum {{ difficulty count }} "
                f"  }} "
                f"  userCalendar {{ submissionCalendar }} "
                f"}}"
            )
            variables[f"u{i}"] = username

        full_query = (
            "query("
            + ", ".join([f"$u{i}: String!" for i in range(len(valid_usernames))])
            + ") { "
            + " ".join(query_parts)
            + " }"
        )

        private_users: List[str] = []

        # Retry mechanism for batch request
        for attempt in range(3):
            try:
                response = self.session.post(
                    LEETCODE_GRAPHQL_URL,
                    json={"query": full_query, "variables": variables},
                    timeout=35,
                )
                if response.status_code != 200:
                    if attempt < 2:
                        time.sleep(2)
                        continue

                    if len(valid_usernames) > 1:
                        logger.warning(
                            f"Batch of {len(valid_usernames)} failed (HTTP {response.status_code}). Falling back to individual fetching..."
                        )
                        fallback_results = {}
                        for u in valid_usernames:
                            fallback_results.update(self.fetch_stats_batch([u]))
                        return fallback_results

                    return {u: LeetCodeStats(error="FAILED") for u in valid_usernames}

                resp_data = response.json()
                data = resp_data.get("data", {})
                errors = resp_data.get("errors", [])
                alias_to_user = {f"user{i}": u for i, u in enumerate(valid_usernames)}

                # 1. Process Errors (Identify PRIVATE and INVALID)
                for err in errors:
                    path = err.get("path", [])
                    if not path:
                        continue

                    username = alias_to_user.get(path[0])
                    if not username:
                        continue

                    msg = err.get("message", "").lower()
                    if "does not exist" in msg:
                        results[username].error = "INVALID"
                    elif "no permission" in msg:
                        results[username].error = "PRIVATE"
                        private_users.append(username)

                # 2. Process Data (for successful non-null profiles)
                for alias, user_data in data.items():
                    username = alias_to_user.get(alias)
                    if not username or user_data is None:
                        continue

                    # Skip if already flagged as INVALID or PRIVATE
                    if results[username].error in ["INVALID", "PRIVATE"]:
                        continue

                    counts = {
                        item["difficulty"]: item["count"]
                        for item in user_data["submitStats"]["acSubmissionNum"]
                    }

                    calendar_str = user_data["userCalendar"]["submissionCalendar"]
                    calendar_json = json.loads(calendar_str)
                    last_sub = None
                    if calendar_json:
                        ts = [int(t) for t in calendar_json.keys()]
                        if ts:
                            last_sub = datetime.fromtimestamp(max(ts), tz=timezone.utc)

                    results[username].counts = counts
                    results[username].last_submission = last_sub

                # Successfully finished this batch request
                break

            except Exception as e:
                if attempt < 2:
                    logger.warning(
                        f"Batch attempt {attempt + 1} failed: {e}. Retrying..."
                    )
                    time.sleep(2)
                else:
                    logger.error(f"Batch error after 3 attempts: {e}")
                    if len(valid_usernames) > 1:
                        logger.warning(
                            f"Batch of {len(valid_usernames)} failed due to exception. Falling back to individual fetching..."
                        )
                        fallback_results = {}
                        for u in valid_usernames:
                            fallback_results.update(self.fetch_stats_batch([u]))
                        return fallback_results

                    return {u: LeetCodeStats(error="FAILED") for u in valid_usernames}

        # 3. Parallel Fetch Fallback for Private Users
        if private_users:
            with ThreadPoolExecutor(max_workers=len(private_users)) as executor:
                fallback_results = list(
                    executor.map(self.fetch_private_profile_counts, private_users)
                )
                for u, counts in fallback_results:
                    results[u].counts = counts
                    results[u].error = "PRIVATE_INACTIVE" if counts else "FAILED"

        return results
