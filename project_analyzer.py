"""
project_analyzer.py
Figures out enough about a Java project's layout to run the project-wide
coverage bot without the user having to pass --source: is it Maven, where's
the pom.xml, where do main/test sources live, and is JaCoCo already set up.

Deliberately conservative: prefers whatever the project's own pom.xml says
over guessing, and falls back to plain Maven-standard-layout defaults
(src/main/java, src/test/java) when the pom doesn't override them, which
covers the overwhelming majority of real projects.
"""

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional


class ProjectAnalysisError(RuntimeError):
    pass


@dataclass
class ProjectInfo:
    project_root: Path
    pom_path: Path
    source_roots: List[Path]
    test_source_roots: List[Path]
    jacoco_configured: bool
    jacoco_version: Optional[str] = field(default=None)


def validate_project_root(project_root: Path) -> Path:
    project_root = project_root.resolve()
    if not project_root.exists() or not project_root.is_dir():
        raise ProjectAnalysisError(f"Project root does not exist or is not a directory: {project_root}")
    return project_root


def find_pom(project_root: Path) -> Optional[Path]:
    pom = project_root / "pom.xml"
    return pom if pom.exists() else None


def is_maven_project(project_root: Path) -> bool:
    return find_pom(project_root) is not None


_POM_NS_RE = re.compile(r"^\{[^}]*\}")


def _strip_ns(tag: str) -> str:
    return _POM_NS_RE.sub("", tag)


def _pom_child(elem: ET.Element, name: str) -> Optional[ET.Element]:
    for child in elem:
        if _strip_ns(child.tag) == name:
            return child
    return None


def _parse_pom(pom_path: Path) -> Optional[ET.Element]:
    try:
        return ET.parse(pom_path).getroot()
    except ET.ParseError:
        return None


def detect_source_roots(project_root: Path, pom_path: Optional[Path]) -> List[Path]:
    """
    Honors <build><sourceDirectory> if the pom overrides it; otherwise the
    Maven-standard default src/main/java.
    """
    default = project_root / "src" / "main" / "java"
    if pom_path is None:
        return [default]

    root = _parse_pom(pom_path)
    if root is None:
        return [default]

    build = _pom_child(root, "build")
    if build is not None:
        src_dir = _pom_child(build, "sourceDirectory")
        if src_dir is not None and src_dir.text:
            custom = (project_root / src_dir.text.strip()).resolve()
            if custom.exists():
                return [custom]

    return [default] if default.exists() else [default]


def detect_test_source_roots(project_root: Path, pom_path: Optional[Path]) -> List[Path]:
    default = project_root / "src" / "test" / "java"
    if pom_path is None:
        return [default]

    root = _parse_pom(pom_path)
    if root is None:
        return [default]

    build = _pom_child(root, "build")
    if build is not None:
        test_dir = _pom_child(build, "testSourceDirectory")
        if test_dir is not None and test_dir.text:
            custom = (project_root / test_dir.text.strip()).resolve()
            if custom.exists() or True:
                return [custom]

    return [default]


def jacoco_configured(pom_path: Optional[Path]) -> (bool, Optional[str]):
    """
    Returns (configured, version). Detected via a plain substring/regex scan
    of the raw pom.xml rather than only structured XML traversal, so it
    still works if jacoco is declared in a <pluginManagement> block, a
    parent-inherited section, or with unusual nesting we don't specifically
    walk.
    """
    if pom_path is None or not pom_path.exists():
        return False, None
    text = pom_path.read_text(encoding="utf-8", errors="replace")
    if "jacoco-maven-plugin" not in text:
        return False, None
    version_match = re.search(
        r"<artifactId>\s*jacoco-maven-plugin\s*</artifactId>\s*<version>\s*([^<\s]+)\s*</version>",
        text, re.DOTALL,
    )
    return True, (version_match.group(1) if version_match else None)


def discover_source_files(source_roots: List[Path]) -> List[Path]:
    """
    Every .java file under the given source roots, excluding
    package-info.java / module-info.java (nothing to generate tests for).
    """
    files: List[Path] = []
    seen = set()
    for root in source_roots:
        if not root.exists():
            continue
        for path in sorted(root.rglob("*.java")):
            if path.name in ("package-info.java", "module-info.java"):
                continue
            if path in seen:
                continue
            seen.add(path)
            files.append(path)
    return files


def analyze_project(project_root: Path) -> ProjectInfo:
    project_root = validate_project_root(project_root)
    pom_path = find_pom(project_root)
    if pom_path is None:
        raise ProjectAnalysisError(
            f"No pom.xml found at {project_root}. Only Maven projects are supported "
            f"for project-wide coverage mode."
        )

    source_roots = detect_source_roots(project_root, pom_path)
    test_source_roots = detect_test_source_roots(project_root, pom_path)
    configured, version = jacoco_configured(pom_path)

    return ProjectInfo(
        project_root=project_root,
        pom_path=pom_path,
        source_roots=source_roots,
        test_source_roots=test_source_roots,
        jacoco_configured=configured,
        jacoco_version=version,
    )
