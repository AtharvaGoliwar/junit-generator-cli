"""
dependency_resolver.py
Calls the dep-resolver Java helper (JavaParser + Symbol Solver) to find the
real, compiler-verified project-local dependencies of a class, then builds a
bounded "collaborator context" block to feed into the generation prompt —
instead of either (a) sending only the single file, or (b) dumping the whole
codebase.

Requires the helper jar to be built first:
    cd dep-resolver && mvn -q package
    (produces dep-resolver/target/dep-resolver.jar)
"""

import json
import subprocess
from pathlib import Path
from typing import List, Optional

from test_runner import resolve_maven_executable

# Full-source inclusion threshold. Collaborators smaller than this get their
# entire file included; larger ones get a signature-only "stub" instead, to
# keep the prompt bounded regardless of codebase size.
FULL_SOURCE_LINE_LIMIT = 80


class DependencyResolutionError(RuntimeError):
    pass


def resolve_maven_classpath(project_root: Path) -> Optional[str]:
    """
    Shells out to `mvn dependency:build-classpath` to get the project's real
    dependency jars, so the resolver can also correctly resolve types that
    come from libraries (e.g. a project class extending a library class).
    Returns None on any failure — dependency resolution still works for
    purely project-local relationships without this, it's an enhancement.
    """
    cp_file = project_root / ".dep-resolver-classpath.txt"
    try:
        subprocess.run(
            [resolve_maven_executable(), "-q", "dependency:build-classpath",
             f"-Dmdep.outputFile={cp_file}"],
            cwd=project_root, check=True, capture_output=True, timeout=120,
        )
        if cp_file.exists():
            cp = cp_file.read_text(encoding="utf-8").strip()
            cp_file.unlink(missing_ok=True)
            return cp or None
    except Exception:
        pass
    return None


def resolve_dependencies(source_file: Path, source_roots: List[Path],
                          dep_resolver_jar: Path, classpath: Optional[str] = None) -> dict:
    """
    Runs the Java helper against `source_file` and returns the parsed JSON:
    {"targetClass": "...", "dependencies": [{"className", "isInterface", "filePath", "methods"}]}
    """
    if not dep_resolver_jar.exists():
        raise DependencyResolutionError(
            f"Resolver jar not found at {dep_resolver_jar}. "
            f"Build it with: cd dep-resolver && mvn -q package"
        )

    source_roots_arg = ",".join(str(r) for r in source_roots)
    cmd = ["java", "-jar", str(dep_resolver_jar), source_roots_arg, str(source_file)]
    if classpath:
        cmd.extend(["--classpath", classpath])

    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    except FileNotFoundError as e:
        raise DependencyResolutionError(
            "Could not find a 'java' executable on PATH. Is a JDK installed?"
        ) from e
    except subprocess.TimeoutExpired as e:
        raise DependencyResolutionError("Dependency resolution timed out after 60s.") from e

    if not proc.stdout.strip():
        raise DependencyResolutionError(
            f"Resolver produced no output. stderr:\n{proc.stderr}"
        )

    try:
        data = json.loads(proc.stdout.strip().splitlines()[-1])
    except json.JSONDecodeError as e:
        raise DependencyResolutionError(
            f"Could not parse resolver output as JSON:\n{proc.stdout}\nstderr:\n{proc.stderr}"
        ) from e

    if "error" in data:
        raise DependencyResolutionError(f"Resolver error: {data['error']}")

    return data


def build_collaborator_context(resolution: dict) -> str:
    """
    Turns the resolver's JSON into readable prompt text: full source for
    small collaborators, a signature-only stub for larger ones. This is the
    part that keeps the prompt bounded — it scales with "how many classes
    does this one touch", not with total codebase size.
    """
    deps = resolution.get("dependencies", [])
    if not deps:
        return ""

    blocks = []
    for dep in deps:
        class_name = dep["className"]
        is_interface = dep.get("isInterface", False)
        file_path = dep.get("filePath")
        kind = "interface" if is_interface else "class"

        source_text = None
        if file_path:
            try:
                path = Path(file_path)
                text = path.read_text(encoding="utf-8")
                if len(text.splitlines()) <= FULL_SOURCE_LINE_LIMIT:
                    source_text = text
            except OSError:
                pass

        if source_text:
            blocks.append(
                f"Collaborator {kind} {class_name} (full source, referenced by the class under test):\n"
                f"```java\n{source_text}\n```"
            )
        else:
            # Stub: signature-only, for large collaborators or when the file
            # couldn't be read — keeps prompt size bounded either way.
            sig_lines = [f"  {m['signature']}" + (f" throws {m['throws']}" if m.get("throws") else "")
                         for m in dep.get("methods", [])]
            sig_block = "\n".join(sig_lines) if sig_lines else "  (no public methods found)"
            blocks.append(
                f"Collaborator {kind} {class_name} (public API only — this is the contract to "
                f"mock/stub against, do not invent behavior beyond it):\n{sig_block}"
            )

    return "\n\n".join(blocks)
