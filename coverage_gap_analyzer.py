"""
coverage_gap_analyzer.py
Parses a JaCoCo **XML** report (richer than the CSV `coverage_report.py`
reads) to produce actionable, line/branch-level coverage-gap information for
every class in the report, plus a project-wide prioritized queue of which
classes are worth generating tests for next.

This module is intentionally independent of `coverage_report.py` — that
module stays as-is for the single-class `--coverage-csv` flow. This one
powers the new project-wide `--coverage` orchestrator, which needs *which*
lines/branches are missing, not just a percentage.

JaCoCo XML shape (relevant subset):
  <report>
    <package name="com/example/foo">
      <class name="com/example/foo/Bar" sourcefilename="Bar.java">
        <method name="doThing" line="12">
          <counter type="LINE" missed="2" covered="3"/>
          <counter type="BRANCH" missed="1" covered="1"/>
          ...
        </method>
        ...
        <counter type="LINE" missed="..." covered="..."/>   <- class totals
        <counter type="BRANCH" .../>
        <counter type="METHOD" .../>
      </class>
      <sourcefile name="Bar.java">
        <line nr="12" mi="0" ci="2" mb="0" cb="0"/>   <- mi/ci = missed/covered INSTRUCTIONS
        ...                                              mb/cb = missed/covered BRANCHES
        <counter type="LINE" .../>                        (sourcefile totals, same as class totals)
      </sourcefile>
    </package>
    <counter type="LINE" missed="..." covered="..."/>   <- project totals
    ...
  </report>

A `<line>` with mi>0 is an uncovered line. A `<line>` with mb>0 and cb>0 is a
*partially* covered branch (e.g. only the TRUE side of an `if` was taken). A
`<line>` with mb>0 and cb==0 has no branch coverage at all on that line.
"""

import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional


@dataclass
class MethodCoverage:
    name: str
    line: int
    line_missed: int
    line_covered: int
    branch_missed: int
    branch_covered: int


@dataclass
class LineCoverage:
    nr: int
    instr_missed: int
    instr_covered: int
    branch_missed: int
    branch_covered: int

    @property
    def is_uncovered(self) -> bool:
        return self.instr_missed > 0 and self.instr_covered == 0

    @property
    def is_partial(self) -> bool:
        return self.instr_missed > 0 and self.instr_covered > 0

    @property
    def has_branch_gap(self) -> bool:
        return self.branch_missed > 0


@dataclass
class ClassCoverage:
    binary_name: str          # e.g. com/example/folder3/OrderService
    package: str               # e.g. com.example.folder3
    class_name: str            # e.g. OrderService
    source_filename: str       # e.g. OrderService.java
    line_missed: int
    line_covered: int
    branch_missed: int
    branch_covered: int
    method_missed: int
    method_covered: int
    lines: List[LineCoverage] = field(default_factory=list)
    methods: List[MethodCoverage] = field(default_factory=list)

    @property
    def line_pct(self) -> float:
        total = self.line_missed + self.line_covered
        return 100.0 if total == 0 else round(100 * self.line_covered / total, 1)

    @property
    def branch_pct(self) -> float:
        total = self.branch_missed + self.branch_covered
        return 100.0 if total == 0 else round(100 * self.branch_covered / total, 1)

    @property
    def method_pct(self) -> float:
        total = self.method_missed + self.method_covered
        return 100.0 if total == 0 else round(100 * self.method_covered / total, 1)

    @property
    def uncovered_lines(self) -> List[int]:
        return [l.nr for l in self.lines if l.is_uncovered]

    @property
    def partially_covered_lines(self) -> List[int]:
        return [l.nr for l in self.lines if l.is_partial]

    @property
    def branch_gap_lines(self) -> List[LineCoverage]:
        return [l for l in self.lines if l.has_branch_gap]

    @property
    def has_gaps(self) -> bool:
        return self.line_missed > 0 or self.branch_missed > 0


@dataclass
class ProjectCoverage:
    classes: Dict[str, ClassCoverage]  # keyed by binary_name
    line_missed: int
    line_covered: int
    branch_missed: int
    branch_covered: int
    method_missed: int
    method_covered: int

    @property
    def line_pct(self) -> float:
        total = self.line_missed + self.line_covered
        return 100.0 if total == 0 else round(100 * self.line_covered / total, 1)

    @property
    def branch_pct(self) -> float:
        total = self.branch_missed + self.branch_covered
        return 100.0 if total == 0 else round(100 * self.branch_covered / total, 1)

    @property
    def method_pct(self) -> float:
        total = self.method_missed + self.method_covered
        return 100.0 if total == 0 else round(100 * self.method_covered / total, 1)


@dataclass
class ClassGap:
    coverage: ClassCoverage
    source_path: Optional[Path]
    score: float


class CoverageReportError(RuntimeError):
    pass


def _counter(elem: ET.Element, ctype: str) -> Optional[ET.Element]:
    for c in elem.findall("counter"):
        if c.get("type") == ctype:
            return c
    return None


def _counter_vals(elem: ET.Element, ctype: str):
    c = _counter(elem, ctype)
    if c is None:
        return 0, 0
    return int(c.get("missed", 0)), int(c.get("covered", 0))


def parse_jacoco_xml(xml_path: Path) -> ProjectCoverage:
    """
    Parses a jacoco.xml report into a ProjectCoverage with full per-line,
    per-method detail for every class in the report.
    """
    if not xml_path.exists():
        raise CoverageReportError(f"JaCoCo XML report not found: {xml_path}")

    try:
        tree = ET.parse(xml_path)
    except ET.ParseError as e:
        raise CoverageReportError(f"Could not parse JaCoCo XML report at {xml_path}: {e}") from e

    root = tree.getroot()
    classes: Dict[str, ClassCoverage] = {}

    for package_el in root.findall("package"):
        package_binary = package_el.get("name", "")
        package_dotted = package_binary.replace("/", ".")

        # sourcefile elements carry the per-line mi/ci/mb/cb detail; class
        # elements carry per-method detail and the class-level totals. Join
        # them on sourcefilename, since one sourcefile can back multiple
        # classes (nested/inner classes) but the common case is 1:1.
        sourcefile_lines: Dict[str, List[LineCoverage]] = {}
        for sf_el in package_el.findall("sourcefile"):
            sf_name = sf_el.get("name", "")
            lines = []
            for line_el in sf_el.findall("line"):
                lines.append(LineCoverage(
                    nr=int(line_el.get("nr", 0)),
                    instr_missed=int(line_el.get("mi", 0)),
                    instr_covered=int(line_el.get("ci", 0)),
                    branch_missed=int(line_el.get("mb", 0)),
                    branch_covered=int(line_el.get("cb", 0)),
                ))
            sourcefile_lines[sf_name] = lines

        for class_el in package_el.findall("class"):
            binary_name = class_el.get("name", "")
            source_filename = class_el.get("sourcefilename", "")
            class_name = binary_name.rsplit("/", 1)[-1]

            # Skip inner/nested classes and non-standard binary names (e.g.
            # "Foo$1" for anonymous classes) for the top-level gap queue —
            # their coverage is still reflected in the outer class's
            # sourcefile line data, so nothing is lost, just not duplicated
            # as a separate generation target.
            if "$" in class_name:
                continue

            methods = []
            for method_el in class_el.findall("method"):
                lm, lc = _counter_vals(method_el, "LINE")
                bm, bc = _counter_vals(method_el, "BRANCH")
                methods.append(MethodCoverage(
                    name=method_el.get("name", ""),
                    line=int(method_el.get("line", 0)),
                    line_missed=lm, line_covered=lc,
                    branch_missed=bm, branch_covered=bc,
                ))

            line_missed, line_covered = _counter_vals(class_el, "LINE")
            branch_missed, branch_covered = _counter_vals(class_el, "BRANCH")
            method_missed, method_covered = _counter_vals(class_el, "METHOD")

            classes[binary_name] = ClassCoverage(
                binary_name=binary_name,
                package=package_dotted,
                class_name=class_name,
                source_filename=source_filename,
                line_missed=line_missed, line_covered=line_covered,
                branch_missed=branch_missed, branch_covered=branch_covered,
                method_missed=method_missed, method_covered=method_covered,
                lines=sourcefile_lines.get(source_filename, []),
                methods=methods,
            )

    line_missed, line_covered = _counter_vals(root, "LINE")
    branch_missed, branch_covered = _counter_vals(root, "BRANCH")
    method_missed, method_covered = _counter_vals(root, "METHOD")

    return ProjectCoverage(
        classes=classes,
        line_missed=line_missed, line_covered=line_covered,
        branch_missed=branch_missed, branch_covered=branch_covered,
        method_missed=method_missed, method_covered=method_covered,
    )


def _priority_score(cov: ClassCoverage) -> float:
    """
    Higher = more worth generating tests for right now. Weighted toward
    branches (each represents a distinct untested code path, usually more
    valuable than one more covered line) and toward classes that are mostly
    uncovered rather than nearly-done (a class at 5% has more available
    upside than one at 95%, all else equal).
    """
    uncovered_lines = cov.line_missed
    uncovered_branches = cov.branch_missed
    uncovered_methods = cov.method_missed
    coverage_deficit = (100 - cov.line_pct) + (100 - cov.branch_pct)

    return (
        uncovered_branches * 3.0
        + uncovered_lines * 1.5
        + uncovered_methods * 2.0
        + coverage_deficit * 0.5
    )


def _find_source_file(cov: ClassCoverage, source_roots: List[Path]) -> Optional[Path]:
    rel = Path(*cov.package.split(".")) / cov.source_filename if cov.package else Path(cov.source_filename)
    for root in source_roots:
        candidate = root / rel
        if candidate.exists():
            return candidate
    return None


def build_prioritized_queue(
    project_coverage: ProjectCoverage,
    source_roots: List[Path],
    coverage_target: Optional[float] = None,
    attempt_state: Optional[Dict[str, dict]] = None,
    max_attempts: Optional[int] = None,
) -> List[ClassGap]:
    """
    Returns classes with remaining coverage gaps, sorted by descending
    priority score. Classes with no gaps at all are excluded. If
    `coverage_target` is given, classes already at/above that line coverage
    AND branch coverage are also excluded (nothing useful left to gain there
    for the purposes of hitting the target). If `attempt_state`/
    `max_attempts` are given, classes already attempted `max_attempts` times
    (see coverage_state.py) are excluded too — even though they still have
    gaps — so a class live generation isn't successfully closing doesn't get
    an unbounded pile of near-duplicate tests across repeated runs.
    """
    gaps: List[ClassGap] = []
    for cov in project_coverage.classes.values():
        if not cov.has_gaps:
            continue
        if coverage_target is not None and cov.line_pct >= coverage_target and cov.branch_pct >= coverage_target:
            continue
        if attempt_state is not None and max_attempts is not None:
            from coverage_state import attempts_for
            if attempts_for(attempt_state, cov.binary_name) >= max_attempts:
                continue
        source_path = _find_source_file(cov, source_roots)
        gaps.append(ClassGap(coverage=cov, source_path=source_path, score=_priority_score(cov)))

    gaps.sort(key=lambda g: g.score, reverse=True)
    return gaps


def _extract_branch_summary(cov: ClassCoverage, max_lines: int = 12) -> List[str]:
    out = []
    for line in cov.branch_gap_lines[:max_lines]:
        if line.branch_covered == 0:
            out.append(f"  line {line.nr}: all branches uncovered ({line.branch_missed} missing)")
        else:
            out.append(
                f"  line {line.nr}: partially covered "
                f"({line.branch_covered} branch(es) taken, {line.branch_missed} not taken)"
            )
    if len(cov.branch_gap_lines) > max_lines:
        out.append(f"  ... and {len(cov.branch_gap_lines) - max_lines} more branch gap(s)")
    return out


def _format_line_ranges(line_numbers: List[int]) -> str:
    """Collapses [42, 67, 68, 69, 71, 93] into '42, 67-69, 71, 93'."""
    if not line_numbers:
        return "(none)"
    nums = sorted(line_numbers)
    ranges = []
    start = prev = nums[0]
    for n in nums[1:]:
        if n == prev + 1:
            prev = n
            continue
        ranges.append(str(start) if start == prev else f"{start}-{prev}")
        start = prev = n
    ranges.append(str(start) if start == prev else f"{start}-{prev}")
    return ", ".join(ranges)


def _source_context_for_lines(source_code: str, line_numbers: List[int], context: int = 2) -> str:
    """
    Pulls a few lines of surrounding source around each uncovered
    line/branch, rather than sending the whole file twice (once as "full
    source", once as "coverage hints") — keeps the actionable part of the
    prompt anchored to real code without bloating it.
    """
    if not line_numbers:
        return ""
    src_lines = source_code.splitlines()
    shown = set()
    for n in sorted(set(line_numbers)):
        for i in range(max(1, n - context), min(len(src_lines), n + context) + 1):
            shown.add(i)

    blocks = []
    prev = None
    block_lines = []
    for i in sorted(shown):
        if prev is not None and i != prev + 1:
            blocks.append(block_lines)
            block_lines = []
        block_lines.append(i)
        prev = i
    if block_lines:
        blocks.append(block_lines)

    out = []
    for block in blocks:
        for i in block:
            marker = ">>" if i in line_numbers else "  "
            out.append(f"{marker} {i}: {src_lines[i - 1]}")
        out.append("  ...")
    return "\n".join(out).rstrip("\n. ") + ("" if not out else "")


def format_gap_hint(gap: ClassGap, source_code: Optional[str] = None) -> str:
    """
    Builds the actionable, line/branch-level coverage-gap block described in
    the project spec — this is what gets fed to the LLM instead of a bare
    percentage.
    """
    cov = gap.coverage
    lines = [
        f"Class: {cov.class_name}",
        f"Current coverage: lines {cov.line_pct}% ({cov.line_missed} missed), "
        f"branches {cov.branch_pct}% ({cov.branch_missed} missed), "
        f"methods {cov.method_pct}% ({cov.method_missed} missed).",
        "",
        f"Uncovered lines: {_format_line_ranges(cov.uncovered_lines)}",
    ]
    if cov.partially_covered_lines:
        lines.append(f"Partially covered lines: {_format_line_ranges(cov.partially_covered_lines)}")

    branch_summary = _extract_branch_summary(cov)
    if branch_summary:
        lines.append("")
        lines.append("Uncovered/partial branches:")
        lines.extend(branch_summary)

    methods_with_gaps = [m for m in cov.methods if m.line_missed > 0 or m.branch_missed > 0]
    if methods_with_gaps:
        lines.append("")
        lines.append("Methods with coverage gaps:")
        for m in methods_with_gaps:
            lines.append(
                f"  {m.name} (line {m.line}): {m.line_missed} uncovered line(s), "
                f"{m.branch_missed} uncovered branch(es)"
            )

    if source_code:
        gap_lines = list(dict.fromkeys(cov.uncovered_lines + cov.partially_covered_lines
                                        + [l.nr for l in cov.branch_gap_lines]))
        context = _source_context_for_lines(source_code, gap_lines)
        if context:
            lines.append("")
            lines.append("Relevant source (>> marks a gap line):")
            lines.append(context)

    lines.append("")
    lines.append(
        "Generate tests specifically designed to execute the currently uncovered "
        "lines and branches above — do not just generate generic tests for this class."
    )
    return "\n".join(lines)
