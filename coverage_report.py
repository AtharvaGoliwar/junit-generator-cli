"""
coverage.py
Parses a JaCoCo CSV report (the `jacoco.csv` produced by the jacoco-maven-plugin
`report` goal with a CSV formatter) and produces a short human-readable summary
of coverage gaps for a specific class, to feed into the generation prompt.

JaCoCo CSV columns:
GROUP,PACKAGE,CLASS,INSTRUCTION_MISSED,INSTRUCTION_COVERED,BRANCH_MISSED,
BRANCH_COVERED,LINE_MISSED,LINE_COVERED,COMPLEXITY_MISSED,COMPLEXITY_COVERED,
METHOD_MISSED,METHOD_COVERED
"""

import csv
from pathlib import Path
from typing import Optional


def summarize_gaps(csv_path: Path, package: Optional[str], class_name: str) -> Optional[str]:
    if not csv_path.exists():
        return None

    with open(csv_path, newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        for row in reader:
            if row.get("CLASS") != class_name:
                continue
            if package and row.get("PACKAGE") != package:
                continue

            def pct(missed, covered):
                missed, covered = int(missed), int(covered)
                total = missed + covered
                return 0.0 if total == 0 else round(100 * covered / total, 1)

            line_pct = pct(row["LINE_MISSED"], row["LINE_COVERED"])
            branch_pct = pct(row["BRANCH_MISSED"], row["BRANCH_COVERED"])
            method_pct = pct(row["METHOD_MISSED"], row["METHOD_COVERED"])

            return (
                f"Current coverage for {class_name}: "
                f"lines {line_pct}% ({row['LINE_MISSED']} missed), "
                f"branches {branch_pct}% ({row['BRANCH_MISSED']} missed), "
                f"methods {method_pct}% ({row['METHOD_MISSED']} missed). "
                f"Prioritize new tests that exercise the missed lines/branches "
                f"(uncovered error paths, boundary conditions, and untested "
                f"methods first)."
            )

    return None  # class not found in report
