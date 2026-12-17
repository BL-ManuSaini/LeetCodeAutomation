"""Builds the 'Section Analytics' tab of the combined averages spreadsheet.

For each semester tracker tab it lays out an AVERAGES SUMMARY and a MEDIANS SUMMARY
(one row per section plus an OVERALL row), computed by live formulas that read the
tracker tab, so the tab stays current as the daily sync fills in counts. All charts
are anchored below the last table, stacked vertically.
"""

import re
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Tuple

from leetcode_tracker.models import SheetLayout

ANALYTICS_TAB = "Section Analytics"
SECTION_HEADER = "Section 2026"
ROLL_HEADER = "Roll No"
FINAL_COUNT_HEADER = "Final Count"
OVERALL_LABEL = "OVERALL (COHORT)"
AVERAGES_TITLE = "AVERAGES SUMMARY"
MEDIANS_TITLE = "MEDIANS SUMMARY"
TREND_TITLE = "WEEKLY TREND (AVERAGE PROBLEMS SOLVED PER STUDENT)"
FOOTER_MARKER = "STATUS"

FIRST_DATA_ROW = 2  # tracker tabs: row 1 is the header
GAP_BETWEEN_SEMESTERS = 2
CHART_GAP_ROWS = 2
CHART_WIDTH_PX = 1100
CHART_HEIGHT_PX = 420
CHART_STRIDE_ROWS = 23  # default row height is 21px; 420px plus breathing room


@dataclass(frozen=True)
class SemesterSource:
    """One tracker tab to summarise."""

    tab: str
    sections: Tuple[str, ...]
    header: Tuple[str, ...]


@dataclass(frozen=True)
class BlockLayout:
    """1-indexed row positions of one semester's tables on the analytics tab."""

    tab: str
    title_row: int
    avg_title_row: int
    avg_header_row: int
    avg_first_row: int
    avg_overall_row: int
    med_title_row: int
    med_header_row: int
    med_first_row: int
    med_overall_row: int
    week_count: int
    trend_header_row: int = 0  # 0 when the tracker has no week columns
    trend_last_row: int = 0

    @property
    def last_row(self) -> int:
        return self.trend_last_row or self.med_overall_row

    @property
    def section_count(self) -> int:
        return self.avg_overall_row - self.avg_first_row


def col_letter(col: int) -> str:
    """1-indexed column number to its A1 letter(s): 1 -> A, 27 -> AA."""
    if col < 1:
        raise ValueError(f"column must be >= 1, got {col}")
    letters = ""
    while col:
        col, rem = divmod(col - 1, 26)
        letters = chr(65 + rem) + letters
    return letters


def semester_label(tab: str) -> str:
    """'4th Sem Tracker' -> '4TH SEMESTER (2ND YEAR) SECTION ANALYTICS'."""
    match = re.search(r"(\d+)", tab)
    if not match:
        return f"{tab.upper()} SECTION ANALYTICS"
    sem = int(match.group(1))
    year = (sem + 1) // 2
    return f"{_ordinal(sem)} SEMESTER ({_ordinal(year)} YEAR) SECTION ANALYTICS"


def _ordinal(n: int) -> str:
    suffix = "TH" if 10 <= n % 100 <= 20 else {1: "ST", 2: "ND", 3: "RD"}.get(n % 10, "TH")
    return f"{n}{suffix}"


def _required_col(header: Sequence[str], name: str) -> int:
    cleaned = [h.strip() for h in header]
    if name not in cleaned:
        raise ValueError(f"tracker header has no '{name}' column")
    return cleaned.index(name) + 1


def week_columns(header: Sequence[str]) -> List[Tuple[int, int]]:
    """[(week_number, 1-indexed column), ...] in week order."""
    layout = SheetLayout.detect([h.strip() for h in header])
    return sorted(layout.week_cols.items())


def extract_sections(vals: Sequence[Sequence[str]]) -> Tuple[str, ...]:
    """Sorted distinct sections of student rows (Roll No and Section both set), footer excluded."""
    if not vals:
        return ()
    header = [h.strip() for h in vals[0]]
    if SECTION_HEADER not in header or ROLL_HEADER not in header:
        raise ValueError(f"tracker header needs '{ROLL_HEADER}' and '{SECTION_HEADER}'")
    sec_i, roll_i = header.index(SECTION_HEADER), header.index(ROLL_HEADER)
    sections = set()
    for row in vals[1:]:
        if row and row[0].strip() == FOOTER_MARKER:
            break
        sec = row[sec_i].strip() if len(row) > sec_i else ""
        roll = row[roll_i].strip() if len(row) > roll_i else ""
        if sec and roll:
            sections.add(sec)
    return tuple(sorted(sections))


def ensure_tracker_header(ws, prod_header: Sequence[str]) -> bool:
    """Seed an empty tracker tab with the production header so the roster sync can fill it.

    Returns True if the header was written; a tab that already has a header is left alone.
    """
    if any(cell.strip() for cell in ws.row_values(1)):
        return False
    header = [h.strip() for h in prod_header]
    while header and not header[-1]:
        header.pop()
    if not header:
        raise ValueError("production header is empty")
    if ws.col_count < len(header):
        ws.add_cols(len(header) - ws.col_count)
    ws.update([header], f"A1:{col_letter(len(header))}1")
    return True


def _quote(tab: str) -> str:
    return "'" + tab.replace("'", "''") + "'"


def _rng(tab: str, col: int) -> str:
    letter = col_letter(col)
    return f"{_quote(tab)}!${letter}${FIRST_DATA_ROW}:${letter}"


def _avg_formula(tab: str, sec_col: int, value_col: int, row: int) -> str:
    return (
        f'=IFERROR(ROUND(AVERAGEIFS({_rng(tab, value_col)},{_rng(tab, sec_col)},$A{row}),2),"")'
    )


def _median_formula(tab: str, sec_col: int, value_col: int, row: int) -> str:
    vals = _rng(tab, value_col)
    return f'=IFERROR(MEDIAN(FILTER({vals},{_rng(tab, sec_col)}=$A{row},ISNUMBER({vals}))),"")'


def _overall_formula(func: str, tab: str, sec_col: int, value_col: int, first: int, last: int) -> str:
    vals, secs = _rng(tab, value_col), _rng(tab, sec_col)
    in_sections = f"ISNUMBER(MATCH({secs},$A${first}:$A${last},0))"
    inner = f"{func}(FILTER({vals},{in_sections},ISNUMBER({vals})))"
    if func == "AVERAGE":
        inner = f"ROUND({inner},2)"
    return f'=IFERROR({inner},"")'


def build_semester_block(src: SemesterSource, start_row: int) -> Tuple[List[List[str]], BlockLayout]:
    """Rows (values and formulas) for one semester, starting at sheet row `start_row`."""
    if not src.sections:
        raise ValueError(f"no sections found for '{src.tab}'")
    sec_col = _required_col(src.header, SECTION_HEADER)
    final_col = _required_col(src.header, FINAL_COUNT_HEADER)
    weeks = week_columns(src.header)
    value_cols = [final_col] + [col for _, col in weeks]
    week_labels = [f"Week {n}" for n, _ in weeks]
    avg_header = ["Section", "Student Count", f"{FINAL_COUNT_HEADER} (Avg)"] + week_labels
    med_header = ["Section", "Student Count", f"{FINAL_COUNT_HEADER} (Median)"] + week_labels
    n = len(src.sections)

    title_row = start_row
    avg_title_row = title_row + 2
    avg_header_row = avg_title_row + 1
    avg_first_row = avg_header_row + 1
    avg_overall_row = avg_first_row + n
    med_title_row = avg_overall_row + 2
    med_header_row = med_title_row + 1
    med_first_row = med_header_row + 1
    med_overall_row = med_first_row + n

    rows: List[List[str]] = [[semester_label(src.tab)], [], [AVERAGES_TITLE], avg_header]
    for i, section in enumerate(src.sections):
        r = avg_first_row + i
        count = f"=COUNTIFS({_rng(src.tab, sec_col)},$A{r})"
        rows.append([section, count] + [_avg_formula(src.tab, sec_col, c, r) for c in value_cols])
    rows.append(
        [OVERALL_LABEL, f"=SUM(B{avg_first_row}:B{avg_overall_row - 1})"]
        + [
            _overall_formula("AVERAGE", src.tab, sec_col, c, avg_first_row, avg_overall_row - 1)
            for c in value_cols
        ]
    )

    rows += [[], [MEDIANS_TITLE], med_header]
    for i, section in enumerate(src.sections):
        r = med_first_row + i
        rows.append(
            [section, f"=B{avg_first_row + i}"]
            + [_median_formula(src.tab, sec_col, c, r) for c in value_cols]
        )
    rows.append(
        [OVERALL_LABEL, f"=B{avg_overall_row}"]
        + [
            _overall_formula("MEDIAN", src.tab, sec_col, c, med_first_row, med_overall_row - 1)
            for c in value_cols
        ]
    )

    trend_header_row = trend_last_row = 0
    if weeks:
        # Weeks as rows, sections as columns: the contiguous shape a line chart needs.
        trend_title_row = med_overall_row + 2
        trend_header_row = trend_title_row + 1
        trend_last_row = trend_header_row + len(weeks)
        avg_rows = list(range(avg_first_row, avg_overall_row + 1))
        rows += [[], [TREND_TITLE], ["Week"] + list(src.sections) + [OVERALL_LABEL]]
        for w, label in enumerate(week_labels):
            letter = col_letter(4 + w)
            rows.append([label] + [f"={letter}{r}" for r in avg_rows])

    layout = BlockLayout(
        tab=src.tab,
        title_row=title_row,
        avg_title_row=avg_title_row,
        avg_header_row=avg_header_row,
        avg_first_row=avg_first_row,
        avg_overall_row=avg_overall_row,
        med_title_row=med_title_row,
        med_header_row=med_header_row,
        med_first_row=med_first_row,
        med_overall_row=med_overall_row,
        week_count=len(weeks),
        trend_header_row=trend_header_row,
        trend_last_row=trend_last_row,
    )
    return rows, layout


def build_analytics_rows(sources: Sequence[SemesterSource]) -> Tuple[List[List[str]], List[BlockLayout]]:
    """All semesters stacked vertically, separated by blank rows."""
    rows: List[List[str]] = []
    layouts: List[BlockLayout] = []
    for src in sources:
        if rows:
            rows += [[] for _ in range(GAP_BETWEEN_SEMESTERS)]
        block, layout = build_semester_block(src, start_row=len(rows) + 1)
        rows += block
        layouts.append(layout)
    return rows, layouts


def _grid(sheet_id: int, row: int, col: int, end_row: Optional[int] = None, end_col: Optional[int] = None) -> Dict:
    """GridRange for 1-indexed inclusive row/col bounds."""
    return {
        "sheetId": sheet_id,
        "startRowIndex": row - 1,
        "endRowIndex": end_row if end_row is not None else row,
        "startColumnIndex": col - 1,
        "endColumnIndex": end_col if end_col is not None else col,
    }


def _short_name(tab: str) -> str:
    return tab.replace(" Tracker", "").strip()


def _column_source(sheet_id: int, first_row: int, last_row: int, col: int) -> Dict:
    return {"sourceRange": {"sources": [_grid(sheet_id, first_row, col, last_row, col)]}}


def _final_count_chart(sheet_id: int, lay: BlockLayout) -> Dict:
    """Clustered columns: average vs median Final Count per section (header rows label the legend)."""
    return {
        "title": f"{_short_name(lay.tab)}: Final Count by Section (Average vs Median)",
        "basicChart": {
            "chartType": "COLUMN",
            "legendPosition": "BOTTOM_LEGEND",
            "headerCount": 1,
            "axis": [
                {"position": "BOTTOM_AXIS", "title": "Section"},
                {"position": "LEFT_AXIS", "title": "Problems solved"},
            ],
            "domains": [{"domain": _column_source(sheet_id, lay.avg_header_row, lay.avg_overall_row - 1, 1)}],
            "series": [
                {"series": _column_source(sheet_id, lay.avg_header_row, lay.avg_overall_row - 1, 3),
                 "targetAxis": "LEFT_AXIS"},
                {"series": _column_source(sheet_id, lay.med_header_row, lay.med_overall_row - 1, 3),
                 "targetAxis": "LEFT_AXIS"},
            ],
        },
    }


def _weekly_trend_chart(sheet_id: int, lay: BlockLayout) -> Dict:
    """One line per section (and overall), read column-wise from the weekly trend table."""
    series_cols = range(2, 2 + lay.section_count + 1)  # sections, then OVERALL
    return {
        "title": f"{_short_name(lay.tab)}: Weekly Average Problems Solved by Section",
        "basicChart": {
            "chartType": "LINE",
            "legendPosition": "RIGHT_LEGEND",
            "headerCount": 1,
            "axis": [
                {"position": "BOTTOM_AXIS", "title": "Week"},
                {"position": "LEFT_AXIS", "title": "Average problems solved"},
            ],
            "domains": [{"domain": _column_source(sheet_id, lay.trend_header_row, lay.trend_last_row, 1)}],
            "series": [
                {"series": _column_source(sheet_id, lay.trend_header_row, lay.trend_last_row, c),
                 "targetAxis": "LEFT_AXIS"}
                for c in series_cols
            ],
        },
    }


def chart_requests(sheet_id: int, layouts: Sequence[BlockLayout]) -> List[Dict]:
    """addChart requests, all anchored in column A below the last table, stacked vertically."""
    if not layouts:
        return []
    specs = []
    for lay in layouts:
        specs.append(_final_count_chart(sheet_id, lay))
        if lay.week_count:
            specs.append(_weekly_trend_chart(sheet_id, lay))
    first_anchor = max(lay.last_row for lay in layouts) + CHART_GAP_ROWS  # 0-indexed row after the gap
    return [
        {"addChart": {"chart": {
            "spec": spec,
            "position": {"overlayPosition": {
                "anchorCell": {
                    "sheetId": sheet_id,
                    "rowIndex": first_anchor + i * CHART_STRIDE_ROWS,
                    "columnIndex": 0,
                },
                "widthPixels": CHART_WIDTH_PX,
                "heightPixels": CHART_HEIGHT_PX,
            }},
        }}}
        for i, spec in enumerate(specs)
    ]


def format_requests(sheet_id: int, layouts: Sequence[BlockLayout], width_cols: int) -> List[Dict]:
    """Bold titles, shaded table headers, bold OVERALL rows, wide Section column."""
    reqs: List[Dict] = []

    def bold(row: int, size: Optional[int] = None, bg: Optional[Dict] = None) -> Dict:
        fmt: Dict = {"textFormat": {"bold": True}}
        fields = "userEnteredFormat.textFormat.bold"
        if size:
            fmt["textFormat"]["fontSize"] = size
            fields += ",userEnteredFormat.textFormat.fontSize"
        if bg:
            fmt["backgroundColor"] = bg
            fields += ",userEnteredFormat.backgroundColor"
        return {"repeatCell": {
            "range": _grid(sheet_id, row, 1, row, width_cols),
            "cell": {"userEnteredFormat": fmt},
            "fields": fields,
        }}

    header_bg = {"red": 0.85, "green": 0.9, "blue": 0.97}
    for lay in layouts:
        reqs.append(bold(lay.title_row, size=13))
        for r in (lay.avg_title_row, lay.med_title_row, lay.avg_overall_row, lay.med_overall_row):
            reqs.append(bold(r))
        for r in (lay.avg_header_row, lay.med_header_row):
            reqs.append(bold(r, bg=header_bg))
        if lay.trend_header_row:
            reqs.append(bold(lay.trend_header_row - 1))
            reqs.append(bold(lay.trend_header_row, bg=header_bg))
    reqs.append({"updateDimensionProperties": {
        "range": {"sheetId": sheet_id, "dimension": "COLUMNS", "startIndex": 0, "endIndex": 1},
        "properties": {"pixelSize": 170},
        "fields": "pixelSize",
    }})
    return reqs
