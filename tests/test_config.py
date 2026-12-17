from datetime import datetime

import pytest

from leetcode_tracker.config import (
    IST,
    build_semester_schedule,
    first_tuesday_on_or_after,
    first_weekday_on_or_after,
    parse_week_start_day,
    ist_midnight_ts,
)


def test_ist_midnight_ts_known_value():
    assert ist_midnight_ts("2027-01-04") == 1799001000


@pytest.mark.parametrize("bad", ["", "04-01-2027", "2027-13-01", "2027-02-30", "tomorrow"])
def test_ist_midnight_ts_rejects_bad_input(bad):
    with pytest.raises(ValueError, match="YYYY-MM-DD"):
        ist_midnight_ts(bad)


def test_first_tuesday_monday_goes_to_next_day():
    assert first_tuesday_on_or_after(ist_midnight_ts("2027-01-04")) == 1799087400


def test_first_tuesday_tuesday_is_same_day():
    ts = ist_midnight_ts("2027-01-05")
    assert first_tuesday_on_or_after(ts) == ts


def test_first_tuesday_wednesday_is_six_days_later():
    ts = ist_midnight_ts("2027-01-06")
    assert first_tuesday_on_or_after(ts) == ist_midnight_ts("2027-01-12")


def test_first_tuesday_uses_ist_date_not_utc():
    # 2027-01-05 00:30 IST is still Jan 4 in UTC, but Tuesday in IST
    ts = ist_midnight_ts("2027-01-05") + 1800
    assert first_tuesday_on_or_after(ts) == ist_midnight_ts("2027-01-05")
    assert datetime.fromtimestamp(first_tuesday_on_or_after(ts), IST).weekday() == 1


def test_schedule_defaults():
    s = build_semester_schedule({})
    assert s["default_start"] == 1799001000
    assert s["default_anchor"] == 1799087400
    assert s["start_dates"]["4th Semester"] == s["start_dates"]["2nd Year"] == s["start_dates"]["2nd_Year"]
    assert s["anchors"]["6th Semester"] == s["anchors"]["3rd Year"] == s["anchors"]["3rd_Year"]


def test_schedule_empty_common_date_is_unset():
    assert build_semester_schedule({"TRACKING_START_DATE": ""}) == build_semester_schedule({})


def test_schedule_common_override():
    s = build_semester_schedule({"TRACKING_START_DATE": "2026-12-16"})  # Wednesday
    assert s["start_dates"]["4th Semester"] == ist_midnight_ts("2026-12-16")
    # Short Week 1 Wed..Mon, anchored on the previous Tuesday; Week 2 begins Tue 22nd
    assert s["anchors"]["4th Semester"] == ist_midnight_ts("2026-12-15")
    assert s["default_anchor"] == ist_midnight_ts("2026-12-15")


def test_schedule_per_semester_override_falls_back_to_common():
    s = build_semester_schedule(
        {"TRACKING_START_DATE": "2027-01-04", "TRACKING_START_DATE_6TH_SEM": "2027-01-11"}
    )
    assert s["start_dates"]["4th Semester"] == ist_midnight_ts("2027-01-04")
    assert s["start_dates"]["6th Semester"] == ist_midnight_ts("2027-01-11")
    assert s["anchors"]["6th Semester"] == ist_midnight_ts("2027-01-12")


def test_schedule_bad_date_raises():
    with pytest.raises(ValueError):
        build_semester_schedule({"TRACKING_START_DATE": "soon"})


@pytest.mark.parametrize("value,expected", [("", 1), ("  ", 1), ("tuesday", 1), ("Sunday", 6), (" SATURDAY ", 5)])
def test_parse_week_start_day(value, expected):
    assert parse_week_start_day(value) == expected


def test_parse_week_start_day_rejects_unknown():
    with pytest.raises(ValueError, match="WEEK_START_DAY"):
        parse_week_start_day("sun")


def test_first_weekday_sunday_from_saturday_is_next_day():
    assert first_weekday_on_or_after(ist_midnight_ts("2026-12-19"), 6) == ist_midnight_ts("2026-12-20")


def test_first_weekday_sunday_on_sunday_is_same_day():
    ts = ist_midnight_ts("2026-12-20")
    assert first_weekday_on_or_after(ts, 6) == ts


def test_schedule_default_week_start_is_tuesday():
    s = build_semester_schedule({"TRACKING_START_DATE": "2027-01-04"})
    assert s["default_anchor"] == ist_midnight_ts("2027-01-05")


def test_schedule_sunday_weeks_anchor_on_first_sunday():
    s = build_semester_schedule({"TRACKING_START_DATE": "2026-12-19", "WEEK_START_DAY": "sunday"})
    assert s["default_anchor"] == ist_midnight_ts("2026-12-20")
    assert s["anchors"]["4th Semester"] == ist_midnight_ts("2026-12-20")
    assert s["anchors"]["6th Semester"] == ist_midnight_ts("2026-12-20")
    assert s["start_dates"]["4th Semester"] == ist_midnight_ts("2026-12-19")


def test_schedule_rejects_bad_week_start_day():
    with pytest.raises(ValueError, match="WEEK_START_DAY"):
        build_semester_schedule({"WEEK_START_DAY": "funday"})


def test_week_one_anchor_monday_start_keeps_tuesday_week_one():
    from leetcode_tracker.config import week_one_anchor
    assert week_one_anchor(ist_midnight_ts("2027-01-04"), 1) == ist_midnight_ts("2027-01-05")


@pytest.mark.parametrize("start,anchor", [
    ("2026-12-17", "2026-12-13"),  # Thu start: short Week 1 Thu..Sat
    ("2026-12-18", "2026-12-13"),  # Fri start: short Week 1 Fri..Sat
    ("2026-12-19", "2026-12-20"),  # Sat start: lead-in day, Week 1 from Sunday
    ("2026-12-20", "2026-12-20"),  # Sun start: Week 1 from that Sunday
])
def test_week_one_anchor_sunday_weeks(start, anchor):
    from leetcode_tracker.config import week_one_anchor
    assert week_one_anchor(ist_midnight_ts(start), 6) == ist_midnight_ts(anchor)


def test_schedule_thursday_start_sunday_weeks_week_two_begins_sunday():
    s = build_semester_schedule({"TRACKING_START_DATE": "2026-12-17", "WEEK_START_DAY": "sunday"})
    assert s["start_dates"]["4th Semester"] == ist_midnight_ts("2026-12-17")
    assert s["anchors"]["4th Semester"] + 7 * 86400 == ist_midnight_ts("2026-12-20")
