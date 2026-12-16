from dataclasses import dataclass, field
from datetime import datetime
import re
from typing import Dict, List, Optional


@dataclass
class LeetCodeStats:
    """Data structure representing LeetCode profile stats for a student."""

    counts: Optional[Dict[str, int]] = None
    last_submission: Optional[datetime] = None
    error: Optional[str] = None  # "INVALID", "PRIVATE_INACTIVE", "FAILED"


@dataclass
class SheetLayout:
    """Tracks column indices (1-based) for the spreadsheet headers."""

    name_col: Optional[int] = None
    id_col: Optional[int] = None
    status_col: Optional[int] = None
    semester_status_col: Optional[int] = None
    count_col: Optional[int] = None
    easy_col: Optional[int] = None
    med_col: Optional[int] = None
    hard_col: Optional[int] = None
    revisited_col: Optional[int] = None
    week_cols: Dict[int, int] = field(default_factory=dict)

    @classmethod
    def detect(cls, headers: List[str]) -> "SheetLayout":
        """Detect column indices based on flexible matching of headers."""

        def find_header(possible_names: List[str]) -> Optional[int]:
            for name in possible_names:
                if name in headers:
                    return headers.index(name) + 1
            return None

        week_cols = {}
        for idx, header in enumerate(headers):
            header_clean = header.strip()
            match = re.match(r"^(?:Week|W)\s*(\d+)$", header_clean, re.IGNORECASE)
            if match:
                week_num = int(match.group(1))
                week_cols[week_num] = idx + 1

        return cls(
            name_col=find_header(["Full Name", "Name"]),
            id_col=find_header(["Leetcode Id", "Leetcode ID", "LeetCode ID", "LeetCode Id"]),
            status_col=find_header(["Weekly Activity Status", "Status", "Rolling Status", "Active Status"]),
            semester_status_col=find_header(["Semester Status"]),
            count_col=find_header(["Final Count", "Count"]),
            easy_col=find_header(["Easy"]),
            med_col=find_header(["Medium"]),
            hard_col=find_header(["Hard"]),
            revisited_col=find_header(["Revisited Problems"]),
            week_cols=week_cols,
        )

    def is_valid(self) -> bool:
        """Checks if all required headers are present."""
        return all(
            col is not None
            for col in [self.name_col, self.id_col, self.status_col, self.count_col]
        )
