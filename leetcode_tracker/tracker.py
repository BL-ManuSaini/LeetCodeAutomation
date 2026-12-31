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
    PROD_TAB_NAME,
    SCOPES,
    SERVICE_ACCOUNT_FILE,
    BATCH_SIZE,
    spreadsheets,
    SEMESTER_START_DATES,
    BASELINE_GRACE_HOURS,
    TRAINING_START_TS,
    ACTIVE_WINDOW_DAYS,
    ID_SYNC_PAIRS,
    WEEKLY_CYCLE_ANCHOR_TS,
    WEEKLY_CYCLE_ANCHORS,
)
from leetcode_tracker.models import LeetCodeStats, SheetLayout
from leetcode_tracker.client import LeetCodeClient
from leetcode_tracker.roster_sync import compute_roster_diff, _find_id_col
from leetcode_tracker import sheet_footer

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
        # Rows from the TOTAL row / STATUS block down are summary rows, never students
        footer_idx = sheet_footer.footer_start_index(vals)
        tasks = []
        for i, row in enumerate(vals[1:footer_idx]):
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
            self._write_summary(ws, vals)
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
        # Before the semester start nothing counts: no Week N writes (counts stay as baseline)
        before_start = now_ist.timestamp() < start_ts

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

            # Baseline only: a blank Count cell has no prior total to diff against, and
            # before the start nothing counts. A written "0" is a real baseline, so a
            # student's first-ever solve is counted.
            is_initial_setup = (
                raw_count_in_sheet.strip() == ""
                or now_ist.timestamp() < start_ts + BASELINE_GRACE_HOURS * 3600
            )
            if is_initial_setup or not has_counts:
                new_problems_solved = 0
            else:
                new_problems_solved = max(0, final_total - current_count_val)

            raw_sem_status = (
                student_row[layout.semester_status_col - 1].strip()
                if layout.semester_status_col and len(student_row) >= layout.semester_status_col
                else ""
            )
            started = self.has_started_semester(
                layout, student_row, raw_sem_status, new_problems_solved,
                is_initial_setup, before_start=before_start,
            )

            if stats.error == "INVALID":
                status = sem_status = "INVALID"
            elif not started:
                # No problem counted in the week columns yet: both columns NOT_STARTED
                status = sem_status = "NOT_STARTED"
            else:
                status = self.determine_student_status(
                    stats, active_window_start, current_count_val
                )
                sem_status = "ACTIVE"

            # Count is only queued when we actually have a fresh total to write (see
            # has_counts above) — otherwise leave the existing cell untouched, same as
            # the FAILED "Data retained" path.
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
            if layout.semester_status_col:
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
            if not before_start and not is_initial_setup and stats.error != "INVALID" and stats.counts is not None:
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
            self.apply_plain_count_format(ws, layout, last_row=len(vals))
            logger.info(f"    {ws.title} updated in {time.time() - ws_start:.2f}s")

        self._write_summary(ws, vals)

    @staticmethod
    def _write_summary(ws, vals: List[List[str]]) -> None:
        """Overall/TOTAL/footer cells; a failure is logged and never aborts the sync."""
        try:
            sheet_footer.apply_summary(ws, vals)
        except Exception as e:
            logger.error(f"    Could not update Overall/TOTAL/footer cells on '{ws.title}': {e}")

    def sync_leetcode_ids(self) -> None:
        """Syncs Leetcode IDs from Production Sheets to Test Sheets using Roll No as the key."""
        logger.info("Synchronizing LeetCode IDs from Production to Test sheets...")
        for pair in ID_SYNC_PAIRS:
            try:
                if len(pair) == 4:
                    prod_id, prod_ws_title, test_id, test_ws_title = pair
                else:
                    prod_id, test_id = pair
                    prod_ws_title, test_ws_title = PROD_TAB_NAME, PROD_TAB_NAME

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
                for row in prod_vals[1 : sheet_footer.footer_start_index(prod_vals)]:
                    if len(row) > max(p_roll_idx, p_id_idx):
                        roll = row[p_roll_idx].strip()
                        lc_id = row[p_id_idx].strip()
                        if roll and lc_id:
                            id_map[roll] = lc_id

                # Queue updates for the Test Sheet
                updates = []
                for idx, row in enumerate(test_vals[1 : sheet_footer.footer_start_index(test_vals)]):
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
        """0-indexed first non-student row (TOTAL row or STATUS block), or len(vals) if absent."""
        return sheet_footer.footer_start_index(vals)

    @staticmethod
    def _find_last_student_row(vals: List[List[str]], header: List[str], footer_idx: int) -> int:
        """1-indexed sheet row of the last student row before the footer (1 if none)."""
        return sheet_footer.last_student_row(vals, header, footer_idx)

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
                    prod_ws_title, test_ws_title = PROD_TAB_NAME, PROD_TAB_NAME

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

                diff = compute_roster_diff(
                    prod_vals[1 : self._footer_row_index(prod_vals)], prod_header, test_body, test_header)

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
    def plain_count_format_requests(sheet_id: int, layout: SheetLayout, last_row: int) -> List[dict]:
        """repeatCell requests giving count columns black, non-underlined text (rows 2..last_row).

        Sheets often carry link styling (blue, underlined) into these columns; numbers should
        read as plain text. Contiguous columns are merged into a single range.
        """
        if last_row < 2:
            return []
        black = {"red": 0, "green": 0, "blue": 0}
        count_cols = [
            layout.easy_col, layout.med_col, layout.hard_col, layout.count_col,
            layout.revisited_col, *layout.week_cols.values(),
        ]
        plain = {"foregroundColor": black, "foregroundColorStyle": {"rgbColor": black}, "underline": False}
        f = "userEnteredFormat.textFormat."
        count_fields = f"{f}foregroundColor,{f}foregroundColorStyle,{f}underline"
        # Status columns keep their own colours; only the underline is removed
        status_cols = [layout.status_col, layout.semester_status_col]
        return [
            GoogleSheetsTracker._repeat_cell(sheet_id, last_row, first, last, fmt, fields)
            for cols, fmt, fields in (
                (count_cols, plain, count_fields),
                (status_cols, {"underline": False}, f"{f}underline"),
            )
            for first, last in GoogleSheetsTracker._column_spans(cols)
        ]

    @staticmethod
    def _column_spans(cols) -> List[List[int]]:
        """Merge 1-based column numbers (None ignored) into contiguous [first, last] spans."""
        spans: List[List[int]] = []
        for c in sorted(c for c in cols if c):
            if spans and c == spans[-1][1] + 1:
                spans[-1][1] = c
            else:
                spans.append([c, c])
        return spans

    @staticmethod
    def _repeat_cell(sheet_id: int, last_row: int, first: int, last: int, text_format: dict, fields: str) -> dict:
        return {
            "repeatCell": {
                "range": {
                    "sheetId": sheet_id, "startRowIndex": 1, "endRowIndex": last_row,
                    "startColumnIndex": first - 1, "endColumnIndex": last,
                },
                "cell": {"userEnteredFormat": {"textFormat": text_format}},
                "fields": fields,
            }
        }

    def apply_plain_count_format(self, ws, layout: SheetLayout, last_row: int) -> None:
        """Best effort: a formatting failure must not fail the data sync."""
        requests = self.plain_count_format_requests(ws.id, layout, last_row)
        if not requests:
            return
        try:
            ws.spreadsheet.batch_update({"requests": requests})
        except Exception as e:
            logger.warning(f"    Could not reset count column formatting on '{ws.title}': {e}")

    @staticmethod
    def has_started_semester(
        layout: SheetLayout,
        student_row: List[str],
        raw_sem_status: str,
        new_problems_solved: int,
        is_initial_setup: bool,
        before_start: bool,
    ) -> bool:
        """True once a student has at least one problem counted since the semester start.

        Latches via a prior Semester Status of ACTIVE. Never true before the start or on a
        baseline run, where no problem has been counted into the week columns yet.
        """
        if before_start:
            return False
        if raw_sem_status == "ACTIVE":
            return True
        if is_initial_setup:
            return False
        counted = new_problems_solved
        for col_idx in layout.week_cols.values():
            if len(student_row) >= col_idx:
                val_str = str(student_row[col_idx - 1]).strip()
                if val_str.isdigit():
                    counted += int(val_str)
        return counted > 0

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
