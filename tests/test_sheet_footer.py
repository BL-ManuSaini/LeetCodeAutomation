from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

import gspread

from leetcode_tracker import config, sheet_footer
from leetcode_tracker.models import LeetCodeStats
from leetcode_tracker.tracker import GoogleSheetsTracker

# A=Sr No B=Roll No C=Name D=Weekly Status E=Semester Status F=Easy G=Medium H=Hard
# I=Final Count J=Overall Problems Solved K=Week 1 L=Week 2 M=Week 3
HEADER = ["Sr No", "Roll No", "Name", "Weekly Activity Status", "Semester Status", "Easy", "Medium",
          "Hard", "Final Count", "Overall Problems Solved", "Week 1", "Week 2", "Week 3"]
WIDTH = len(HEADER)


def _row(*cells):
    return list(cells) + [""] * (WIDTH - len(cells))


def _students():
    return [
        _row("1", "101", "Alice", "ACTIVE", "ACTIVE"),
        _row("", "102", "Bob", "INACTIVE", "ACTIVE"),
    ]


def _production(extra_footer=None):
    footer = extra_footer if extra_footer is not None else [
        _row(), _row(), _row("WEEKLY ACTIVITY"), _row("STATUS", "COUNT"),
        _row("ACTIVE"), _row("INACTIVE"), _row("INVALID"), _row(),
        _row("SEMESTER ACTIVITY"), _row("STATUS", "COUNT"), _row("ACTIVE"), _row("INVALID"), _row("NOT_STARTED"),
    ]
    return [HEADER] + _students() + footer


def _apply(vals, updates):
    """Apply batch_update payloads to a copy of the grid (like USER_ENTERED, formulas kept as text)."""
    grid = [list(r) for r in vals]
    for u in updates:
        start, _, end = u["range"].partition(":")
        r0, c0 = gspread.utils.a1_to_rowcol(start)
        for dr, row in enumerate(u["values"]):
            for dc, v in enumerate(row):
                while len(grid) < r0 + dr:
                    grid.append([])
                line = grid[r0 + dr - 1]
                line.extend([""] * (c0 + dc - len(line)))
                line[c0 + dc - 1] = v
    return grid


def _cell(grid, a1):
    r, c = gspread.utils.a1_to_rowcol(a1)
    return grid[r - 1][c - 1] if len(grid) >= r and len(grid[r - 1]) >= c else ""


def test_formula_builders():
    assert sheet_footer.col_letter(1) == "A" and sheet_footer.col_letter(27) == "AA"
    assert sheet_footer.overall_formulas([11, 12, 13], 2, 3) == [["=SUM(K2:M2)"], ["=SUM(K3:M3)"]]
    assert sheet_footer.column_sum(6, 40) == "=SUM(F2:F40)"
    assert sheet_footer.status_count(4, 40, "NOT_STARTED") == '=COUNTIF(D2:D40,"NOT_STARTED")'


def test_overall_written_for_every_student_on_averages_tab():
    vals = [HEADER] + _students()
    updates = sheet_footer.build_summary_updates(vals)
    assert updates == [{"range": "J2:J3", "values": [["=SUM(K2:M2)"], ["=SUM(K3:M3)"]]}]


def test_overall_located_by_header_not_position():
    header = ["Name", "Roll No", "Overall Problems Solved", "Week 1", "Week 2"]
    vals = [header, ["Alice", "1", "", "", ""]]
    assert sheet_footer.build_summary_updates(vals) == [{"range": "C2:C2", "values": [["=SUM(D2:E2)"]]}]


def test_total_row_one_below_last_student_and_footer_rebuilt():
    vals = _production()
    grid = _apply(vals, sheet_footer.build_summary_updates(vals))
    assert _cell(grid, "C4") == "TOTAL" and _cell(grid, "A4") == ""
    for col in "FGHIJKLM":
        assert _cell(grid, f"{col}4") == f"=SUM({col}2:{col}3)"
    assert _cell(grid, "D4") == "" and _cell(grid, "E4") == ""
    assert _cell(grid, "A5") == ""
    assert [_cell(grid, f"A{r}") for r in (6, 7, 8, 9, 10, 11)] == [
        "WEEKLY ACTIVITY", "STATUS", "ACTIVE", "INACTIVE", "INVALID", "NOT_STARTED"]
    assert _cell(grid, "B9") == '=COUNTIF(D2:D3,"INACTIVE")'
    assert _cell(grid, "B11") == '=COUNTIF(D2:D3,"NOT_STARTED")'
    assert _cell(grid, "A12") == ""
    assert [_cell(grid, f"A{r}") for r in (13, 14, 15, 16, 17)] == [
        "SEMESTER ACTIVITY", "STATUS", "ACTIVE", "INVALID", "NOT_STARTED"]
    assert _cell(grid, "B15") == '=COUNTIF(E2:E3,"ACTIVE")'
    assert _cell(grid, "B17") == '=COUNTIF(E2:E3,"NOT_STARTED")'


def test_idempotent_and_stale_cells_cleared():
    vals = _production()
    once = _apply(vals, sheet_footer.build_summary_updates(vals))
    twice = _apply(once, sheet_footer.build_summary_updates(once))
    assert once == twice
    # Old 3-row weekly table leaves the semester title at the old row: it must be gone from there
    assert _cell(once, "A12") == "" and _cell(once, "A13") == "SEMESTER ACTIVITY"


def test_total_row_moves_down_when_student_added_and_old_total_cleared():
    vals = _production()
    once = _apply(vals, sheet_footer.build_summary_updates(vals))
    grown = [r[:] for r in once]
    grown.insert(3, _row("", "103", "Cara", "ACTIVE", "ACTIVE"))  # roster sync inserts above TOTAL
    result = _apply(grown, sheet_footer.build_summary_updates(grown))
    assert _cell(result, "C4") == "Cara"
    assert _cell(result, "C5") == "TOTAL" and _cell(result, "F5") == "=SUM(F2:F4)"
    assert _cell(result, "F6") == "" and _cell(result, "A7") == "WEEKLY ACTIVITY"
    assert sum(1 for r in result if len(r) > 2 and r[2] == "TOTAL") == 1


def test_stale_total_row_cleared_when_it_is_not_directly_below_students():
    vals = _production()
    once = _apply(vals, sheet_footer.build_summary_updates(vals))
    stale = [r[:] for r in once]
    stale.insert(3, _row())  # blank row wedged between the last student and TOTAL
    result = _apply(stale, sheet_footer.build_summary_updates(stale))
    assert _cell(result, "C4") == "TOTAL" and _cell(result, "F5") == ""
    assert sum(1 for r in result if len(r) > 2 and r[2] == "TOTAL") == 1


def test_averages_tab_never_gets_total_or_footer():
    vals = [HEADER] + _students()
    grid = _apply(vals, sheet_footer.build_summary_updates(vals))
    assert len(grid) == 3
    assert all(r[2] != "TOTAL" and r[0] not in ("STATUS", "WEEKLY ACTIVITY") for r in grid[1:])


def test_total_row_is_footer_not_student():
    vals = [HEADER] + _students() + [_row("", "", "TOTAL")]
    assert sheet_footer.footer_start_index(vals) == 3
    assert GoogleSheetsTracker._footer_row_index(vals) == 3
    header = vals[0]
    assert GoogleSheetsTracker._find_last_student_row(vals, header, 3) == 3
    # a student literally named TOTAL with a Roll No is still a student
    assert not sheet_footer.is_total_row(_row("", "7", "TOTAL"), HEADER)


def test_roster_sync_inserts_above_total_row():
    tracker = GoogleSheetsTracker()
    tracker.client = MagicMock()
    prod_ss, test_ss = MagicMock(), MagicMock()
    tracker.client.open_by_key.side_effect = lambda k: prod_ss if k == "P" else test_ss
    prod_ws, test_ws = MagicMock(), MagicMock()
    test_ws.id = 5
    prod_ss.worksheet.return_value, test_ss.worksheet.return_value = prod_ws, test_ws
    prod_ws.get_all_values.return_value = [
        ["Roll No", "Name", "Section 2026", "Leetcode ID"],
        ["1", "Alice", "A", "alice"], ["2", "Cara", "A", "cara"],
    ]
    test_header = ["Sr No", "Roll No", "Name", "Section 2026", "Leetcode ID"]
    test_ws.get_all_values.return_value = [
        test_header, ["1", "1", "Alice", "A", "alice"], ["", "", "TOTAL", "", ""], [],
    ]
    test_ws.get.return_value = [["1"]]
    with patch("leetcode_tracker.tracker.ID_SYNC_PAIRS", [("P", "T", "X", "T")]), \
            patch.object(tracker, "sync_leetcode_ids"):
        tracker.sync_student_roster()
    rng = test_ws.spreadsheet.batch_update.call_args[0][0]["requests"][0]["insertDimension"]["range"]
    assert (rng["startIndex"], rng["endIndex"]) == (2, 3)  # directly below Alice, TOTAL pushed down


def _process(vals, stats, now_utc, start_ts=None):
    tracker = GoogleSheetsTracker()
    client = MagicMock()
    client.get_username.side_effect = lambda u: u.strip()
    client.fetch_stats_batch.return_value = {"alice": stats}
    ws = MagicMock()
    ws.title = "Leetcode Tracker"
    ws.get_all_values.return_value = vals
    start = start_ts if start_ts is not None else int(datetime(2027, 1, 4, tzinfo=config.IST).timestamp())
    with patch.object(GoogleSheetsTracker, "detect_semester_anchor", return_value=(start, start)), \
            patch("leetcode_tracker.tracker.datetime") as mock_dt:
        mock_dt.now.return_value = now_utc
        tracker.process_sheet(ws, client, "ss")
    return ws


def _lc_header():
    return ["Roll No", "Name", "LeetCode ID", "Weekly Activity Status", "Semester Status", "Final Count", "Week 1"]


def _alice_vals():
    return [_lc_header(), ["101", "Alice", "alice", "NOT_STARTED", "NOT_STARTED", "10", "0"]]


def test_process_sheet_skips_total_and_footer_rows():
    vals = _alice_vals() + [
        ["", "TOTAL", "alice", "", "", "", ""],  # TOTAL row, even with a stray ID, is not a student
        [], ["STATUS", "COUNT"], ["ACTIVE", "x"],
    ]
    stats = LeetCodeStats(counts={"All": 12}, last_submission=datetime(2027, 1, 20, tzinfo=timezone.utc))
    ws = _process(vals, stats, datetime(2027, 1, 20, 12, tzinfo=timezone.utc))
    written = {u["range"] for u in ws.batch_update.call_args_list[0][0][0]}
    assert written and all(r[1:] == "2" for r in written), written


def test_no_week_writes_before_start_but_baseline_updates():
    stats = LeetCodeStats(counts={"All": 15}, last_submission=datetime(2026, 12, 30, tzinfo=timezone.utc))
    ws = _process(_alice_vals(), stats, datetime(2026, 12, 30, 12, tzinfo=timezone.utc))
    ranges = {u["range"]: u["values"][0][0] for u in ws.batch_update.call_args_list[0][0][0]}
    assert "G2" not in ranges  # Week 1
    assert ranges["F2"] == 15 and ranges["D2"] == "NOT_STARTED"


def test_week_one_written_after_start():
    vals = _alice_vals()
    vals[1][3:5] = ["ACTIVE", "ACTIVE"]
    stats = LeetCodeStats(counts={"All": 13}, last_submission=datetime(2027, 1, 7, tzinfo=timezone.utc))
    ws = _process(vals, stats, datetime(2027, 1, 7, 12, tzinfo=timezone.utc))
    ranges = {u["range"]: u["values"][0][0] for u in ws.batch_update.call_args_list[0][0][0]}
    assert ranges["G2"] == 3


def test_summary_failure_does_not_abort_sync():
    vals = _alice_vals()
    vals[0].insert(6, "Overall Problems Solved")
    for r in vals[1:]:
        r.insert(6, "")
    stats = LeetCodeStats(counts={"All": 13}, last_submission=datetime(2027, 1, 7, tzinfo=timezone.utc))
    tracker = GoogleSheetsTracker()
    client = MagicMock()
    client.get_username.side_effect = lambda u: u
    client.fetch_stats_batch.return_value = {"alice": stats}
    ws = MagicMock()
    ws.title = "Leetcode Tracker"
    ws.get_all_values.return_value = vals
    ws.row_count, ws.col_count = 100, 20
    ws.batch_update.side_effect = [None, RuntimeError("boom")]
    start = int(datetime(2027, 1, 4, tzinfo=config.IST).timestamp())
    with patch.object(GoogleSheetsTracker, "detect_semester_anchor", return_value=(start, start)):
        tracker.process_sheet(ws, client, "ss")  # must not raise
    assert ws.batch_update.call_count == 2
    assert ws.batch_update.call_args[1] == {"value_input_option": "USER_ENTERED"}


def test_week_start_monday_with_jan_4_2027_anchor_and_week_22_end():
    sched = config.build_semester_schedule({"WEEK_START_DAY": "monday", "TRACKING_START_DATE": "2027-01-04"})
    anchor = sched["anchors"]["4th Semester"]
    assert anchor == int(datetime(2027, 1, 4, tzinfo=config.IST).timestamp())
    week_22_end = anchor + 22 * 7 * 86400
    assert week_22_end == int(datetime(2027, 6, 7, tzinfo=config.IST).timestamp())  # Sunday 6 June 23:59:59 ends it


def test_apply_summary_adds_rows_before_writing_when_grid_too_small():
    vals = _production()
    needed = max(gspread.utils.a1_to_rowcol(u["range"].rpartition(":")[2])[0]
                 for u in sheet_footer.build_summary_updates(vals))
    ws = MagicMock()
    ws.row_count, ws.col_count = needed - 2, WIDTH
    order = []
    ws.add_rows.side_effect = lambda n: order.append(("add_rows", n))
    ws.batch_update.side_effect = lambda *a, **k: order.append(("batch_update",))
    assert sheet_footer.apply_summary(ws, vals)
    assert order == [("add_rows", 2), ("batch_update",)]
    ws.add_cols.assert_not_called()


def test_apply_summary_leaves_grid_alone_when_big_enough():
    ws = MagicMock()
    ws.row_count, ws.col_count = 1000, 50
    assert sheet_footer.apply_summary(ws, _production())
    ws.add_rows.assert_not_called()
    ws.add_cols.assert_not_called()


def _touched(updates):
    cells = set()
    for u in updates:
        start, _, end = u["range"].partition(":")
        r0, c0 = gspread.utils.a1_to_rowcol(start)
        r1, c1 = gspread.utils.a1_to_rowcol(end or start)
        cells |= {(r, c) for r in range(r0, r1 + 1) for c in range(c0, c1 + 1)}
    return cells


def test_student_typed_below_total_is_never_blanked_and_footer_write_skipped():
    vals = _production() + [_row("", "999", "Zed", "ACTIVE", "ACTIVE", "7")]
    zed_row = len(vals)
    updates = sheet_footer.build_summary_updates(vals)
    assert not any(r == zed_row for r, _ in _touched(updates))
    assert {c for _, c in _touched(updates)} == {10}  # only the Overall column: no TOTAL / footer write
    assert _cell(_apply(vals, updates), "J2") == "=SUM(K2:M2)"


def test_bottom_student_with_roll_but_blank_name_is_not_overwritten_by_total():
    vals = [HEADER] + _students() + [_row("", "103", "", "ACTIVE", "ACTIVE")] + _production()[3:]
    grid = _apply(vals, sheet_footer.build_summary_updates(vals))
    assert _cell(grid, "B4") == "103" and _cell(grid, "F4") == ""
    assert _cell(grid, "C5") == "TOTAL" and _cell(grid, "F5") == "=SUM(F2:F4)"
    assert sheet_footer.footer_start_index(vals) >= 4


def test_footer_header_and_count_rows_stay_footer_not_students():
    vals = _production()
    vals[6][1] = "COUNT"  # STATUS|COUNT row keeps 'COUNT' in the Roll No column
    vals[7][1] = "12"
    assert sheet_footer.last_student_row(vals, HEADER, sheet_footer.footer_start_index(vals)) == 3


def test_sequence_anchor_resized_to_student_count():
    vals = _production()
    ws = MagicMock()
    ws.row_count, ws.col_count = 1000, 50
    ws.get.return_value = [["=SEQUENCE(1)"]]
    sheet_footer.apply_summary(ws, vals)
    ws.get.assert_called_with("A2", value_render_option="FORMULA")
    sent = ws.batch_update.call_args[0][0]
    assert {"range": "A2", "values": [["=SEQUENCE(2)"]]} in sent


def test_static_sr_no_left_alone():
    ws = MagicMock()
    ws.row_count, ws.col_count = 1000, 50
    ws.get.return_value = [["1"]]
    sheet_footer.apply_summary(ws, _production())
    assert all(u["range"] != "A2" for u in ws.batch_update.call_args[0][0])


def test_total_row_name_column_prefers_full_name():
    header = ["Roll No", "Full Name", "Name"]
    assert sheet_footer.is_total_row(["", "TOTAL", ""], header)
    assert not sheet_footer.is_total_row(["", "", "TOTAL"], header)


def test_overall_formula_uses_explicit_columns_when_not_contiguous():
    assert sheet_footer.overall_formulas([11, 13], 2, 2) == [["=SUM(K2,M2)"]]


def test_summary_written_even_when_no_student_has_leetcode_id():
    tracker = GoogleSheetsTracker()
    ws = MagicMock()
    ws.title = "Leetcode Tracker"
    ws.row_count, ws.col_count = 100, 20
    header = ["Roll No", "Name", "Leetcode ID", "Weekly Activity Status", "Final Count",
              "Overall Problems Solved", "Week 1"]
    ws.get_all_values.return_value = [header, ["1", "Alice", "", "", "", "", ""]]
    tracker.process_sheet(ws, MagicMock(get_username=lambda x: ""), "ss")
    assert ws.batch_update.call_args[0][0] == [{"range": "F2:F2", "values": [["=SUM(G2:G2)"]]}]
