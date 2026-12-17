import pytest

from leetcode_tracker.section_analytics import (
    AVERAGES_TITLE,
    CHART_STRIDE_ROWS,
    MEDIANS_TITLE,
    OVERALL_LABEL,
    TREND_TITLE,
    SemesterSource,
    build_analytics_rows,
    build_semester_block,
    chart_requests,
    col_letter,
    ensure_tracker_header,
    extract_sections,
    semester_label,
    week_columns,
)

HEADER = (
    "Sr No", "Roll No", "Name", "Section 2026", "LeetCode ID", "Weekly Activity Status",
    "Semester Status", "Easy", "Medium", "Hard", "Final Count", "Week 1", "Week 2", "Week 3",
    "Overall Problems Solved",
)  # Section = D (4), Final Count = K (11), Weeks = L..N (12..14)


def src(tab="4th Sem Tracker", sections=("AL", "AM")):
    return SemesterSource(tab=tab, sections=sections, header=HEADER)


class FakeWorksheet:
    def __init__(self, row1, col_count=26):
        self._row1 = row1
        self.col_count = col_count
        self.updates = []
        self.added_cols = 0

    def row_values(self, _row):
        return self._row1

    def add_cols(self, n):
        self.added_cols += n
        self.col_count += n

    def update(self, values, rng):
        self.updates.append((values, rng))


@pytest.mark.parametrize("col,expected", [(1, "A"), (26, "Z"), (27, "AA"), (34, "AH"), (52, "AZ"), (53, "BA")])
def test_col_letter(col, expected):
    assert col_letter(col) == expected


def test_col_letter_rejects_zero():
    with pytest.raises(ValueError, match=">= 1"):
        col_letter(0)


@pytest.mark.parametrize("tab,expected", [
    ("4th Sem Tracker", "4TH SEMESTER (2ND YEAR) SECTION ANALYTICS"),
    ("6th Sem Tracker", "6TH SEMESTER (3RD YEAR) SECTION ANALYTICS"),
    ("3rd Sem Tracker", "3RD SEMESTER (2ND YEAR) SECTION ANALYTICS"),
    ("1st Sem Tracker", "1ST SEMESTER (1ST YEAR) SECTION ANALYTICS"),
    ("Tracker", "TRACKER SECTION ANALYTICS"),
])
def test_semester_label(tab, expected):
    assert semester_label(tab) == expected


def test_week_columns_in_week_order():
    assert week_columns(HEADER) == [(1, 12), (2, 13), (3, 14)]


def test_extract_sections_sorted_distinct_and_skips_footer_and_blanks():
    vals = [
        list(HEADER),
        ["1", "101", "A", "AM"],
        ["2", "102", "B", "AL"],
        ["3", "103", "C", "AM"],
        ["4", "104", "D", ""],          # no section
        ["5", "", "E", "ZZ"],           # no roll no
        ["STATUS", "COUNT", "", "XX"],  # footer starts here
        ["ACTIVE", "5", "", "YY"],
    ]
    assert extract_sections(vals) == ("AL", "AM")


def test_extract_sections_empty_sheet():
    assert extract_sections([]) == ()


def test_extract_sections_requires_headers():
    with pytest.raises(ValueError, match="Section 2026"):
        extract_sections([["Sr No", "Roll No"]])


def test_block_row_positions():
    rows, lay = build_semester_block(src(), start_row=1)
    assert (lay.title_row, lay.avg_title_row, lay.avg_header_row) == (1, 3, 4)
    assert (lay.avg_first_row, lay.avg_overall_row) == (5, 7)
    assert (lay.med_title_row, lay.med_header_row, lay.med_first_row, lay.med_overall_row) == (9, 10, 11, 13)
    assert lay.section_count == 2 and lay.week_count == 3
    assert (lay.trend_header_row, lay.trend_last_row) == (16, 19)
    assert len(rows) == lay.last_row == 19  # rows list maps 1:1 onto sheet rows
    assert rows[0] == ["4TH SEMESTER (2ND YEAR) SECTION ANALYTICS"]
    assert rows[2] == [AVERAGES_TITLE] and rows[8] == [MEDIANS_TITLE]
    assert rows[3] == ["Section", "Student Count", "Final Count (Avg)", "Week 1", "Week 2", "Week 3"]
    assert rows[9] == ["Section", "Student Count", "Final Count (Median)", "Week 1", "Week 2", "Week 3"]
    assert [r[0] for r in rows[4:7]] == ["AL", "AM", OVERALL_LABEL]


def test_average_row_formulas_reference_tracker_columns():
    rows, _ = build_semester_block(src(), start_row=1)
    al = rows[4]
    assert al[1] == "=COUNTIFS('4th Sem Tracker'!$D$2:$D,$A5)"
    assert al[2] == (
        "=IFERROR(ROUND(AVERAGEIFS('4th Sem Tracker'!$K$2:$K,'4th Sem Tracker'!$D$2:$D,$A5),2),\"\")"
    )
    assert al[3].startswith("=IFERROR(ROUND(AVERAGEIFS('4th Sem Tracker'!$L$2:$L,")
    assert al[5].startswith("=IFERROR(ROUND(AVERAGEIFS('4th Sem Tracker'!$N$2:$N,")


def test_overall_rows_cover_only_listed_sections():
    rows, _ = build_semester_block(src(), start_row=1)
    avg_overall, med_overall = rows[6], rows[12]
    assert avg_overall[1] == "=SUM(B5:B6)"
    assert "MATCH('4th Sem Tracker'!$D$2:$D,$A$5:$A$6,0)" in avg_overall[2]
    assert avg_overall[2].startswith("=IFERROR(ROUND(AVERAGE(FILTER(")
    assert med_overall[1] == "=B7"
    assert "MATCH('4th Sem Tracker'!$D$2:$D,$A$11:$A$12,0)" in med_overall[2]
    assert med_overall[2].startswith("=IFERROR(MEDIAN(FILTER(")


def test_median_row_formula_filters_numbers_of_its_section():
    rows, _ = build_semester_block(src(), start_row=1)
    am_median = rows[11]
    assert am_median[0] == "AM" and am_median[1] == "=B6"
    assert am_median[2] == (
        "=IFERROR(MEDIAN(FILTER('4th Sem Tracker'!$K$2:$K,'4th Sem Tracker'!$D$2:$D=$A12,"
        "ISNUMBER('4th Sem Tracker'!$K$2:$K))),\"\")"
    )


def test_tab_names_with_quotes_are_escaped():
    rows, _ = build_semester_block(src(tab="Bob's Tracker"), start_row=1)
    assert "'Bob''s Tracker'!$D$2:$D" in rows[4][1]


def test_block_requires_sections_and_columns():
    with pytest.raises(ValueError, match="no sections"):
        build_semester_block(src(sections=()), start_row=1)
    bad = SemesterSource(tab="T", sections=("AL",), header=("Roll No", "Section 2026"))
    with pytest.raises(ValueError, match="Final Count"):
        build_semester_block(bad, start_row=1)


def test_semesters_stack_vertically_with_gap():
    rows, layouts = build_analytics_rows([src(), src(tab="6th Sem Tracker", sections=("AB",))])
    first, second = layouts
    assert second.title_row == first.last_row + 3  # two blank rows between blocks
    assert rows[second.title_row - 1] == ["6TH SEMESTER (3RD YEAR) SECTION ANALYTICS"]
    assert len(rows) == second.last_row


def test_charts_sit_below_all_tables_in_column_a():
    _, layouts = build_analytics_rows([src(), src(tab="6th Sem Tracker", sections=("AB",))])
    reqs = chart_requests(42, layouts)
    assert len(reqs) == 4  # final-count + weekly trend per semester
    anchors = [r["addChart"]["chart"]["position"]["overlayPosition"]["anchorCell"] for r in reqs]
    last_table_row = layouts[-1].last_row
    assert all(a["columnIndex"] == 0 and a["sheetId"] == 42 for a in anchors)
    assert anchors[0]["rowIndex"] >= last_table_row  # 0-indexed, so strictly below the last table row
    assert [a["rowIndex"] - anchors[0]["rowIndex"] for a in anchors] == [0, 23, 46, 69]
    assert CHART_STRIDE_ROWS == 23


def test_trend_table_links_weeks_to_average_rows():
    rows, lay = build_semester_block(src(), start_row=1)
    assert rows[14] == [TREND_TITLE]
    assert rows[15] == ["Week", "AL", "AM", OVERALL_LABEL]
    assert rows[16] == ["Week 1", "=D5", "=D6", "=D7"]
    assert rows[18] == ["Week 3", "=F5", "=F6", "=F7"]


def test_block_without_week_columns_has_no_trend_table():
    header = tuple(h for h in HEADER if not h.startswith("Week"))
    rows, lay = build_semester_block(SemesterSource("4th Sem Tracker", ("AL",), header), start_row=1)
    assert lay.trend_header_row == 0 and lay.last_row == lay.med_overall_row == len(rows)
    assert len(chart_requests(1, [lay])) == 1  # only the final-count chart


def _sources(series_or_domain):
    (only,) = series_or_domain["sourceRange"]["sources"]
    return (only["startRowIndex"], only["endRowIndex"], only["startColumnIndex"], only["endColumnIndex"])


def test_final_count_chart_ranges():
    _, layouts = build_analytics_rows([src()])
    spec = chart_requests(7, layouts)[0]["addChart"]["chart"]["spec"]["basicChart"]
    assert spec["chartType"] == "COLUMN" and spec["headerCount"] == 1
    assert _sources(spec["domains"][0]["domain"]) == (3, 6, 0, 1)   # A4:A6 (header + 2 sections)
    assert _sources(spec["series"][0]["series"]) == (3, 6, 2, 3)    # C4:C6 averages
    assert _sources(spec["series"][1]["series"]) == (9, 12, 2, 3)   # C10:C12 medians


def test_weekly_chart_reads_trend_table_one_series_per_section_plus_overall():
    _, layouts = build_analytics_rows([src()])
    spec = chart_requests(7, layouts)[1]["addChart"]["chart"]["spec"]["basicChart"]
    assert spec["chartType"] == "LINE"
    assert _sources(spec["domains"][0]["domain"]) == (15, 19, 0, 1)  # A16:A19
    assert [_sources(x["series"]) for x in spec["series"]] == [
        (15, 19, 1, 2), (15, 19, 2, 3), (15, 19, 3, 4),               # AL, AM, OVERALL
    ]


def test_chart_requests_empty_without_layouts():
    assert chart_requests(1, []) == []


def test_ensure_header_seeds_empty_tab_and_widens_grid():
    ws = FakeWorksheet(row1=[], col_count=10)
    assert ensure_tracker_header(ws, list(HEADER) + ["", ""]) is True
    assert ws.added_cols == 5
    assert ws.updates == [([list(HEADER)], "A1:O1")]


def test_ensure_header_leaves_existing_header_alone():
    ws = FakeWorksheet(row1=["Sr No", "Roll No"])
    assert ensure_tracker_header(ws, HEADER) is False
    assert ws.updates == []


def test_ensure_header_rejects_empty_production_header():
    with pytest.raises(ValueError, match="empty"):
        ensure_tracker_header(FakeWorksheet(row1=[""]), ["", " "])
