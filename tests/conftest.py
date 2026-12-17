"""Pin env-driven config before leetcode_tracker is imported, so a developer's shell
(e.g. TRACKING_START_DATE set for a live test run) cannot change unit-test results."""

import os

for _key in (
    "TRACKING_START_DATE",
    "TRACKING_START_DATE_4TH_SEM",
    "TRACKING_START_DATE_6TH_SEM",
    "AVERAGES_SHEET_ID",
    "WEEK_START_DAY",
):
    os.environ.pop(_key, None)
