from leetcode_tracker.roster_sync import compute_roster_diff


PROD_HEADER = ["Roll No", "Name", "Section 2026", "LeetCode ID"]
TEST_HEADER = ["Sr No", "Roll No", "Name", "Section 2026", "Leetcode ID"]


def test_field_update_for_matched_row():
    prod_rows = [["1", "Alice", "AA", "https://leetcode.com/u/alice/"]]
    test_rows = [["1", "1", "Alice", "OLD", "https://leetcode.com/u/alice_old/"]]

    diff = compute_roster_diff(prod_rows, PROD_HEADER, test_rows, TEST_HEADER)

    assert len(diff.field_updates) == 2
    by_col = {u.column: u.value for u in diff.field_updates}
    assert by_col["Section 2026"] == "AA"
    assert by_col["LeetCode ID"] == "https://leetcode.com/u/alice/"
    assert diff.creates == []
    assert diff.renames == []
    assert diff.orphans == []


def test_no_update_when_values_already_match():
    prod_rows = [["1", "Alice", "AA", "https://leetcode.com/u/alice/"]]
    test_rows = [["1", "1", "Alice", "AA", "https://leetcode.com/u/alice/"]]

    diff = compute_roster_diff(prod_rows, PROD_HEADER, test_rows, TEST_HEADER)

    assert diff.field_updates == []


def test_create_for_missing_student():
    prod_rows = [["1", "Alice", "AA", "https://leetcode.com/u/alice/"]]
    test_rows = []

    diff = compute_roster_diff(prod_rows, PROD_HEADER, test_rows, TEST_HEADER)

    assert len(diff.creates) == 1
    c = diff.creates[0]
    assert (c.roll_no, c.name, c.section, c.leetcode_id) == ("1", "Alice", "AA", "https://leetcode.com/u/alice/")


def test_create_skips_blank_junk_rows():
    prod_rows = [["77", "", "", ""]]  # blank Name AND blank LeetCode ID -> artifact
    test_rows = []

    diff = compute_roster_diff(prod_rows, PROD_HEADER, test_rows, TEST_HEADER)

    assert diff.creates == []
    assert diff.orphans == []


def test_create_keeps_row_with_name_but_no_id():
    prod_rows = [["77", "Bob", "AA", ""]]  # real student, just hasn't set an ID yet
    test_rows = []

    diff = compute_roster_diff(prod_rows, PROD_HEADER, test_rows, TEST_HEADER)

    assert len(diff.creates) == 1
    assert diff.creates[0].name == "Bob"


def test_typo_roll_no_detected_as_rename_not_delete_create():
    # Same student "Carol" - Production has the correct roll, Test has a typo'd one.
    prod_rows = [["555", "Carol", "AA", "https://leetcode.com/u/carol/"]]
    test_rows = [["1", "5550", "Carol", "AA", "https://leetcode.com/u/carol/"]]

    diff = compute_roster_diff(prod_rows, PROD_HEADER, test_rows, TEST_HEADER)

    assert diff.creates == []
    assert diff.orphans == []
    assert len(diff.renames) == 1
    r = diff.renames[0]
    assert (r.old_roll, r.new_roll, r.name) == ("5550", "555", "Carol")


def test_ambiguous_name_match_is_not_renamed():
    # Two different missing Production rolls share the same name -> too ambiguous to rename.
    prod_rows = [
        ["1", "Dave", "AA", "https://leetcode.com/u/dave1/"],
        ["2", "Dave", "AB", "https://leetcode.com/u/dave2/"],
    ]
    test_rows = [["1", "999", "Dave", "AA", "https://leetcode.com/u/dave1/"]]

    diff = compute_roster_diff(prod_rows, PROD_HEADER, test_rows, TEST_HEADER)

    assert diff.renames == []
    assert len(diff.orphans) == 1
    assert diff.orphans[0].roll_no == "999"
    # both Production rolls still get created since neither matched
    assert {c.roll_no for c in diff.creates} == {"1", "2"}


def test_genuine_orphan_is_flagged_not_deleted():
    prod_rows = [["1", "Alice", "AA", "https://leetcode.com/u/alice/"]]
    test_rows = [
        ["1", "1", "Alice", "AA", "https://leetcode.com/u/alice/"],
        ["2", "999", "Ghost Student", "ZZ", "https://leetcode.com/u/ghost/"],
    ]

    diff = compute_roster_diff(prod_rows, PROD_HEADER, test_rows, TEST_HEADER)

    assert diff.creates == []
    assert diff.renames == []
    assert len(diff.orphans) == 1
    assert diff.orphans[0].roll_no == "999"
    assert diff.orphans[0].name == "Ghost Student"


def test_duplicate_roll_no_in_either_sheet_uses_first_occurrence_only():
    prod_rows = [["1", "Alice", "AA", "https://leetcode.com/u/alice/"]]
    test_rows = [
        ["1", "1", "Alice", "AA", "https://leetcode.com/u/alice/"],
        ["2", "1", "Alice", "AA", "https://leetcode.com/u/alice/"],  # duplicate roll, ignored
    ]

    diff = compute_roster_diff(prod_rows, PROD_HEADER, test_rows, TEST_HEADER)

    assert diff.field_updates == []
    assert diff.creates == []
    assert diff.orphans == []
