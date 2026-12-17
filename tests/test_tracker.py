import pytest
from unittest.mock import MagicMock, patch, call
from datetime import datetime, timezone, timedelta

import gspread
from leetcode_tracker.models import LeetCodeStats, SheetLayout
from leetcode_tracker import config
from leetcode_tracker.tracker import GoogleSheetsTracker
from leetcode_tracker.client import LeetCodeClient


def test_sheet_layout_detect_and_validation():
    """Test header layout detection and is_valid logic."""
    # Complete header set
    headers1 = ["Name", "Leetcode ID", "Weekly Activity Status", "Semester Status", "Count", "Easy", "Medium", "Hard", "Baseline", "Week 1", "W2"]
    layout1 = SheetLayout.detect(headers1)
    assert layout1.is_valid() is True
    assert layout1.name_col == 1
    assert layout1.id_col == 2
    assert layout1.status_col == 3
    assert layout1.semester_status_col == 4
    assert layout1.count_col == 5
    assert layout1.easy_col == 6
    assert layout1.med_col == 7
    assert layout1.hard_col == 8
    assert layout1.week_cols == {1: 10, 2: 11}

    # Minimum required header set
    headers2 = ["Status", "Leetcode Id", "Count", "Full Name"]
    layout2 = SheetLayout.detect(headers2)
    assert layout2.is_valid() is True
    assert layout2.name_col == 4
    assert layout2.id_col == 2
    assert layout2.status_col == 1
    assert layout2.count_col == 3
    assert layout2.easy_col is None

    # Missing mandatory header
    headers3 = ["Name", "Leetcode ID", "Status"] # Missing 'Count'
    layout3 = SheetLayout.detect(headers3)
    assert layout3.is_valid() is False


def test_determine_student_status():
    """Test status determination rules under various profile scenarios."""
    tracker = GoogleSheetsTracker()
    active_window_start = datetime.now(timezone.utc) - timedelta(days=7)
    
    # 1. Invalid username
    stats_invalid = LeetCodeStats(error="INVALID")
    assert tracker.determine_student_status(stats_invalid, active_window_start, 0) == "INVALID"
    
    # 2. Private Profile Active (total count increased since last run)
    stats_private = LeetCodeStats(counts={"All": 25}, error="PRIVATE_INACTIVE")
    assert tracker.determine_student_status(stats_private, active_window_start, 20) == "ACTIVE"
    
    # 3. Private Profile Inactive (total count did not increase)
    assert tracker.determine_student_status(stats_private, active_window_start, 25) == "INACTIVE"
    
    # 4. Failed API call
    stats_failed = LeetCodeStats(error="FAILED")
    assert tracker.determine_student_status(stats_failed, active_window_start, 0) == "INACTIVE"
    
    # 5. Active public user (submission inside active window)
    recent_time = datetime.now(timezone.utc) - timedelta(days=2)
    stats_active = LeetCodeStats(counts={"All": 50}, last_submission=recent_time)
    assert tracker.determine_student_status(stats_active, active_window_start, 45) == "ACTIVE"
    
    # 6. Inactive public user (last submission was 8 days ago)
    old_time = datetime.now(timezone.utc) - timedelta(days=8)
    stats_inactive = LeetCodeStats(counts={"All": 50}, last_submission=old_time)
    assert tracker.determine_student_status(stats_inactive, active_window_start, 45) == "INACTIVE"


@patch("leetcode_tracker.tracker.GoogleSheetsTracker.authenticate")
@patch("leetcode_tracker.tracker.time.time")
def test_run_sync_sheets(mock_time, mock_auth):
    """Test run_sync calls worksheet methods and processes target worksheets."""
    mock_time.return_value = 0.0
    tracker = GoogleSheetsTracker()
    tracker.client = MagicMock()
    
    # Mock spreadsheet setup
    mock_ss = MagicMock()
    tracker.client.open_by_key.return_value = mock_ss
    
    # Worksheets: LeetCodeTracker (target) and other worksheets (to ignore)
    mock_ws_target = MagicMock()
    mock_ws_target.title = "LeetCodeTracker"
    mock_ws_target.row_values.return_value = ["Name", "Leetcode ID", "Status", "Count"]
    
    mock_ws_ignore = MagicMock()
    mock_ws_ignore.title = "MainDashboard"
    mock_ws_ignore.row_values.return_value = ["Dashboard Title", "Metrics"]
    
    mock_ss.worksheets.return_value = [mock_ws_target, mock_ws_ignore]
    
    # Mock process_sheet and sync_student_roster to verify they run
    with patch.object(tracker, "sync_student_roster") as mock_sync_roster:
        with patch.object(tracker, "process_sheet") as mock_process:
            leetcode_client = MagicMock()
            tracker.run_sync(leetcode_client, spreadsheets_list=["Test SS"])

            # Verify it authenticated, opened "Test SS", filtered worksheets, and processed target
            mock_auth.assert_called_once()
            mock_sync_roster.assert_called_once()
            tracker.client.open_by_key.assert_called_once_with("Test SS")
            mock_process.assert_called_once_with(mock_ws_target, leetcode_client, "Test SS")


def test_process_sheet_empty_or_invalid_layout():
    """Test process_sheet handles empty or invalid worksheets gracefully."""
    tracker = GoogleSheetsTracker()
    leetcode_client = MagicMock()
    
    # Case 1: Empty worksheet
    mock_ws_empty = MagicMock()
    mock_ws_empty.get_all_values.return_value = []
    tracker.process_sheet(mock_ws_empty, leetcode_client, "Some_SS")
    mock_ws_empty.batch_update.assert_not_called()
    
    # Case 2: Missing headers
    mock_ws_headers = MagicMock()
    mock_ws_headers.title = "LeetCodeTracker"
    mock_ws_headers.get_all_values.return_value = [
        ["Random Header 1", "Random Header 2"]
    ]
    tracker.process_sheet(mock_ws_headers, leetcode_client, "Some_SS")
    mock_ws_headers.batch_update.assert_not_called()


def test_process_sheet_valid_runs():
    """Test process_sheet executes sync correctly, handles baseline generation and batch updates."""
    tracker = GoogleSheetsTracker()
    leetcode_client = MagicMock()
    
    # Standard student sheet rows:
    # Header: Name, Leetcode ID, Status, Count, Easy, Medium, Hard, Baseline
    # Row 2 (index 2): Harshit, https://leetcode.com/u/HarshitDixit78/, INACTIVE, 50, 40, 10, 0, (empty baseline)
    # Row 3 (index 3): Aryan, Aryan_05_, ACTIVE, 100, 70, 25, 5, 80 (baseline exists)
    # Row 4 (index 4): PrivateUser, private_u, ACTIVE, 30, 20, 10, 0, (empty baseline - private)
    sheet_data = [
        ["Name", "Leetcode ID", "Status", "Count", "Easy", "Medium", "Hard", "Baseline"],
        ["Harshit", "https://leetcode.com/u/HarshitDixit78/", "INACTIVE", "50", "40", "10", "0", ""],
        ["Aryan", "Aryan_05_", "ACTIVE", "100", "70", "25", "5", "80"],
        ["PrivateUser", "private_u", "ACTIVE", "30", "20", "10", "0", ""],
    ]
    
    mock_ws = MagicMock()
    mock_ws.title = "LeetCodeTracker"
    mock_ws.get_all_values.return_value = sheet_data
    
    # Set up client username extraction mocks
    def mock_get_username(val):
        if "HarshitDixit78" in val:
            return "HarshitDixit78"
        if "Aryan_05_" in val:
            return "Aryan_05_"
        if "private_u" in val:
            return "private_u"
        return None
    leetcode_client.get_username.side_effect = mock_get_username
    
    # Batch statistics mock
    # Harshit: Public (Last submission recent, baseline will be initialized)
    # Aryan: Public (Last submission old, baseline exists)
    # PrivateUser: Private inactive profile
    mock_stats = {
        "HarshitDixit78": LeetCodeStats(
            counts={"All": 60, "Easy": 45, "Medium": 15, "Hard": 0},
            last_submission=datetime.now(timezone.utc)
        ),
        "Aryan_05_": LeetCodeStats(
            counts={"All": 105, "Easy": 72, "Medium": 28, "Hard": 5},
            last_submission=datetime.now(timezone.utc) - timedelta(days=8) # Inactive
        ),
        "private_u": LeetCodeStats(
            counts={"All": 35, "Easy": 22, "Medium": 13, "Hard": 0},
            error="PRIVATE_INACTIVE"
        )
    }
    leetcode_client.fetch_stats_batch.return_value = mock_stats
    
    tracker.process_sheet(mock_ws, leetcode_client, "GLA SIPP-2026 Attendance & LeetCode Tracker")
    
    # Verify updates list compiled
    # Let's inspect calls to batch_update:
    # Harshit (row 2):
    # - Count: column 4 -> D2 = 60
    # - Status: column 3 -> C2 = ACTIVE (since last_submission is recent)
    # - Easy: E2 = 45, Medium: F2 = 15, Hard: G2 = 0
    # Aryan (row 3):
    # - Count: column 4 -> D3 = 105
    # - Status: column 3 -> INACTIVE (since last submission is >7 days ago)
    # - Easy: E3 = 72, Medium: F3 = 28, Hard: G3 = 5
    # PrivateUser (row 4):
    # - Count: column 4 -> D4 = 35
    # - Status: column 3 -> ACTIVE (since final_total (35) > current count in sheet (30))
    # - Easy: E4 = 22, Medium: F4 = 13, Hard: G4 = 0
    
    assert mock_ws.batch_update.called
    update_list = mock_ws.batch_update.call_args[0][0]
    
    # We expect updates for baseline, count, status, and difficulties
    ranges = {u["range"] for u in update_list}
    
    # Row 2 (Harshit) updates:
    assert "D2" in ranges # Count (60)
    assert "C2" in ranges # Status (ACTIVE)
    assert "E2" in ranges # Easy (45)
    
    # Row 3 (Aryan) updates:
    assert "D3" in ranges # Count (105)
    assert "C3" in ranges # Status (INACTIVE)
    
    # Row 4 (PrivateUser) updates:
    assert "D4" in ranges # Count (35)
    assert "C4" in ranges # Status (ACTIVE)
    
    status_aryan = [u for u in update_list if u["range"] == "C3"][0]
    assert status_aryan["values"] == [["INACTIVE"]]
    
    status_private = [u for u in update_list if u["range"] == "C4"][0]
    assert status_private["values"] == [["ACTIVE"]]


@patch("leetcode_tracker.tracker.GoogleSheetsTracker.authenticate")
@patch("leetcode_tracker.tracker.os.environ", {})
def test_process_sheet_weekly_progress(mock_auth):
    """Test process_sheet calculates and updates weekly progress columns correctly on Mondays."""
    import os
    tracker = GoogleSheetsTracker()
    leetcode_client = MagicMock()
    
    # Header: Name (1), Leetcode ID (2), Status (3), Count (4), Easy (5), Medium (6), Hard (7), Baseline (8), Week 1 (9), Week 2 (10)
    sheet_data = [
        ["Name", "Leetcode ID", "Status", "Count", "Easy", "Medium", "Hard", "Baseline", "Week 1", "Week 2"],
        ["Aryan", "Aryan_05_", "ACTIVE", "100", "70", "25", "5", "80", "12", ""],
    ]
    
    mock_ws = MagicMock()
    mock_ws.title = "LeetCodeTracker"
    mock_ws.get_all_values.return_value = sheet_data
    
    leetcode_client.get_username.return_value = "Aryan_05_"
    
    mock_stats = {
        "Aryan_05_": LeetCodeStats(
            counts={"All": 105, "Easy": 72, "Medium": 28, "Hard": 5},
            last_submission=datetime.now(timezone.utc)
        )
    }
    leetcode_client.fetch_stats_batch.return_value = mock_stats
    
    # Test weekly progress update:
    # We will mock now_ist to be in week 2 (January 13, 2027)
    mock_now = datetime(2027, 1, 13, 12, 0, 0, tzinfo=timezone.utc)
    
    with patch("leetcode_tracker.tracker.datetime") as mock_datetime:
        mock_datetime.now.return_value = mock_now
        tracker.process_sheet(mock_ws, leetcode_client, "1j9wqV9OtnigwVIJCd0ud38YsAEnsKtRP239z2TH8Fuc")
        
        # Verify that range J2 (Week 2) is updated with new_problems_solved (105 - 100 = 5)
        # added to existing week 2 value ("" -> 0), so 0 + 5 = 5.
        assert mock_ws.batch_update.called
        update_list = mock_ws.batch_update.call_args[0][0]
        ranges = {u["range"] for u in update_list}
        assert "J2" in ranges
        
        val_update = [u for u in update_list if u["range"] == "J2"][0]
        assert val_update["values"] == [[5]]
        
    # Reset mock_ws
    mock_ws.batch_update.reset_mock()

    # 2.5. Fourth test: Run in Week 1 (e.g. Wednesday, January 6) to verify it updates Week 1 (the current week)
    mock_week1 = datetime(2027, 1, 6, 12, 0, 0, tzinfo=timezone.utc)
    with patch("leetcode_tracker.tracker.datetime") as mock_datetime:
        mock_datetime.now.return_value = mock_week1
        tracker.process_sheet(mock_ws, leetcode_client, "1j9wqV9OtnigwVIJCd0ud38YsAEnsKtRP239z2TH8Fuc")
        
        # Updates should include range I2 (column 9, Week 1) with value [[25]] (since Week 1 progress = 105 - (80 + 0) = 25)
        assert mock_ws.batch_update.called
        update_list = mock_ws.batch_update.call_args[0][0]
        ranges = {u["range"] for u in update_list}
        assert "I2" in ranges
        assert "J2" not in ranges
        
        val_update = [u for u in update_list if u["range"] == "I2"][0]
        assert val_update["values"] == [[17]]

    # Reset mock_ws
    mock_ws.batch_update.reset_mock()

    # 3. Third test: Run on production sheet with FORCE_WEEKLY_UPDATE = "true"
    # It should now calculate and update weekly progress on the production sheet as well.
    with patch("leetcode_tracker.tracker.datetime") as mock_datetime:
        mock_datetime.now.return_value = mock_now
        
        with patch.dict(os.environ, {"FORCE_WEEKLY_UPDATE": "true"}):
            tracker.process_sheet(mock_ws, leetcode_client, "16Mnq8EsFz0nTBNyna0Usd4flw9DfyUmD-fRW6HJ6Ylg")
            
            # Updates should include range J2 (column 10, Week 2) with value [[5]]
            assert mock_ws.batch_update.called
            update_list = mock_ws.batch_update.call_args[0][0]
            ranges = {u["range"] for u in update_list}
            assert "J2" in ranges
            assert "I2" not in ranges
            
            val_update = [u for u in update_list if u["range"] == "J2"][0]
            assert val_update["values"] == [[5]]


@patch("leetcode_tracker.tracker.GoogleSheetsTracker.authenticate")
def test_process_sheet_invalid_ids(mock_auth):
    """Test that invalid LeetCode IDs/URLs (e.g. Google forms, LinkedIn) are marked as INVALID."""
    tracker = GoogleSheetsTracker()
    leetcode_client = MagicMock(spec=LeetCodeClient)
    
    # Setup mock sheet data with invalid IDs
    sheet_data = [
        ["Name", "Leetcode ID", "Status", "Count", "Easy", "Medium", "Hard", "Baseline"],
        ["John Doe", "https://docs.google.com/forms/d/e/1FAIpQLSf5jQjqINzJEwJpgYW7qjeqcjsEHl7x2zrpH2aXBre5N09PHg/viewform", "ACTIVE", "10", "5", "3", "2", "0"],
        ["Jane Smith", "http://www.linkedin.com/in/divya-sharma-a81498317", "NOT_STARTED", "0", "0", "0", "0", "0"],
    ]
    
    mock_ws = MagicMock()
    mock_ws.title = "LeetCodeTracker"
    mock_ws.get_all_values.return_value = sheet_data
    
    # Use the real get_username logic to return None for invalid URLs
    leetcode_client.get_username.side_effect = LeetCodeClient.get_username
    
    # We mock fetch_stats_batch to return what client would return
    # The tracker should pass placeholder usernames "__INVALID_ID_2__" and "__INVALID_ID_3__" to it
    def mock_fetch_stats_batch(usernames):
        client = LeetCodeClient()
        return client.fetch_stats_batch(usernames)
    leetcode_client.fetch_stats_batch.side_effect = mock_fetch_stats_batch
    
    tracker.process_sheet(mock_ws, leetcode_client, "16Mnq8EsFz0nTBNyna0Usd4flw9DfyUmD-fRW6HJ6Ylg")
    
    assert mock_ws.batch_update.called
    update_list = mock_ws.batch_update.call_args[0][0]

    # Check that status updates are INVALID (status column is C, Count is D, Easy is E, etc.)
    updates_by_range = {u["range"]: u["values"][0][0] for u in update_list}

    assert updates_by_range.get("C2") == "INVALID"
    assert updates_by_range.get("C3") == "INVALID"

    # John Doe (row 2) had real accumulated data (Count=10, Easy=5, Medium=3, Hard=2)
    # before his ID broke. An INVALID ID must never zero out that history - Count/
    # Easy/Medium/Hard should simply be absent from the batch, leaving the sheet's
    # existing values untouched (same "data retained" guarantee as a FAILED fetch).
    assert "D2" not in updates_by_range
    assert "E2" not in updates_by_range
    assert "F2" not in updates_by_range
    assert "G2" not in updates_by_range
    assert "D3" not in updates_by_range


@patch("leetcode_tracker.tracker.GoogleSheetsTracker.authenticate")
def test_process_sheet_invalid_id_retains_prior_data(mock_auth):
    """A student whose LeetCode ID goes INVALID after having real accumulated
    stats must keep their existing Count/Easy/Medium/Hard values - only Status
    (and Semester Status, if present) should reflect the break.
    """
    tracker = GoogleSheetsTracker()
    leetcode_client = MagicMock(spec=LeetCodeClient)

    sheet_data = [
        ["Name", "Leetcode ID", "Status", "Count", "Easy", "Medium", "Hard"],
        ["John Doe", "broken_id", "ACTIVE", "50", "20", "20", "10"],
    ]

    mock_ws = MagicMock()
    mock_ws.title = "LeetCodeTracker"
    mock_ws.get_all_values.return_value = sheet_data

    leetcode_client.get_username.side_effect = lambda x: x
    leetcode_client.fetch_stats_batch.return_value = {
        "broken_id": LeetCodeStats(counts=None, error="INVALID"),
    }

    tracker.process_sheet(mock_ws, leetcode_client, "some_spreadsheet_id")

    assert mock_ws.batch_update.called
    update_list = mock_ws.batch_update.call_args[0][0]
    updates_by_range = {u["range"]: u["values"][0][0] for u in update_list}

    assert updates_by_range.get("C2") == "INVALID"
    assert "D2" not in updates_by_range  # Count (was 50) left untouched
    assert "E2" not in updates_by_range  # Easy (was 20) left untouched
    assert "F2" not in updates_by_range  # Medium (was 20) left untouched
    assert "G2" not in updates_by_range  # Hard (was 10) left untouched


@patch("leetcode_tracker.tracker.GoogleSheetsTracker.authenticate")
def test_process_sheet_revisited_problems(mock_auth):
    """Test that process_sheet detects Revisited Problems column, calculates daily count, and accumulates it."""
    tracker = GoogleSheetsTracker()
    leetcode_client = MagicMock(spec=LeetCodeClient)
    
    # Header: Name (1), Leetcode ID (2), Status (3), Count (4), Baseline (5), Revisited Problems (6)
    sheet_data = [
        ["Name", "Leetcode ID", "Status", "Count", "Baseline", "Revisited Problems"],
        ["John Doe", "john_doe", "ACTIVE", "10", "5", "3"],          # Public Active, has 3 revisited currently
        ["Jane Smith", "jane_smith", "ACTIVE", "20", "10", ""],        # Public Active, empty revisited currently
        ["Private User", "private_u", "ACTIVE", "30", "15", "5"],      # Private Active, should not track (daily count = 0)
    ]
    
    mock_ws = MagicMock()
    mock_ws.title = "LeetCodeTracker"
    mock_ws.get_all_values.return_value = sheet_data
    
    leetcode_client.get_username.side_effect = lambda x: x
    
    with patch("leetcode_tracker.tracker.datetime") as mock_datetime:
        mock_datetime.now.return_value = datetime(2027, 1, 6, 12, 0, 0, tzinfo=timezone.utc)
        active_window = mock_datetime.now.return_value - timedelta(days=7)
        mock_stats = {
            "john_doe": LeetCodeStats(counts={"All": 12}, last_submission=active_window),
            "jane_smith": LeetCodeStats(counts={"All": 22}, last_submission=active_window),
            "private_u": LeetCodeStats(counts={"All": 30}, error="PRIVATE_INACTIVE"),
        }
        leetcode_client.fetch_stats_batch.return_value = mock_stats
        
        # Mock daily unique solved count batch:
        # john_doe solved 2 unique problems yesterday
        # jane_smith solved 4 unique problems yesterday
        def mock_fetch_daily_unique_solved_batch(usernames, start, end):
            res = {}
            for u in usernames:
                if u == "john_doe":
                    res[u] = 4  # 2 new + 2 revisited
                elif u == "jane_smith":
                    res[u] = 6  # 2 new + 4 revisited
                else:
                    res[u] = 0
            return res
        leetcode_client.fetch_daily_unique_solved_batch.side_effect = mock_fetch_daily_unique_solved_batch
        
        tracker.process_sheet(mock_ws, leetcode_client, "16Mnq8EsFz0nTBNyna0Usd4flw9DfyUmD-fRW6HJ6Ylg")
    
    assert mock_ws.batch_update.called
    update_list = mock_ws.batch_update.call_args[0][0]
    updates_by_range = {u["range"]: u["values"][0][0] for u in update_list}
    
    # Column 6 is F.
    # John Doe (row 2): 3 existing + 2 solved = 5. Range F2.
    assert updates_by_range.get("F2") == 5
    
    # Jane Smith (row 3): 0 (empty) existing + 4 solved = 4. Range F3.
    assert updates_by_range.get("F3") == 4
    
    # Private User (row 4): 5 existing + 0 solved = 5. Range F4.
    assert updates_by_range.get("F4") == 5


def test_sync_leetcode_ids():
    """Test sync_leetcode_ids correctly copies new and updated Leetcode IDs from Production to Test sheet."""
    tracker = GoogleSheetsTracker()
    tracker.client = MagicMock()
    
    # Setup mock spreadsheets and worksheets
    mock_prod_ss = MagicMock()
    mock_test_ss = MagicMock()
    
    # Map open_by_key to return correct mocks
    def mock_open_by_key(key):
        return mock_prod_ss if key == "PROD_KEY" else mock_test_ss
    tracker.client.open_by_key.side_effect = mock_open_by_key
    
    mock_prod_ws = MagicMock()
    mock_test_ws = MagicMock()
    
    mock_prod_ss.worksheet.return_value = mock_prod_ws
    mock_test_ss.worksheet.return_value = mock_test_ws
    
    # Mock row data:
    # Production: Roll No (index 0), Leetcode ID (index 1)
    # Test: Roll No (index 0), Leetcode ID (index 1)
    mock_prod_ws.get_all_values.return_value = [
        ["Roll No", "Leetcode ID"],
        ["101", "lc_101"],     # Added new ID
        ["102", "lc_102"],     # Updated ID
        ["103", ""],           # Empty in production
        ["104", "lc_104"],     # Matches
    ]
    
    mock_test_ws.get_all_values.return_value = [
        ["Roll No", "Leetcode ID"],
        ["101", ""],           # Should receive lc_101
        ["102", "lc_102_old"], # Should be updated to lc_102
        ["103", ""],           # No change
        ["104", "lc_104"],     # No change
    ]
    
    with patch(
        "leetcode_tracker.tracker.ID_SYNC_PAIRS",
        [("PROD_KEY", "LeetCodeTracker", "TEST_KEY", "Tracker")],
    ):
        tracker.sync_leetcode_ids()
    
    # Verify updates queued for Test Worksheet:
    # Row 2 (index 1): 101 gets 'lc_101' at column 2 (range B2)
    # Row 3 (index 2): 102 gets 'lc_102' at column 2 (range B3)
    assert mock_test_ws.batch_update.called
    update_list = mock_test_ws.batch_update.call_args[0][0]
    
    assert len(update_list) == 2
    
    update1 = [u for u in update_list if u["range"] == "B2"][0]
    assert update1["values"] == [["lc_101"]]
    
    update2 = [u for u in update_list if u["range"] == "B3"][0]
    assert update2["values"] == [["lc_102"]]


def _make_roster_tracker(prod_rows, test_rows, extra_test_tail=None):
    """Shared setup for sync_student_roster tests: one Production/Test pair, ID sync mocked out."""
    tracker = GoogleSheetsTracker()
    tracker.client = MagicMock()

    mock_prod_ss = MagicMock()
    mock_test_ss = MagicMock()
    mock_prod_ss.title = "Prod SS"
    mock_test_ss.title = "Test SS"

    def mock_open_by_key(key):
        return mock_prod_ss if key == "PROD_KEY" else mock_test_ss
    tracker.client.open_by_key.side_effect = mock_open_by_key

    mock_prod_ws = MagicMock()
    mock_test_ws = MagicMock()
    mock_test_ws.id = 999
    mock_prod_ss.worksheet.return_value = mock_prod_ws
    mock_test_ss.worksheet.return_value = mock_test_ws

    prod_header = ["Roll No", "Name", "Section 2026", "Leetcode ID"]
    test_header = ["Sr No", "Roll No", "Name", "Section 2026", "Leetcode ID"]

    mock_prod_ws.get_all_values.return_value = [prod_header] + prod_rows
    tail = extra_test_tail if extra_test_tail is not None else [["STATUS", "COUNT", "", "", ""]]
    mock_test_ws.get_all_values.return_value = [test_header] + test_rows + tail

    # Static Sr No column (not a SEQUENCE formula) for the resequence helper
    mock_test_ws.get.return_value = [["1"]]

    patcher = patch("leetcode_tracker.tracker.ID_SYNC_PAIRS", [("PROD_KEY", "LeetCodeTracker", "TEST_KEY", "Tracker")])
    patcher.start()
    patch.object(tracker, "sync_leetcode_ids").start()
    return tracker, mock_test_ws, mock_prod_ws


def test_sync_student_roster_updates_and_renames():
    """Matched rows get Name/Section/ID updates; a typo'd Roll No is corrected in place."""
    prod_rows = [
        ["1", "Alice", "AA", "https://leetcode.com/u/alice/"],
        ["2", "Bob", "BB", "https://leetcode.com/u/bob/"],
    ]
    test_rows = [
        ["1", "1", "Alice", "OLD", "https://leetcode.com/u/alice/"],   # Section drifted
        ["2", "20", "Bob", "BB", "https://leetcode.com/u/bob/"],       # Roll No typo'd
    ]
    tracker, mock_test_ws, _ = _make_roster_tracker(prod_rows, test_rows)

    tracker.sync_student_roster()

    assert mock_test_ws.batch_update.called
    updates = mock_test_ws.batch_update.call_args[0][0]
    ranges = {u["range"]: u["values"][0][0] for u in updates}
    assert ranges.get("D2") == "AA"    # Section 2026 corrected for Alice (row 2)
    assert ranges.get("B3") == "2"     # Roll No corrected in place for Bob (row 3)

    # No row deletion/insertion should happen for a pure update+rename case
    assert not mock_test_ws.spreadsheet.batch_update.called


def test_sync_student_roster_creates_new_row_without_deleting_or_misplacing():
    """A Production-only student is inserted via insertDimension, not appended past the footer."""
    prod_rows = [
        ["1", "Alice", "AA", "https://leetcode.com/u/alice/"],
        ["2", "Carol", "CC", "https://leetcode.com/u/carol/"],  # missing from Test
    ]
    test_rows = [
        ["1", "1", "Alice", "AA", "https://leetcode.com/u/alice/"],
    ]
    tracker, mock_test_ws, _ = _make_roster_tracker(prod_rows, test_rows)

    tracker.sync_student_roster()

    assert mock_test_ws.spreadsheet.batch_update.called
    request = mock_test_ws.spreadsheet.batch_update.call_args[0][0]["requests"][0]
    insert_range = request["insertDimension"]["range"]
    # Row 2 is the last real student row (1-indexed) -> insert at 0-indexed 2, i.e. right after it
    assert insert_range["startIndex"] == 2
    assert insert_range["endIndex"] == 3
    assert insert_range["sheetId"] == 999
    assert request["insertDimension"]["inheritFromBefore"] is True

    assert mock_test_ws.update.called
    new_row_call = mock_test_ws.update.call_args_list[0]
    values, range_name = new_row_call.args[0], new_row_call.args[1]
    assert values == [["", "2", "Carol", "CC", "https://leetcode.com/u/carol/"]]
    assert range_name == "A3:E3"


def test_sync_student_roster_flags_orphans_without_deleting():
    """A Test row with no Production match is logged, never deleted."""
    prod_rows = [["1", "Alice", "AA", "https://leetcode.com/u/alice/"]]
    test_rows = [
        ["1", "1", "Alice", "AA", "https://leetcode.com/u/alice/"],
        ["2", "999", "Ghost Student", "ZZ", "https://leetcode.com/u/ghost/"],
    ]
    tracker, mock_test_ws, _ = _make_roster_tracker(prod_rows, test_rows)

    tracker.sync_student_roster()

    # Never a deleteDimension request, and the sheet's own delete_rows/delete_dimension never called
    if mock_test_ws.spreadsheet.batch_update.called:
        for call_args in mock_test_ws.spreadsheet.batch_update.call_args_list:
            for req in call_args[0][0]["requests"]:
                assert "deleteDimension" not in req
    assert not mock_test_ws.delete_rows.called


@patch("leetcode_tracker.tracker.GoogleSheetsTracker.authenticate")
def test_semester_status_auto_activation_and_latching(mock_auth):
    """Test that Weekly Activity Status ACTIVE automatically sets Semester Status to ACTIVE, and latches permanently."""
    tracker = GoogleSheetsTracker()
    leetcode_client = MagicMock()
    leetcode_client.get_username.side_effect = lambda u: u

    headers = ["Name", "Leetcode ID", "Weekly Activity Status", "Semester Status", "Count"]
    
    # Row 2: Weekly active student with NOT_STARTED semester status -> should become ACTIVE
    # Row 3: Previously ACTIVE student who became weekly INACTIVE -> should stay ACTIVE (latched)
    sheet_data = [
        headers,
        ["Student A", "user_a", "INACTIVE", "NOT_STARTED", "50"],
        ["Student B", "user_b", "INACTIVE", "ACTIVE", "50"],
    ]

    mock_ws = MagicMock()
    mock_ws.title = "LeetCodeTracker"
    mock_ws.get_all_values.return_value = sheet_data

    # Student A is active this week (recent submission)
    recent_time = datetime.now(timezone.utc) - timedelta(days=1)
    old_time = datetime.now(timezone.utc) - timedelta(days=10)

    mock_stats = {
        "user_a": LeetCodeStats(counts={"All": 50}, last_submission=recent_time),
        "user_b": LeetCodeStats(counts={"All": 50}, last_submission=old_time),
    }
    leetcode_client.fetch_stats_batch.return_value = mock_stats

    # Semester already underway, so latching applies
    past = int((datetime.now(timezone.utc) - timedelta(days=30)).timestamp())
    with patch.object(GoogleSheetsTracker, "detect_semester_anchor", return_value=(past, past)):
        tracker.process_sheet(mock_ws, leetcode_client, "dummy_ss_id")

    assert mock_ws.batch_update.called
    update_list = mock_ws.batch_update.call_args[0][0]

    # Student A (Row 2): Semester status (D2) must be updated to ACTIVE because Weekly Activity Status is ACTIVE
    sem_status_a = [u for u in update_list if u["range"] == "D2"][0]
    assert sem_status_a["values"] == [["ACTIVE"]]

    # Student B (Row 3): Semester status (D3) must stay ACTIVE because it was already ACTIVE (latching)
    sem_status_b = [u for u in update_list if u["range"] == "D3"][0]
    assert sem_status_b["values"] == [["ACTIVE"]]


def _ws(title, ss_title):
    ws = MagicMock()
    ws.title = title
    ws.spreadsheet.title = ss_title
    return ws


@pytest.mark.parametrize(
    "ws_title, ss_title, expected_key",
    [
        ("4th Sem Tracker", "Averages", "4th Semester"),
        ("6th Sem Tracker", "Averages", "6th Semester"),
        ("LeetCodeTracker", "GLA LeetCode Tracker - 4th Semester", "4th Semester"),
        ("LeetCodeTracker", "GLA LeetCode Tracker - 6th Semester", "6th Semester"),
        ("LeetCodeTracker", "GLA 2nd Year Tracker", "4th Semester"),
        ("LeetCodeTracker", "GLA 3rd_Year Tracker", "6th Semester"),
        # Worksheet tab wins over spreadsheet title naming both semesters
        ("4th Sem Tracker", "GLA 4th-Sem & 6th-Sem - Averages", "4th Semester"),
        ("6th Sem Tracker", "GLA 4th-Sem & 6th-Sem - Averages", "6th Semester"),
    ],
)
def test_detect_semester_anchor(ws_title, ss_title, expected_key):
    start, anchor = GoogleSheetsTracker.detect_semester_anchor(_ws(ws_title, ss_title))
    assert start == config.SEMESTER_START_DATES[expected_key]
    assert anchor == config.WEEKLY_CYCLE_ANCHORS[expected_key]


def test_detect_semester_anchor_default():
    start, anchor = GoogleSheetsTracker.detect_semester_anchor(_ws("Sheet1", "Something"))
    assert (start, anchor) == (config.TRAINING_START_TS, config.WEEKLY_CYCLE_ANCHOR_TS)


def test_process_sheet_private_fetch_failure_retains_data():
    """A PRIVATE user whose profile fetch fails must not have Count/Easy/Medium/Hard/Status overwritten."""
    tracker = GoogleSheetsTracker()
    ws = MagicMock()
    ws.title = "LeetCodeTracker"
    ws.get_all_values.return_value = [
        ["Name", "Leetcode ID", "Status", "Count", "Easy", "Medium", "Hard"],
        ["Pat", "private_u", "ACTIVE", "40", "25", "13", "2"],
    ]

    def post(url, json=None, timeout=None):
        if "calendar" in json["query"].lower():  # batch query -> flag user as private
            return MagicMock(
                status_code=200,
                json=lambda: {
                    "data": {"user0": None},
                    "errors": [{"path": ["user0"], "message": "No permission to view"}],
                },
            )
        return MagicMock(status_code=500)  # private fallback query fails

    client = LeetCodeClient()
    with patch("leetcode_tracker.client.session.post", side_effect=post), patch(
        "time.sleep"
    ):
        tracker.process_sheet(ws, client, "ss")

    queued = ws.batch_update.call_args[0][0] if ws.batch_update.called else []
    ranges = {u["range"] for u in queued}
    assert not ranges & {"C2", "D2", "E2", "F2", "G2"}


TRACKER_HEADER = ["Sr No", "Roll No", "Name", "Section 2026", "LeetCode ID",
                  "Weekly Activity Status", "Semester Status", "Easy", "Medium", "Hard", "Final Count"]


def _mock_ws(title, header):
    ws = MagicMock()
    ws.title = title
    ws.row_values.return_value = header
    return ws


def _mock_ss(worksheets):
    ss = MagicMock()
    ss.worksheets.return_value = worksheets
    by_title = {w.title: w for w in worksheets}

    def worksheet(title):
        if title not in by_title:
            raise gspread.exceptions.WorksheetNotFound(title)
        return by_title[title]

    ss.worksheet.side_effect = worksheet
    return ss


def test_resolve_worksheet_prefers_named_tab():
    named = _mock_ws("LeetCodeTracker", TRACKER_HEADER)
    other = _mock_ws("Sheet1", TRACKER_HEADER)
    ss = _mock_ss([other, named])

    assert GoogleSheetsTracker.resolve_worksheet(ss, "LeetCodeTracker") is named


def test_resolve_worksheet_falls_back_to_first_valid_tracker_tab():
    notes = _mock_ws("Notes", ["Anything", "Else"])
    sheet1 = _mock_ws("Sheet1", TRACKER_HEADER)
    ss = _mock_ss([notes, sheet1])

    assert GoogleSheetsTracker.resolve_worksheet(ss, "LeetCodeTracker") is sheet1


def test_resolve_worksheet_raises_when_no_tracker_tab():
    ss = _mock_ss([_mock_ws("Notes", ["Anything"])])

    with pytest.raises(gspread.exceptions.WorksheetNotFound):
        GoogleSheetsTracker.resolve_worksheet(ss, "LeetCodeTracker")


@patch("leetcode_tracker.tracker.GoogleSheetsTracker.authenticate")
def test_semester_status_stays_not_started_before_semester_start(mock_auth):
    """Pre-semester activity must not latch Semester Status to ACTIVE."""
    tracker = GoogleSheetsTracker()
    leetcode_client = MagicMock()
    leetcode_client.get_username.side_effect = lambda u: u

    headers = ["Name", "Leetcode ID", "Weekly Activity Status", "Semester Status", "Count"]
    sheet_data = [
        headers,
        ["Student A", "user_a", "", "", ""],
        ["Student B", "user_b", "ACTIVE", "ACTIVE", "50"],
    ]
    mock_ws = MagicMock()
    mock_ws.title = "LeetCodeTracker"
    mock_ws.get_all_values.return_value = sheet_data

    recent_time = datetime.now(timezone.utc) - timedelta(days=1)
    leetcode_client.fetch_stats_batch.return_value = {
        "user_a": LeetCodeStats(counts={"All": 40}, last_submission=recent_time),
        "user_b": LeetCodeStats(counts={"All": 55}, last_submission=recent_time),
    }

    future = int((datetime.now(timezone.utc) + timedelta(days=14)).timestamp())
    with patch.object(GoogleSheetsTracker, "detect_semester_anchor", return_value=(future, future)):
        tracker.process_sheet(mock_ws, leetcode_client, "dummy_ss_id")

    update_list = mock_ws.batch_update.call_args[0][0]
    by_range = {u["range"]: u["values"] for u in update_list}

    assert by_range["D2"] == [["NOT_STARTED"]], f"got {by_range['D2']}"
    assert by_range["D3"] == [["NOT_STARTED"]], f"got {by_range['D3']}"
    # Weekly status still reflects real recent activity, and baselines are recorded
    assert by_range["C2"] == [["ACTIVE"]]
    assert by_range["E2"] == [[40]]


@patch("leetcode_tracker.tracker.GoogleSheetsTracker.authenticate")
def test_semester_status_ignores_weekly_activity_from_before_start(mock_auth):
    """Weekly ACTIVE from submissions before the start date must not latch Semester ACTIVE."""
    tracker = GoogleSheetsTracker()
    leetcode_client = MagicMock()
    leetcode_client.get_username.side_effect = lambda u: u

    headers = ["Name", "Leetcode ID", "Weekly Activity Status", "Semester Status", "Count"]
    sheet_data = [
        headers,
        ["Student A", "user_a", "INACTIVE", "", "50"],
        ["Student B", "user_b", "INACTIVE", "", "50"],
    ]
    mock_ws = MagicMock()
    mock_ws.title = "LeetCodeTracker"
    mock_ws.get_all_values.return_value = sheet_data

    now = datetime.now(timezone.utc)
    start = int((now - timedelta(hours=1)).timestamp())  # semester began an hour ago
    leetcode_client.fetch_stats_batch.return_value = {
        # Solved 3 days ago: weekly ACTIVE, but before the semester began
        "user_a": LeetCodeStats(counts={"All": 50}, last_submission=now - timedelta(days=3)),
        # Solved minutes ago: after the start, so the term has begun for them
        "user_b": LeetCodeStats(counts={"All": 50}, last_submission=now - timedelta(minutes=5)),
    }

    with patch.object(GoogleSheetsTracker, "detect_semester_anchor", return_value=(start, start)):
        tracker.process_sheet(mock_ws, leetcode_client, "dummy_ss_id")

    by_range = {u["range"]: u["values"] for u in mock_ws.batch_update.call_args[0][0]}
    assert by_range["C2"] == [["ACTIVE"]]
    assert by_range["D2"] == [["NOT_STARTED"]], f"got {by_range['D2']}"
    assert by_range["D3"] == [["ACTIVE"]], f"got {by_range['D3']}"
