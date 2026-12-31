# LeetCode Student Tracking Automation (v3.1)

A high-performance automation engine designed to synchronize student LeetCode progress directly into centralized Google Spreadsheets. This system is specifically calibrated for academic semester tracking across multiple batches (the 2026–27 4th Semester and 6th Semester training suites), enforcing strict daily participation metrics and automated data synchronization.

## 🚀 Key Features

- **Multi-Spreadsheet & Pair Synchronization**: Automatically iterates over configured spreadsheet suites (**4th Semester** and **6th Semester**). Automatically propagates LeetCode IDs added or updated in Production sheets directly to their corresponding Test sheets.
- **High-Efficiency GraphQL Batching**: Processes up to **35 students per single request** using GraphQL query aliases, reducing full cohort synchronization execution time to seconds.
- **Dual-Status Evaluation**: Evaluates and writes both rolling 7-day engagement (`Weekly Activity Status`) and overall term engagement (`Semester Status`) simultaneously.
- **Dynamic Weekly Progress Tracking**: Automatically detects week columns (`Week 1`, `Week 2`, ..., unlimited weeks) via regex pattern matching in row 1. All cohorts run on a synchronized **Tuesday-to-Monday cycle** (finishing cleanly on Monday 23:59:59 IST) so that previous week numbers are finalized every Tuesday morning.
- **Granular Difficulty Breakdown**: Retrieves and updates individual counts for **Easy**, **Medium**, and **Hard** problems alongside total accepted submissions (`Final Count`).
- **Revisited Problem Tracking**: Automatically detects when a spreadsheet contains a `'Revisited Problems'` column (such as in Test sheets) and calculates repeat problem solves ($\text{submissions today} - \text{new unique solves}$).
- **Private Profile Fallback & Support**: Utilizes "Count-Increase Detection" to track real-time activity for private LeetCode profiles without requiring access to hidden submission timestamps.
- **IST-Aware Boundaries**: All daily activity windows and week boundaries are strictly calculated in Indian Standard Time (IST).

---

## 📊 Activity Status & Semester Status Workflow

The tracking engine executes a multi-layered evaluation for every student on each daily run:

### 1. Username Validation & Error Handling
If a provided LeetCode ID is misspelled, broken, or does not exist, the user's status cells are flagged as **`INVALID`**.

### 2. Weekly Activity Status (Rolling 7-Day Window)
Measures regular weekly practice by checking if a student has solved at least one problem within the last 7 days (since 00:00:00 IST 7 days ago):
- **Public Profiles**: Evaluates the timestamp of the student's most recent accepted submission.
- **Private Profiles**: Compares current total solved against the cell value recorded during the previous run.
- **Result**: Marked **`ACTIVE`** if activity occurred within 7 days; otherwise marked **`INACTIVE`**. Until the student has at least one problem counted in the week columns since the semester start (including before the start and on the first baseline run), marked **`NOT_STARTED`**, matching Semester Status.

### 3. Semester Status (Cumulative Term Progress)
Measures cumulative participation since the official semester start dates (**Monday, 4 January 2027** for both the 4th and 6th Semester; configurable, see Setup):
- Calculates total problems solved during the semester ($\text{prior weeks solved} + \text{current week solved}$).
- **Result**: Marked **`ACTIVE`** once total counted across the week columns is $> 0$, and stays `ACTIVE` for the rest of the term; otherwise marked **`NOT_STARTED`**. Before the semester start date arrives, always `NOT_STARTED`. The first run records each student's baseline total, so problems solved before that run never count.

---

## 📋 Status Summary Table

| Status | Target Column | Meaning |
| :--- | :--- | :--- |
| **`ACTIVE`** | `Weekly Activity Status` | Student solved at least 1 problem during the past 7 days (IST). |
| **`INACTIVE`** | `Weekly Activity Status` | Student has started the semester but solved **0 problems** during the last 7 days. |
| **`NOT_STARTED`** | `Weekly Activity Status` | No problem counted since the semester start yet (same as Semester Status). |
| **`ACTIVE`** | `Semester Status` | Student has solved $\ge 1$ problem since the official start of the semester. |
| **`NOT_STARTED`** | `Semester Status` | Student has solved **0 problems** since the semester start date. |
| **`INVALID`** | Both Status Columns | The LeetCode ID provided is broken or misspelled. |

---

## 🛠️ Spreadsheet Structure & Requirements

To enable automated synchronization, worksheets should contain the following header conventions in Row 1. The stats pass updates every tab whose Row 1 matches. The roster sync reads the production tab named `Leetcode Tracker` (`PROD_TAB_NAME` in `config.py`); if no tab has that name, it uses the first tab with a valid header:

### Mandatory Core Columns
1. **`Name`** (or `Full Name`)
2. **`Leetcode ID`** (or `Leetcode Id`)
3. **`Weekly Activity Status`** (or `Status` / `Active Status`)
4. **`Semester Status`**
5. **`Final Count`** (or `Count` / `Total Solved`)
6. **`Easy`**, **`Medium`**, **`Hard`**

### Optional & Dynamic Columns
- **`Revisited Problems`**: When present (standard in **Test Sheets**), the script automatically calculates and records repeat solves. If omitted (standard in **Production Sheets**), calculation is safely skipped.
- **`Week 1`, `Week 2`, `Week 3`...**: Dynamic columns automatically recognized by the engine. You may pre-create unlimited week columns in advance or add them incrementally as the semester progresses.
- **`Overall Problems Solved`**: Rewritten every run as `=SUM(Week 1:Week N)` per student on all four tracker tabs. Columns are found by header name, so its position does not matter.
- **TOTAL row and status footer (production sheets only)**: a `TOTAL` row (label in the `Name` column) sits directly below the last student with column sums for Easy, Medium, Hard, Final Count, Overall Problems Solved and every Week. Below it, the `WEEKLY ACTIVITY` table (ACTIVE, INACTIVE, INVALID, NOT_STARTED) and the `SEMESTER ACTIVITY` table (ACTIVE, INVALID, NOT_STARTED) hold `COUNTIF` formulas, rebuilt each run. A tab counts as production when it carries the `STATUS` / `WEEKLY ACTIVITY` footer. Averages tabs never get a TOTAL row or footer, since Section Analytics reads their full columns. The sync treats the TOTAL row and footer as non-student rows, and roster sync inserts new students above them.

---

## Setup

1. **Service account**: create a Google service account with Sheets and Drive access and share the production and averages spreadsheets with its email. Locally, save its JSON key as `service-account.json` in the repo root (or point `GOOGLE_SERVICE_ACCOUNT_FILE` at it). In GitHub Actions, store the full JSON as the `GOOGLE_CREDENTIALS` repository secret.
2. **Repository variables** (Settings > Secrets and variables > Actions > Variables; also read from the environment locally):
   - `TRACKING_START_DATE` (optional, `YYYY-MM-DD`): semester start for both semesters. Defaults to `2027-01-04` (Monday). Empty means default.
   - `TRACKING_START_DATE_4TH_SEM` / `TRACKING_START_DATE_6TH_SEM` (optional): per-semester overrides.
   - `WEEK_START_DAY` (optional, weekday name, default `tuesday`): day each tracking week begins; Week 1 begins on the first such day on or after the start date. Set `sunday` for Sunday-to-Saturday weeks.
   - `AVERAGES_SHEET_ID`: ID of the combined averages spreadsheet, with tabs `4th Sem Tracker` and `6th Sem Tracker`. Until it is set, only the two production sheets are processed and no roster sync runs.
3. **Formatting**: each run sets the Easy, Medium, Hard, count and week columns to black, non-underlined text, and removes underlining from both status columns. Runs within `BASELINE_GRACE_HOURS` (6h) of the start only record baselines, so solves from before the start never reach Week 1.
4. **New averages spreadsheet**: once `AVERAGES_SHEET_ID` is set and the sheet is shared with the service account, run `python setup_section_analytics.py` once. It seeds empty tracker tabs with the production header, syncs the roster, and (re)builds the `Section Analytics` tab: per-section averages, medians and a weekly trend table as live formulas, with all charts below the tables. Sections are read from production at setup; re-run it if a section is added. Re-running replaces only the `Section Analytics` tab.
5. **Weeks** run Tuesday to Monday. Week 1 begins on the first Tuesday on or after the start date (5 January 2027 for the default start).

---

## 🏗️ Codebase Architecture

The codebase is organized into a modular package under `leetcode_tracker/`:

- **`config.py`**: Configures GraphQL endpoints, start dates, blacklist entries, spreadsheet IDs, and `ID_SYNC_PAIRS`.
- **`models.py`**: Defines robust type-safe dataclasses (`LeetCodeStats`, `SheetLayout`) and handles intelligent header regex detection.
- **`client.py`**: High-performance HTTP client utilizing GraphQL query alias batching and session pooling.
- **`tracker.py`**: Core automation engine orchestrating Google Sheets API calls, ID synchronization, status evaluations, and batch cell updates.
- **`gsheets_fetcher.py` / `sync_leetcode_ids.py`**: Entry point scripts for the full sync and the roster-only sync.

---

## 🧪 Unit Testing & Verification

The suite includes comprehensive unit tests with `pytest` covering API batching, spreadsheet layout detection, and dual-status calculation logic.

To execute the test suite locally:
```bash
# Install dev dependencies (inside a virtual environment)
pip install -r requirements-dev.txt

# Run pytest
pytest -v
```

---

## ⏰ Automation & Scheduling

The workflow runs daily at 00:30 IST (`cron: '0 19 * * *'` UTC) via GitHub Actions' scheduler, which can start a few minutes late. Runs never overlap (a `concurrency` group queues them). For tighter timing, an external scheduler (e.g., **cron-job.org**) can call the repository dispatch API instead.

### Manual Trigger via GitHub API
You can manually trigger an immediate tracking run on the `main` branch using `curl`:

```bash
curl -X POST \
  -H "Accept: application/vnd.github+json" \
  -H "Authorization: Bearer <GITHUB_PAT>" \
  -H "User-Agent: cron-job-org" \
  -d '{"ref":"main"}' \
  https://api.github.com/repos/BL-ManuSaini/LeetCodeAutomation/actions/workflows/daily_update.yml/dispatches
```
