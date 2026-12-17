import json
import logging
import os
import time
from datetime import datetime, timedelta, timezone
from typing import List, Optional, Tuple
from concurrent.futures import ThreadPoolExecutor

from google.oauth2.service_account import Credentials
import gspread

from leetcode_tracker.config import (
    SCOPES,
    SERVICE_ACCOUNT_FILE,
    BATCH_SIZE,
    spreadsheets,
    SEMESTER_START_DATES,
    TRAINING_START_TS,
    ACTIVE_WINDOW_DAYS,
    ID_SYNC_PAIRS,
    WEEKLY_CYCLE_ANCHOR_TS,
    WEEKLY_CYCLE_ANCHORS,
)
from leetcode_tracker.models import LeetCodeStats, SheetLayout
from leetcode_tracker.client import LeetCodeClient
from leetcode_tracker.roster_sync import compute_roster_diff, _find_id_col

logger = logging.getLogger(__name__)


class GoogleSheetsTracker:
    """Manages connection to Google Sheets and performs student status synchronizations."""

    def __init__(self) -> None:
        self.client: Optional[gspread.Client] = None
        self.ist_tz = timezone(timedelta(hours=5, minutes=30))

    def authenticate(self) -> None:
        """Authenticate with Google APIs using service account key or environment credentials."""
        if "GOOGLE_CREDENTIALS" in os.environ:
            creds = Credentials.from_service_account_info(
                json.loads(os.environ["GOOGLE_CREDENTIALS"]), scopes=SCOPES
            )
        else:
            creds = Credentials.from_service_account_file(
                SERVICE_ACCOUNT_FILE, scopes=SCOPES
            )
        self.client = gspread.authorize(creds)

    def determine_student_status(
        self,
        stats: LeetCodeStats,
        active_window_start: datetime,
        current_count: int,
    ) -> str:
        """Determine a student's active tracking status based on rolling window."""
        if stats.error == "INVALID":
            return "INVALID"

        final_total = stats.counts.get("All", 0) if stats.counts else 0

        if stats.error == "PRIVATE_INACTIVE":
            if final_total > current_count:
                return "ACTIVE"
            return "INACTIVE"

        if stats.error == "FAILED" or stats.counts is None:
            return "INACTIVE"

        if stats.last_submission:
            last_ist = stats.last_submission.astimezone(self.ist_tz)
            if last_ist >= active_window_start:
                return "ACTIVE"

        return "INACTIVE"

    def process_sheet(
        self, ws: gspread.Worksheet, leetcode_client: LeetCodeClient, ss_id: str
    ) -> None:
        """Fetch stats and perform batch update for all student rows in a worksheet."""
        ws_start = time.time()
        logger.info(f"  Processing: {ws.title}")

        vals = ws.get_all_values()
        if len(vals) <= 1:
            logger.info("    Worksheet is empty or contains headers only.")
            return

        headers = [h.strip() for h in vals[0]]
        layout = SheetLayout.detect(headers)
        if not layout.is_valid():
            logger.warning(
                f"    Skipping '{ws.title}': Required headers ('Full Name/Name', "
                f"'Leetcode Id/ID', 'Status', 'Count') not found."
            )
            return

        # Build list of tasks for rows containing LeetCode IDs
        tasks = []
        for i, row in enumerate(vals[1:]):
            row_idx = i + 2  # 1-indexed, skipping headers
            raw_id = row[layout.id_col - 1] if len(row) >= layout.id_col else ""
            username = leetcode_client.get_username(raw_id)
            if username:
                tasks.append({"u": username, "r": row_idx, "data": row})
            elif raw_id.strip():
                tasks.append(
                    {"u": f"__INVALID_ID_{row_idx}__", "r": row_idx, "data": row}
                )

        if not tasks:
            logger.info("    No student tasks containing LeetCode IDs found.")
            return

        # Active window calculation (00:00:00 IST ACTIVE_WINDOW_DAYS ago) for ACTIVE status
        now_ist = datetime.now(self.ist_tz)
        active_window_start = (now_ist - timedelta(days=ACTIVE_WINDOW_DAYS)).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        active_window_end = active_window_start + timedelta(days=ACTIVE_WINDOW_DAYS)
        
        # Daily lookback window (for Revisited running total, always exactly yesterday)
        yesterday_start = (now_ist - timedelta(days=1)).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        yesterday_end = yesterday_start + timedelta(days=1)
        yesterday_start_ts = int(yesterday_start.timestamp())
        yesterday_end_ts = int(yesterday_end.timestamp())

        start_ts, anchor_ts = self.detect_semester_anchor(ws)

        elapsed_seconds = now_ist.timestamp() - anchor_ts
        current_week = int(elapsed_seconds / (7 * 24 * 3600)) + 1
        if current_week < 1:
            current_week = 1

        updates = []

        # Split tasks into batches of BATCH_SIZE for parallel processing
        batches = [tasks[i : i + BATCH_SIZE] for i in range(0, len(tasks), BATCH_SIZE)]
        logger.info(
            f"    Fetching LeetCode stats for {len(tasks)} students in {len(batches)} parallel batches..."
        )

        # 1. Fetch overall stats in parallel
        all_stats = {}
        with ThreadPoolExecutor(max_workers=min(10, len(batches))) as executor:
            futures = {
                executor.submit(
                    leetcode_client.fetch_stats_batch, [t["u"] for t in batch]
                ): batch
                for batch in batches
            }
            for future in futures:
                try:
                    res = future.result()
                    all_stats.update(res)
                except Exception as e:
                    logger.error(f"Error fetching stats batch: {e}")

        # 2. Identify active public users for lookback query
        active_users = []
        if layout.revisited_col:
            for t in tasks:
                stats = all_stats.get(t["u"], LeetCodeStats(error="FAILED"))
                if (
                    stats.error != "FAILED"
                    and stats.error != "INVALID"
                    and stats.error != "PRIVATE_INACTIVE"
                    and stats.counts is not None
                ):
                    if (
                        stats.last_submission
                        and stats.last_submission >= active_window_start
                    ):
                        active_users.append(t["u"])

        # 3. Fetch daily unique solved counts in parallel batches
        all_revisited_counts = {}
        if active_users:
            active_batches = [
                active_users[i : i + BATCH_SIZE]
                for i in range(0, len(active_users), BATCH_SIZE)
            ]
            logger.info(
                f"    Fetching lookback submissions for {len(active_users)} active students in {len(active_batches)} parallel batches..."
            )
            with ThreadPoolExecutor(
                max_workers=min(10, len(active_batches))
            ) as executor:
                futures = {
                    executor.submit(
                        leetcode_client.fetch_daily_unique_solved_batch,
                        active_batch,
                        yesterday_start_ts,
                        yesterday_end_ts,
                    ): active_batch
                    for active_batch in active_batches
                }
                for future in futures:
                    try:
                        res = future.result()
                        all_revisited_counts.update(res)
                    except Exception as e:
                        logger.error(f"Error fetching lookback batch: {e}")

        # 4. Process all tasks sequentially and queue updates
        for t in tasks:
            stats = all_stats.get(t["u"], LeetCodeStats(error="FAILED"))

            # Skip student if fetch failed entirely to protect data
            if stats.error == "FAILED":
                logger.warning(
                    f"      Skipping {t['u']} due to persistent API failure. Data retained."
                )
                continue

            # stats.counts is None whenever the API gave us no real data for this
            # student this run (currently only "INVALID" reaches here with that
            # shape, since "FAILED" already `continue`d above). Count/Easy/Medium/
            # Hard must never be overwritten with a zeroed total in that case, or a
            # previously-valid student who later breaks (renamed/blacklisted ID,
            # a bad edit on the human-edited Production sheet) loses their entire
            # accumulated history the moment their Status flips to INVALID.
            has_counts = stats.counts is not None
            all_counts = stats.counts if stats.counts else {}
            final_total = all_counts.get("All", 0)

            # Get the count currently in the spreadsheet for comparison
            student_row = t["data"]
            raw_count_in_sheet = (
                student_row[layout.count_col - 1]
                if len(student_row) >= layout.count_col
                else "0"
            )
            current_count_val = (
                int(raw_count_in_sheet) if raw_count_in_sheet.strip().isdigit() else 0
            )

            is_initial_setup = (
                raw_count_in_sheet.strip() in ("", "0")
                or current_count_val == 0
                or now_ist.timestamp() < start_ts
            )
            if is_initial_setup or not has_counts:
                new_problems_solved = 0
            else:
                new_problems_solved = max(0, final_total - current_count_val)

            status = self.determine_student_status(
                stats, active_window_start, current_count_val
            )

            # Queue Status update; Count is only queued when we actually have a
            # fresh total to write (see has_counts above) — otherwise leave the
            # existing cell untouched, same as the FAILED "Data retained" path.
            if has_counts:
                updates.append(
                    {
                        "range": gspread.utils.rowcol_to_a1(t["r"], layout.count_col),
                        "values": [[final_total]],
                    }
                )
            updates.append(
                {
                    "range": gspread.utils.rowcol_to_a1(t["r"], layout.status_col),
                    "values": [[status]],
                }
            )

            # Queue Semester Status update if column exists
            if layout.semester_status_col:
                raw_sem_status = (
                    student_row[layout.semester_status_col - 1].strip()
                    if len(student_row) >= layout.semester_status_col
                    else ""
                )
                if stats.error == "INVALID":
                    sem_status = "INVALID"
                elif now_ist.timestamp() < start_ts:
                    # Semester not begun: pre-term activity must not latch ACTIVE
                    sem_status = "NOT_STARTED"
                elif raw_sem_status == "ACTIVE" or (
                    status == "ACTIVE"
                    and self._submitted_since(stats, start_ts)
                ):
                    # Latch: once ACTIVE stays ACTIVE. Weekly ACTIVE only counts when the
                    # submission falls on/after the start (its 7-day window can reach before it).
                    sem_status = "ACTIVE"
                elif is_initial_setup:
                    sem_status = "NOT_STARTED"
                else:
                    prior_weeks_solved = 0
                    for col_idx in layout.week_cols.values():
                        if len(student_row) >= col_idx:
                            val_str = str(student_row[col_idx - 1]).strip()
                            if val_str.isdigit():
                                prior_weeks_solved += int(val_str)
                    total_sem_solved = prior_weeks_solved + new_problems_solved
                    sem_status = "ACTIVE" if total_sem_solved > 0 else "NOT_STARTED"
                updates.append(
                    {
                        "range": gspread.utils.rowcol_to_a1(t["r"], layout.semester_status_col),
                        "values": [[sem_status]],
                    }
                )

            # Queue difficulty breakdowns if columns exist and we have real data
            if has_counts:
                if layout.easy_col:
                    updates.append(
                        {
                            "range": gspread.utils.rowcol_to_a1(t["r"], layout.easy_col),
                            "values": [[all_counts.get("Easy", 0)]],
                        }
                    )
                if layout.med_col:
                    updates.append(
                        {
                            "range": gspread.utils.rowcol_to_a1(t["r"], layout.med_col),
                            "values": [[all_counts.get("Medium", 0)]],
                        }
                    )
                if layout.hard_col:
                    updates.append(
                        {
                            "range": gspread.utils.rowcol_to_a1(t["r"], layout.hard_col),
                            "values": [[all_counts.get("Hard", 0)]],
                        }
                    )

            # Queue Revisited Problems daily accumulation if column exists
            if not is_initial_setup and has_counts and layout.revisited_col:
                daily_unique_solved = all_revisited_counts.get(t["u"], 0)
                revisited_today = max(0, daily_unique_solved - new_problems_solved)

                student_row = t["data"]
                raw_revisited = (
                    student_row[layout.revisited_col - 1]
                    if len(student_row) >= layout.revisited_col
                    else "0"
                )
                current_revisited = (
                    int(raw_revisited) if raw_revisited.strip().isdigit() else 0
                )
                new_revisited = current_revisited + revisited_today
                updates.append(
                    {
                        "range": gspread.utils.rowcol_to_a1(
                            t["r"], layout.revisited_col
                        ),
                        "values": [[new_revisited]],
                    }
                )

            # Queue incremental weekly progress update
            if not is_initial_setup and stats.error != "INVALID" and stats.counts is not None:
                current_week_col = layout.week_cols.get(current_week)
                if current_week_col:
                    student_row = t["data"]
                    raw_week_val = (
                        student_row[current_week_col - 1]
                        if len(student_row) >= current_week_col
                        else "0"
                    )
                    current_week_val = (
                        int(raw_week_val)
                        if raw_week_val and raw_week_val.strip().replace("-", "").isdigit()
                        else 0
                    )
                    new_week_val = current_week_val + new_problems_solved
                    updates.append(
                        {
                            "range": gspread.utils.rowcol_to_a1(
                                t["r"], current_week_col
                            ),
                            "values": [[new_week_val]],
                        }
                    )

        if updates:
            ws.batch_update(updates)
            logger.info(f"    {ws.title} updated in {time.time() - ws_start:.2f}s")

    def sync_leetcode_ids(self) -> None:
        """Syncs Leetcode IDs from Production Sheets to Test Sheets using Roll No as the key."""
        logger.info("Synchronizing LeetCode IDs from Production to Test sheets...")
        for pair in ID_SYNC_PAIRS:
            try:
                if len(pair) == 4:
                    prod_id, prod_ws_title, test_id, test_ws_title = pair
                else:
                    prod_id, test_id = pair
                    prod_ws_title, test_ws_title = "LeetCodeTracker", "LeetCodeTracker"

                prod_ss = self.client.open_by_key(prod_id)
                test_ss = self.client.open_by_key(test_id)
                logger.info(f"  Syncing pair: '{prod_ss.title}' ({prod_ws_title}) -> '{test_ss.title}' ({test_ws_title})...")

                prod_ws = self.resolve_worksheet(prod_ss, prod_ws_title)
                test_ws = test_ss.worksheet(test_ws_title)

                prod_vals = prod_ws.get_all_values()
                test_vals = test_ws.get_all_values()

                if not prod_vals or not test_vals:
                    logger.warning("Could not fetch values from Production or Test sheet.")
                    continue

                prod_headers = [h.strip() for h in prod_vals[0]]
                test_headers = [h.strip() for h in test_vals[0]]

                # Find Roll No and Leetcode ID columns
                possible_id_headers = ["Leetcode ID", "Leetcode Id", "LeetCode ID", "LeetCode Id"]
                try:
                    p_roll_idx = prod_headers.index("Roll No")
                    p_id_idx = next(i for i, h in enumerate(prod_headers) if h in possible_id_headers)
                except (ValueError, StopIteration):
                    logger.error(
                        f"Production sheet '{prod_ss.title}' missing 'Roll No' or 'LeetCode ID' headers."
                    )
                    continue

                try:
                    t_roll_idx = test_headers.index("Roll No")
                    t_id_idx = next(i for i, h in enumerate(test_headers) if h in possible_id_headers)
                except (ValueError, StopIteration):
                    logger.error(f"Test sheet '{test_ss.title}' missing 'Roll No' or 'LeetCode ID' headers.")
                    continue

                # Build map of Roll No -> Leetcode ID from Production Sheet
                id_map = {}
                for row in prod_vals[1:]:
                    if len(row) > max(p_roll_idx, p_id_idx):
                        roll = row[p_roll_idx].strip()
                        lc_id = row[p_id_idx].strip()
                        if roll and lc_id:
                            id_map[roll] = lc_id

                # Queue updates for the Test Sheet
                updates = []
                for idx, row in enumerate(test_vals[1:]):
                    row_num = idx + 2
                    if len(row) > t_roll_idx:
                        roll = row[t_roll_idx].strip()
                        current_id = row[t_id_idx].strip() if len(row) > t_id_idx else ""
                        if roll in id_map and id_map[roll] != current_id:
                            updates.append(
                                {
                                    "range": gspread.utils.rowcol_to_a1(
                                        row_num, t_id_idx + 1
                                    ),
                                    "values": [[id_map[roll]]],
                                }
                            )

                if updates:
                    logger.info(f"    Syncing {len(updates)} LeetCode IDs to the Test sheet '{test_ss.title}'...")
                    test_ws.batch_update(updates)
                    logger.info("    LeetCode IDs synchronized successfully.")
                else:
                    logger.info(f"    LeetCode IDs in '{test_ss.title}' are already in sync.")

            except Exception as e:
                logger.error(f"Error synchronizing LeetCode IDs for pair ({prod_id}, {test_id}): {e}")

    @staticmethod
    def _footer_row_index(vals: List[List[str]]) -> int:
        """0-indexed position of the trailing STATUS/COUNT summary block, or len(vals) if absent."""
        for i, row in enumerate(vals):
            if row and row[0].strip() == "STATUS":
                return i
        return len(vals)

    @staticmethod
    def _find_last_student_row(vals: List[List[str]], header: List[str], footer_idx: int) -> int:
        """1-indexed sheet row of the last row with both a Roll No and a Name, before the footer.

        Falls back to the header row (1) if the sheet has no student rows yet, so a
        first-ever sync still has a valid insertion point.
        """
        roll_i = header.index("Roll No") if "Roll No" in header else None
        name_i = header.index("Name") if "Name" in header else None
        if roll_i is None or name_i is None:
            return footer_idx  # can't identify student rows reliably; insert right before the footer
        last_idx = None
        for i in range(1, footer_idx):
            if len(vals[i]) > max(roll_i, name_i) and vals[i][roll_i].strip() and vals[i][name_i].strip():
                last_idx = i
        return (last_idx + 1) if last_idx is not None else 1

    @staticmethod
    def _resequence_sr_no(ws) -> None:
        """Renumber the Sr No column 1..N over the current student rows.

        Handles both styles found in these sheets: a live ``=SEQUENCE(n)`` array
        formula (just updates n) or plain static numbers (rewrites the whole range).
        """
        vals = ws.get_all_values()
        if not vals:
            return
        header = [h.strip() for h in vals[0]]
        if "Sr No" not in header or "Roll No" not in header or "Name" not in header:
            return
        sr_col = header.index("Sr No")
        footer_idx = GoogleSheetsTracker._footer_row_index(vals)
        last_row = GoogleSheetsTracker._find_last_student_row(vals, header, footer_idx)
        if last_row <= 1:
            return
        n = last_row - 1
        anchor_a1 = gspread.utils.rowcol_to_a1(2, sr_col + 1)
        current_formula = ws.get(anchor_a1, value_render_option="FORMULA")
        current = current_formula[0][0] if current_formula and current_formula[0] else ""
        if current.strip().upper().startswith("=SEQUENCE("):
            ws.update([[f"=SEQUENCE({n})"]], anchor_a1, value_input_option="USER_ENTERED")
        else:
            end_a1 = gspread.utils.rowcol_to_a1(last_row, sr_col + 1)
            ws.update([[k] for k in range(1, n + 1)], f"{anchor_a1}:{end_a1}", value_input_option="USER_ENTERED")

    def sync_student_roster(self) -> None:
        """Full CRUD sync of student roster info from Production to Test sheets, keyed by Roll No.

        Beyond the plain LeetCode ID copy (``sync_leetcode_ids``), this also:
        - Updates Name/Section 2026/LeetCode ID for rows already matched by Roll No.
        - Detects a typo'd Roll No in Test (matched to a missing Production student by
          exact Name) and corrects it in place, preserving that row's existing stats -
          rather than deleting and recreating a blank row.
        - Inserts new rows for Production students missing from Test, using
          ``insertDimension`` with ``inheritFromBefore`` so the new row lands directly
          in the table (not below the footer) and inherits correct formatting.
        - Never deletes rows. Test rows with no Production match at all (after rename
          detection) are only logged for manual review.
        """
        self.sync_leetcode_ids()
        logger.info("Synchronizing full student roster (create/update/rename) from Production to Test sheets...")
        for pair in ID_SYNC_PAIRS:
            prod_id = test_id = None
            try:
                if len(pair) == 4:
                    prod_id, prod_ws_title, test_id, test_ws_title = pair
                else:
                    prod_id, test_id = pair
                    prod_ws_title, test_ws_title = "LeetCodeTracker", "LeetCodeTracker"

                prod_ss = self.client.open_by_key(prod_id)
                test_ss = self.client.open_by_key(test_id)
                prod_ws = self.resolve_worksheet(prod_ss, prod_ws_title)
                test_ws = test_ss.worksheet(test_ws_title)

                prod_vals = prod_ws.get_all_values()
                test_vals = test_ws.get_all_values()
                if not prod_vals or not test_vals:
                    logger.warning("Could not fetch values from Production or Test sheet.")
                    continue

                prod_header = [h.strip() for h in prod_vals[0]]
                test_header = [h.strip() for h in test_vals[0]]
                if "Roll No" not in prod_header or "Roll No" not in test_header:
                    logger.error(f"Missing 'Roll No' header while syncing roster for '{test_ss.title}'.")
                    continue

                footer_idx = self._footer_row_index(test_vals)
                test_body = test_vals[1:footer_idx]

                diff = compute_roster_diff(prod_vals[1:], prod_header, test_body, test_header)

                value_updates = []
                for u in diff.field_updates:
                    col_idx = test_header.index(u.column) if u.column in test_header else _find_id_col(test_header)
                    value_updates.append(
                        {"range": gspread.utils.rowcol_to_a1(u.row, col_idx + 1), "values": [[u.value]]}
                    )
                for r in diff.renames:
                    roll_col = test_header.index("Roll No")
                    value_updates.append(
                        {"range": gspread.utils.rowcol_to_a1(r.row, roll_col + 1), "values": [[r.new_roll]]}
                    )

                if value_updates:
                    test_ws.batch_update(value_updates)
                    logger.info(
                        f"    Applied {len(diff.field_updates)} field update(s) and "
                        f"{len(diff.renames)} Roll No correction(s) in '{test_ss.title}' ({test_ws_title})."
                    )

                if diff.creates:
                    last_student_row = self._find_last_student_row(test_vals, test_header, footer_idx)
                    test_ws.spreadsheet.batch_update({
                        "requests": [{
                            "insertDimension": {
                                "range": {
                                    "sheetId": test_ws.id,
                                    "dimension": "ROWS",
                                    "startIndex": last_student_row,
                                    "endIndex": last_student_row + len(diff.creates),
                                },
                                "inheritFromBefore": last_student_row > 1,
                            }
                        }]
                    })

                    roll_col = test_header.index("Roll No")
                    name_col = test_header.index("Name") if "Name" in test_header else None
                    sec_col = test_header.index("Section 2026") if "Section 2026" in test_header else None
                    id_col = _find_id_col(test_header)

                    new_rows_values = []
                    for c in diff.creates:
                        row = [""] * len(test_header)
                        row[roll_col] = c.roll_no
                        if name_col is not None:
                            row[name_col] = c.name
                        if sec_col is not None:
                            row[sec_col] = c.section
                        if id_col is not None:
                            row[id_col] = c.leetcode_id
                        new_rows_values.append(row)

                    start_row = last_student_row + 1
                    end_row = start_row + len(diff.creates) - 1
                    end_a1 = gspread.utils.rowcol_to_a1(end_row, len(test_header))
                    test_ws.update(
                        new_rows_values,
                        f"A{start_row}:{end_a1}",
                        value_input_option="USER_ENTERED",
                    )
                    logger.info(f"    Added {len(diff.creates)} new student row(s) to '{test_ss.title}' ({test_ws_title}).")
                    self._resequence_sr_no(test_ws)

                if diff.orphans:
                    logger.warning(
                        f"    {len(diff.orphans)} student(s) in '{test_ss.title}' ({test_ws_title}) "
                        f"have no matching Roll No in Production (flagged, NOT deleted):"
                    )
                    for o in diff.orphans:
                        logger.warning(f"      row {o.row}: Roll No={o.roll_no!r} Name={o.name!r}")

            except Exception as e:
                logger.error(f"Error syncing student roster for pair ({prod_id}, {test_id}): {e}")

    @staticmethod
    def _submitted_since(stats: LeetCodeStats, start_ts: int) -> bool:
        """True when the latest accepted submission is on or after start_ts.

        Private profiles expose no timestamp; their weekly ACTIVE comes from a count
        increase since the last run, which the semester total already captures.
        """
        if stats.last_submission is None:
            return False
        return stats.last_submission.timestamp() >= start_ts

    @staticmethod
    def resolve_worksheet(ss, title: str):
        """Return the tab named `title`, else the first tab whose row 1 is a valid tracker header."""
        try:
            return ss.worksheet(title)
        except gspread.exceptions.WorksheetNotFound:
            for ws in ss.worksheets():
                if SheetLayout.detect(ws.row_values(1)).is_valid():
                    logger.info(f"  Tab '{title}' not found in '{getattr(ss, 'title', '')}'; using '{ws.title}'.")
                    return ws
            raise

    @staticmethod
    def detect_semester_anchor(ws) -> Tuple[int, int]:
        """Returns (start_ts, anchor_ts) based on worksheet title and spreadsheet title."""
        ws_clean = getattr(ws, "title", "").lower().replace(" ", "").replace("_", "").replace("-", "")
        try:
            ss_clean = ws.spreadsheet.title.lower().replace(" ", "").replace("_", "").replace("-", "")
        except AttributeError:
            ss_clean = ""

        # Priority 1: Worksheet Title, Priority 2: Spreadsheet Title
        for cleaned in (ws_clean, ss_clean):
            if "6th" in cleaned or "3rdyear" in cleaned:
                return (SEMESTER_START_DATES["6th Semester"], WEEKLY_CYCLE_ANCHORS["6th Semester"])
            if "4th" in cleaned or "2ndyear" in cleaned:
                return (SEMESTER_START_DATES["4th Semester"], WEEKLY_CYCLE_ANCHORS["4th Semester"])

        # Default fallback
        return (TRAINING_START_TS, WEEKLY_CYCLE_ANCHOR_TS)

    def run_sync(
        self,
        leetcode_client: LeetCodeClient,
        spreadsheets_list: Optional[List[str]] = None,
    ) -> None:
        """Connect to configured spreadsheets and run the student status update sync."""
        self.authenticate()
        self.sync_student_roster()
        total_start = time.time()

        target_spreadsheets = (
            spreadsheets_list if spreadsheets_list is not None else spreadsheets
        )
        for ss_key in target_spreadsheets:
            try:
                ss = self.client.open_by_key(ss_key)
                logger.info(f"Opening Spreadsheet: '{ss.title}' (ID: {ss_key})...")
                # Sync all worksheets with a valid LeetCode Tracker header layout
                worksheets = [
                    ws
                    for ws in ss.worksheets()
                    if SheetLayout.detect(ws.row_values(1)).is_valid()
                ]

                for ws in worksheets:
                    self.process_sheet(ws, leetcode_client, ss_key)

            except Exception as e:
                logger.error(f"Failed to process spreadsheet ID '{ss_key}': {e}")

        logger.info(f"Total Time: {time.time() - total_start:.2f}s")
