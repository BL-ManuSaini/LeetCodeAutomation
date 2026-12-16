"""Pure roster-diffing logic for syncing student info from Production to Test sheets.

No gspread/I-O here by design - see CLAUDE.md testing conventions. All matching is
keyed by Roll No, with Name-based rename detection to distinguish a genuine typo'd
Roll No (correct in place, preserve existing row/stats) from a truly orphaned Test
row (flagged for manual review, never auto-deleted).
"""

from dataclasses import dataclass, field
from typing import Dict, List, Optional

ID_HEADER_ALIASES = ["Leetcode ID", "Leetcode Id", "LeetCode ID", "LeetCode Id"]
NAME_HEADER = "Name"
SECTION_HEADER = "Section 2026"
ROLL_HEADER = "Roll No"


def _norm_name(name: str) -> str:
    return " ".join(name.strip().lower().split())


def _find_id_col(header: List[str]) -> Optional[int]:
    for i, h in enumerate(header):
        if h in ID_HEADER_ALIASES:
            return i
    return None


def _get(row: List[str], idx: Optional[int]) -> str:
    if idx is None or len(row) <= idx:
        return ""
    return row[idx].strip()


@dataclass
class FieldUpdate:
    row: int  # 1-indexed Test sheet row
    column: str  # header name in the Test sheet
    value: str


@dataclass
class RowCreate:
    roll_no: str
    name: str
    section: str
    leetcode_id: str


@dataclass
class RollRename:
    row: int  # 1-indexed Test sheet row to correct in place
    old_roll: str
    new_roll: str
    name: str


@dataclass
class OrphanRow:
    row: int  # 1-indexed Test sheet row
    roll_no: str
    name: str


@dataclass
class RosterDiff:
    field_updates: List[FieldUpdate] = field(default_factory=list)
    creates: List[RowCreate] = field(default_factory=list)
    renames: List[RollRename] = field(default_factory=list)
    orphans: List[OrphanRow] = field(default_factory=list)


def compute_roster_diff(
    prod_rows: List[List[str]],
    prod_header: List[str],
    test_rows: List[List[str]],
    test_header: List[str],
) -> RosterDiff:
    """Diff Production vs Test student rows, keyed by Roll No.

    ``prod_rows``/``test_rows`` are the data rows only (no header), 1:1 with their
    physical position - ``test_rows`` must already exclude any trailing
    summary/footer rows (e.g. the ``STATUS``/``Week N Report`` block) so a footer
    row is never mistaken for student data.

    Behavior:
    - Rows matched by Roll No: queue a ``FieldUpdate`` for Name/Section/LeetCode ID
      whenever Production's value differs from Test's (and Production's isn't blank).
    - Production rows missing from Test are first checked against orphaned Test rows
      by exact (normalized) Name match - a unique match is treated as a Roll No typo
      and queued as a ``RollRename`` (corrects in place, preserving the existing row's
      history) rather than a delete+create.
    - Remaining missing Production rows become ``RowCreate`` entries, skipping rows
      with both a blank Name and a blank LeetCode ID (spreadsheet artifacts, not real
      students).
    - Remaining extra Test rows (no Production match at all, not resolved by a
      rename) become ``OrphanRow`` entries - flagged for manual review, never deleted.
    """
    diff = RosterDiff()

    p_roll_i = prod_header.index(ROLL_HEADER)
    p_name_i = prod_header.index(NAME_HEADER) if NAME_HEADER in prod_header else None
    p_sec_i = prod_header.index(SECTION_HEADER) if SECTION_HEADER in prod_header else None
    p_id_i = _find_id_col(prod_header)

    t_roll_i = test_header.index(ROLL_HEADER)
    t_name_i = test_header.index(NAME_HEADER) if NAME_HEADER in test_header else None
    t_sec_i = test_header.index(SECTION_HEADER) if SECTION_HEADER in test_header else None
    t_id_i = _find_id_col(test_header)

    prod_by_roll: Dict[str, List[str]] = {}
    for row in prod_rows:
        roll = _get(row, p_roll_i)
        if roll and roll not in prod_by_roll:
            prod_by_roll[roll] = row

    test_by_roll: Dict[str, int] = {}
    for i, row in enumerate(test_rows):
        roll = _get(row, t_roll_i)
        if roll and roll not in test_by_roll:
            test_by_roll[roll] = i

    prod_rolls = set(prod_by_roll)
    test_rolls = set(test_by_roll)

    for roll in prod_rolls & test_rolls:
        p_row = prod_by_roll[roll]
        t_idx = test_by_roll[roll]
        t_row = test_rows[t_idx]
        row_num = t_idx + 2  # +1 for header, +1 for 1-indexing

        if t_name_i is not None and p_name_i is not None:
            p_name = _get(p_row, p_name_i)
            if p_name and p_name != _get(t_row, t_name_i):
                diff.field_updates.append(FieldUpdate(row_num, NAME_HEADER, p_name))
        if t_sec_i is not None and p_sec_i is not None:
            p_sec = _get(p_row, p_sec_i)
            if p_sec and p_sec != _get(t_row, t_sec_i):
                diff.field_updates.append(FieldUpdate(row_num, SECTION_HEADER, p_sec))
        if t_id_i is not None and p_id_i is not None:
            p_id = _get(p_row, p_id_i)
            if p_id and p_id != _get(t_row, t_id_i):
                diff.field_updates.append(FieldUpdate(row_num, "LeetCode ID", p_id))

    missing_rolls = prod_rolls - test_rolls
    extra_rolls = test_rolls - prod_rolls

    missing_by_name: Dict[str, List[str]] = {}
    if p_name_i is not None:
        for roll in missing_rolls:
            name = _get(prod_by_roll[roll], p_name_i)
            if name:
                missing_by_name.setdefault(_norm_name(name), []).append(roll)

    renamed_targets = set()
    renamed_old_rolls = set()
    if t_name_i is not None:
        for roll in sorted(extra_rolls):
            t_idx = test_by_roll[roll]
            name = _get(test_rows[t_idx], t_name_i)
            if not name:
                continue
            candidates = missing_by_name.get(_norm_name(name), [])
            if len(candidates) == 1:
                new_roll = candidates[0]
                diff.renames.append(RollRename(t_idx + 2, roll, new_roll, name))
                renamed_targets.add(new_roll)
                renamed_old_rolls.add(roll)

    for roll in missing_rolls - renamed_targets:
        p_row = prod_by_roll[roll]
        name = _get(p_row, p_name_i)
        lc_id = _get(p_row, p_id_i)
        if not name and not lc_id:
            continue
        diff.creates.append(
            RowCreate(roll_no=roll, name=name, section=_get(p_row, p_sec_i), leetcode_id=lc_id)
        )

    for roll in extra_rolls - renamed_old_rolls:
        t_idx = test_by_roll[roll]
        diff.orphans.append(OrphanRow(t_idx + 2, roll, _get(test_rows[t_idx], t_name_i)))

    return diff
