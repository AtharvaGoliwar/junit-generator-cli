"""
test_runner.py
Runs the project's Maven tests and (re)generates a JaCoCo report, then parses
the Maven output for compilation/test failures so the orchestrator can react
sensibly instead of blindly generating more tests on top of a broken build.

Two invocation strategies:
  * If the project already has jacoco-maven-plugin configured in its pom.xml,
    we just run `mvn test jacoco:report` — the project's own `prepare-agent`
    execution (bound to whatever phase the project chose) instruments the
    run, and we explicitly (re-)invoke the `report` goal afterward so we get
    a fresh report every time regardless of which phase the project bound
    it to.
  * If it isn't configured, we invoke the jacoco-maven-plugin goals directly
    by fully-qualified plugin coordinates (`org.jacoco:jacoco-maven-plugin:
    <version>:prepare-agent` / `:report`) *without ever writing to the
    project's pom.xml*. This is the standard "ad-hoc plugin invocation"
    mechanism Maven supports for exactly this situation.
"""

import re
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional

DEFAULT_JACOCO_VERSION = "0.8.11"
DEFAULT_TIMEOUT_SECONDS = 900


def resolve_maven_executable() -> str:
    """
    Finds the actual `mvn` executable to invoke. This matters on Windows:
    `mvn` there is really `mvn.cmd` (a batch script), and Windows'
    CreateProcess does NOT do the PATHEXT (.cmd/.bat/.exe) resolution that
    `subprocess.run(["mvn", ...])` needs — only cmd.exe's own shell does
    that lookup. So `mvn` can work fine when you type it in a terminal but
    still raise FileNotFoundError from subprocess without shell=True. Using
    `shutil.which`, which explicitly checks PATHEXT on Windows, avoids that.
    """
    resolved = shutil.which("mvn")
    if resolved:
        return resolved
    if sys.platform == "win32":
        for candidate in ("mvn.cmd", "mvn.bat"):
            resolved = shutil.which(candidate)
            if resolved:
                return resolved
    # Fall back to the bare name; _run_maven's FileNotFoundError handling
    # below will surface a clear error if this truly isn't on PATH.
    return "mvn"


@dataclass
class MavenResult:
    returncode: int
    stdout: str
    stderr: str
    timed_out: bool = False

    @property
    def build_succeeded(self) -> bool:
        return self.returncode == 0 and not self.timed_out

    @property
    def compilation_failed(self) -> bool:
        return bool(re.search(r"COMPILATION ERROR|BUILD FAILURE.*compile", self.stdout, re.IGNORECASE | re.DOTALL))

    @property
    def compile_errors(self) -> List[str]:
        return re.findall(r"^\[ERROR\].*$", self.stdout, re.MULTILINE)[:50]

    @property
    def failed_tests(self) -> List[str]:
        """Test class/method names Surefire reported as FAILED or ERROR."""
        names = []
        for m in re.finditer(r"^(?:FAILED|ERROR)\s*[:!]?\s*([\w.$]+(?:\([\w.$]+\))?)", self.stdout, re.MULTILINE):
            names.append(m.group(1))
        # Also catch the summary block format: "Tests in error:" / "Tests run: X, Failures: Y"
        for m in re.finditer(r"^\s+([\w.$]+\.\w+)(?::\d+)?\s+.*$",
                              self._section_after("Tests in error:") + self._section_after("Failed tests:"),
                              re.MULTILINE):
            names.append(m.group(1))
        return list(dict.fromkeys(names))

    def _section_after(self, header: str) -> str:
        idx = self.stdout.find(header)
        if idx == -1:
            return ""
        return self.stdout[idx:idx + 4000]

    @property
    def summary_line(self) -> Optional[str]:
        m = re.search(r"Tests run: \d+.*", self.stdout)
        return m.group(0).strip() if m else None


def _run_maven(cmd: List[str], project_root: Path, timeout: int) -> MavenResult:
    resolved_cmd = [resolve_maven_executable(), *cmd[1:]]
    try:
        proc = subprocess.run(
            resolved_cmd, cwd=project_root, capture_output=True, text=True, timeout=timeout,
        )
        return MavenResult(returncode=proc.returncode, stdout=proc.stdout, stderr=proc.stderr)
    except FileNotFoundError as e:
        raise RuntimeError(
            "Could not find a 'mvn' executable on PATH. Is Maven installed? "
            "(On Windows, close and reopen your terminal after installing Maven so PATH "
            "changes take effect, and confirm `mvn -v` works in that same terminal.)"
        ) from e
    except subprocess.TimeoutExpired as e:
        stdout = e.stdout.decode("utf-8", "replace") if isinstance(e.stdout, bytes) else (e.stdout or "")
        stderr = e.stderr.decode("utf-8", "replace") if isinstance(e.stderr, bytes) else (e.stderr or "")
        return MavenResult(returncode=-1, stdout=stdout, stderr=stderr, timed_out=True)


def run_tests_and_generate_coverage(
    project_root: Path,
    jacoco_configured: bool,
    jacoco_version: Optional[str] = None,
    extra_maven_args: Optional[List[str]] = None,
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
) -> MavenResult:
    """
    Runs the project's Maven tests and ensures a fresh jacoco.xml/csv comes
    out the other end, without ever writing to the project's pom.xml.
    """
    version = jacoco_version or DEFAULT_JACOCO_VERSION
    extra = extra_maven_args or []

    if jacoco_configured:
        cmd = ["mvn", "test", "jacoco:report", *extra]
    else:
        cmd = [
            "mvn",
            f"org.jacoco:jacoco-maven-plugin:{version}:prepare-agent",
            "test",
            f"org.jacoco:jacoco-maven-plugin:{version}:report",
            *extra,
        ]

    return _run_maven(cmd, project_root, timeout)


def find_jacoco_report(project_root: Path) -> Optional[Path]:
    """Prefers the XML report (line/branch detail) over CSV."""
    candidates = [
        project_root / "target" / "site" / "jacoco" / "jacoco.xml",
        project_root / "target" / "site" / "jacoco" / "jacoco.csv",
    ]
    for c in candidates:
        if c.exists():
            return c
    return None
