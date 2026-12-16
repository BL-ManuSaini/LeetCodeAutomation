from datetime import datetime

import pytest

from leetcode_tracker.config import (
    IST,
    build_semester_schedule,
    first_tuesday_on_or_after,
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
    assert s["anchors"]["4th Semester"] == ist_midnight_ts("2026-12-22")
    assert s["default_anchor"] == ist_midnight_ts("2026-12-22")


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
