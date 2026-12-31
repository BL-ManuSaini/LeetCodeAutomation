"""Summary cells of a tracker tab: Overall Problems Solved, TOTAL row and status footer.

Pure builders return gspread ``batch_update`` payloads; ``apply_summary`` is the only
function that touches a worksheet. Every column is located by header name.

- Every tracker tab: ``Overall Problems Solved`` = SUM of the Week columns, per student.
- Production tabs only (recognised by the STATUS / WEEKLY ACTIVITY footer): a TOTAL row
  right below the last student, and the two COUNTIF status tables below it.
- Averages tabs never get a TOTAL row or footer: Section Analytics reads their full
  columns, so any extra row would corrupt the averages.
"""

import logging
from typing import Dict, List, Optional, Tuple

import gspread

from leetcode_tracker.models import SheetLayout
from leetcode_tracker.roster_sync import _find_id_col

logger = logging.getLogger(__name__)

OVERALL_HEADER = "Overall Problems Solved"
TOTAL_LABEL = "TOTAL"
FOOTER_MARKER = "STATUS"
WEEKLY_TITLE = "WEEKLY ACTIVITY"
SEMESTER_TITLE = "SEMESTER ACTIVITY"
WEEKLY_STATUSES = ("ACTIVE", "INACTIVE", "INVALID", "NOT_STARTED")
SEMESTER_STATUSES = ("ACTIVE", "INVALID", "NOT_STARTED")

FOOTER_LABELS = {FOOTER_MARKER, WEEKLY_TITLE, SEMESTER_TITLE, *WEEKLY_STATUSES, *SEMESTER_STATUSES}

Cells = Dict[Tuple[int, int], str]  # (row, col), both 1-based


def col_letter(col: int) -> str:
    return gspread.utils.rowcol_to_a1(1, col).rstrip("0123456789")


def _col_a(row: List[str]) -> str:
    return row[0].strip() if row else ""


def name_index(header: List[str]) -> Optional[int]:
    """Name column, resolved like SheetLayout (Full Name preferred over Name)."""
    for title in ("Full Name", "Name"):
        if title in header:
            return header.index(title)
    return None


def _cell_at(row: List[str], idx: Optional[int]) -> str:
    return row[idx].strip() if idx is not None and len(row) > idx else ""


def is_total_row(row: List[str], header: List[str]) -> bool:
    """True for a TOTAL row: Name == "TOTAL" with a blank Roll No (never a student)."""
    name_i = name_index(header)
    if name_i is None or _cell_at(row, name_i) != TOTAL_LABEL:
        return False
    return not _cell_at(row, header.index("Roll No") if "Roll No" in header else None)


def is_summary_row(row: List[str], header: List[str]) -> bool:
    """TOTAL row, or a footer row: a footer label in column A with nothing beyond column B."""
    if is_total_row(row, header):
        return True
    return _col_a(row) in FOOTER_LABELS and not any(v.strip() for v in row[2:])


def is_student_row(row: List[str], header: List[str]) -> bool:
    """A student has a Roll No or a LeetCode ID and is not a summary row."""
    roll = _cell_at(row, header.index("Roll No") if "Roll No" in header else None)
    return bool(roll or _cell_at(row, _find_id_col(header))) and not is_summary_row(row, header)


def footer_start_index(vals: List[List[str]]) -> int:
    """0-indexed first row that is not a student: a TOTAL row or the STATUS block, else len(vals)."""
    header = [h.strip() for h in vals[0]] if vals else []
    for i, row in enumerate(vals):
        if _col_a(row) == FOOTER_MARKER or (i > 0 and is_total_row(row, header)):
            return i
    return len(vals)


def is_production_tab(vals: List[List[str]]) -> bool:
    """A tab carries the footer when column A holds a STATUS or WEEKLY ACTIVITY marker."""
    return any(_col_a(row) in (FOOTER_MARKER, WEEKLY_TITLE) for row in vals)


def last_student_row(vals: List[List[str]], header: List[str], footer_idx: int) -> int:
    """1-indexed sheet row of the last student (Roll No or LeetCode ID) before the footer.

    Falls back to the header row (1) when there are no student rows yet.
    """
    if "Roll No" not in header and _find_id_col(header) is None:
        return footer_idx  # cannot identify student rows; insert right before the footer
    last_idx = None
    for i in range(1, footer_idx):
        if is_student_row(vals[i], header):
            last_idx = i
    return (last_idx + 1) if last_idx is not None else 1


def has_stray_rows(vals: List[List[str]], header: List[str]) -> bool:
    """True when a non-summary row with a Roll No, Name or LeetCode ID sits at/after the footer start."""
    name_i, roll_i, id_i = name_index(header), header.index("Roll No") if "Roll No" in header else None, _find_id_col(header)
    for row in vals[footer_start_index(vals):]:
        if not is_summary_row(row, header) and any(_cell_at(row, i) for i in (name_i, roll_i, id_i)):
            return True
    return False


def overall_formulas(week_cols: List[int], first_row: int, last_row: int) -> List[List[str]]:
    """One SUM per student row over the Week N columns: a range if they are contiguous, else listed cells."""
    cols = sorted(week_cols)
    contiguous = cols[-1] - cols[0] + 1 == len(cols)
    rows = []
    for r in range(first_row, last_row + 1):
        if contiguous:
            rows.append([f"=SUM({col_letter(cols[0])}{r}:{col_letter(cols[-1])}{r})"])
        else:
            rows.append(["=SUM(" + ",".join(f"{col_letter(c)}{r}" for c in cols) + ")"])
    return rows


def column_sum(col: int, last_row: int) -> str:
    letter = col_letter(col)
    return f"=SUM({letter}2:{letter}{last_row})"


def status_count(status_col: int, last_row: int, status: str) -> str:
    letter = col_letter(status_col)
    return f'=COUNTIF({letter}2:{letter}{last_row},"{status}")'


def total_row_cells(row: int, name_col: int, sum_cols: List[int], last_row: int) -> Cells:
    cells: Cells = {(row, name_col): TOTAL_LABEL}
    for col in sum_cols:
        cells[(row, col)] = column_sum(col, last_row)
    return cells


def footer_cells(first_row: int, weekly_col: Optional[int], semester_col: Optional[int], last_row: int) -> Cells:
    """Weekly then Semester status tables (title, STATUS|COUNT header, one row per status)."""
    cells: Cells = {}
    row = first_row
    for title, col, statuses in (
        (WEEKLY_TITLE, weekly_col, WEEKLY_STATUSES),
        (SEMESTER_TITLE, semester_col, SEMESTER_STATUSES),
    ):
        if col:
            cells[(row, 1)] = title
            cells[(row + 1, 1)], cells[(row + 1, 2)] = FOOTER_MARKER, "COUNT"
            for k, status in enumerate(statuses):
                cells[(row + 2 + k, 1)] = status
                cells[(row + 2 + k, 2)] = status_count(col, last_row, status)
            row += len(statuses) + 3  # title + header + rows + one blank row
    return cells


def stale_blanks(vals: List[List[str]], header: List[str], keep: Cells, columns: List[int]) -> Cells:
    """Blank old summary-row cells (TOTAL row, footer rows) in the columns the summary writes, unless rewritten."""
    blanks: Cells = {}
    for i in range(footer_start_index(vals), len(vals)):
        if not is_summary_row(vals[i], header):
            continue
        for col in columns:
            if _cell_at(vals[i], col - 1) and (i + 1, col) not in keep:
                blanks[(i + 1, col)] = ""
    return blanks


def cells_to_updates(cells: Cells) -> List[dict]:
    """Group cells into one batch_update entry per horizontal run of adjacent columns."""
    by_row: Dict[int, Dict[int, str]] = {}
    for (r, c), v in cells.items():
        by_row.setdefault(r, {})[c] = v
    updates = []
    for r in sorted(by_row):
        cols = sorted(by_row[r])
        run = [cols[0]]
        for c in cols[1:] + [None]:
            if c is not None and c == run[-1] + 1:
                run.append(c)
                continue
            a1_first = gspread.utils.rowcol_to_a1(r, run[0])
            a1_last = gspread.utils.rowcol_to_a1(r, run[-1])
            updates.append({
                "range": a1_first if len(run) == 1 else f"{a1_first}:{a1_last}",
                "values": [[by_row[r][k] for k in run]],
            })
            run = [c]
    return updates


def build_summary_updates(vals: List[List[str]], sr_formula: str = "") -> List[dict]:
    """All summary writes for one tab, computed from its current values (empty if nothing applies).

    ``sr_formula`` is the current A2-style Sr No cell formula; a ``=SEQUENCE(n)`` anchor is resized
    to the student count on production tabs. Static Sr No numbers are left alone.
    """
    if not vals:
        return []
    header = [h.strip() for h in vals[0]]
    layout = SheetLayout.detect(header)
    last = last_student_row(vals, header, footer_start_index(vals))
    if last < 2:
        return []

    updates: List[dict] = []
    overall_col = header.index(OVERALL_HEADER) + 1 if OVERALL_HEADER in header else None
    week_cols = sorted(layout.week_cols.values())
    if overall_col and week_cols:
        updates.append({
            "range": f"{col_letter(overall_col)}2:{col_letter(overall_col)}{last}",
            "values": overall_formulas(week_cols, 2, last),
        })

    if not (is_production_tab(vals) and layout.name_col):
        return updates
    if has_stray_rows(vals, header):
        logger.error("    Student row found below the TOTAL/footer; TOTAL row and footer left untouched.")
        return updates

    if "Sr No" in header and str(sr_formula).strip().upper().startswith("=SEQUENCE("):
        updates.append({
            "range": gspread.utils.rowcol_to_a1(2, header.index("Sr No") + 1),
            "values": [[f"=SEQUENCE({last - 1})"]],
        })
    sum_cols = [c for c in (layout.easy_col, layout.med_col, layout.hard_col, layout.count_col, overall_col) if c]
    sum_cols += week_cols
    cells = total_row_cells(last + 1, layout.name_col, sum_cols, last)
    cells.update(footer_cells(last + 3, layout.status_col, layout.semester_status_col, last))
    cells.update(stale_blanks(vals, header, cells, sorted({1, 2, layout.name_col, *sum_cols})))
    updates.extend(cells_to_updates(cells))
    return updates


def apply_summary(ws, vals: List[List[str]]) -> bool:
    """Write the summary cells in one batch call, growing the grid first if the footer needs more rows/cols. Returns True when anything was written."""
    header = [h.strip() for h in vals[0]] if vals else []
    sr_formula = ""
    if "Sr No" in header and is_production_tab(vals):
        got = ws.get(gspread.utils.rowcol_to_a1(2, header.index("Sr No") + 1), value_render_option="FORMULA")
        sr_formula = got[0][0] if got and got[0] else ""
    updates = build_summary_updates(vals, sr_formula)
    if not updates:
        return False
    max_row = max_col = 0
    for u in updates:
        row, col = gspread.utils.a1_to_rowcol(u["range"].rpartition(":")[2])
        max_row, max_col = max(max_row, row), max(max_col, col)
    if max_row > ws.row_count:
        ws.add_rows(max_row - ws.row_count)
    if max_col > ws.col_count:
        ws.add_cols(max_col - ws.col_count)
    ws.batch_update(updates, value_input_option="USER_ENTERED")
    return True
