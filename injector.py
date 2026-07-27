"""
injector.py
Maps a Java source file to its Maven-convention test file and injects newly
generated test methods into it (or scaffolds a new test file if none exists).
"""

import re
from pathlib import Path
from typing import List, Optional


def get_class_name(source_code: str) -> str:
    match = re.search(r'\bpublic\s+(?:final\s+|abstract\s+)?class\s+(\w+)', source_code)
    if not match:
        match = re.search(r'\bclass\s+(\w+)', source_code)
    if not match:
        raise ValueError("Could not find a class declaration in source file")
    return match.group(1)


def get_package(source_code: str) -> Optional[str]:
    match = re.search(r'^\s*package\s+([\w.]+)\s*;', source_code, re.MULTILINE)
    return match.group(1) if match else None


def resolve_test_path(source_path: Path, project_root: Path) -> Path:
    """
    Maps src/main/java/... -> src/test/java/..., and Foo.java -> FooTest.java,
    following standard Maven/Gradle conventions.
    """
    rel = source_path.resolve().relative_to(project_root.resolve())
    parts = list(rel.parts)

    if "main" in parts:
        parts[parts.index("main")] = "test"
    else:
        raise ValueError(
            f"Source path {source_path} does not contain a 'main' directory segment; "
            "cannot map it to the parallel 'test' tree."
        )

    filename = parts[-1]
    if not filename.endswith(".java"):
        raise ValueError(f"Source file {source_path} is not a .java file")
    stem = filename[:-len(".java")]
    parts[-1] = f"{stem}Test.java"

    return project_root.joinpath(*parts)


def _normalize_import(entry: str) -> str:
    entry = entry.strip().rstrip(";")
    if entry.startswith("import "):
        return entry + ";"
    return f"import {entry};"


def existing_imports(test_code: str) -> set:
    return set(re.findall(r'^\s*(import\s+[^;]+;)', test_code, re.MULTILINE))


def existing_test_method_names(test_code: str) -> set:
    # Matches method names on the line(s) following an @Test annotation
    names = set()
    for m in re.finditer(r'@Test\b[^\n]*\n(?:\s*@\w+[^\n]*\n)*\s*(?:public|protected|private)?\s*\w[\w<>\[\], ]*\s+(\w+)\s*\(', test_code):
        names.add(m.group(1))
    return names


def scaffold_test_file(package: Optional[str], class_name: str,
                        imports: List[str], test_bodies: List[str]) -> str:
    lines = []
    if package:
        lines.append(f"package {package};")
        lines.append("")

    base_imports = [
        "import org.junit.jupiter.api.Test;",
        "import static org.junit.jupiter.api.Assertions.*;",
    ]
    all_imports = list(dict.fromkeys(base_imports + [_normalize_import(i) for i in imports]))
    lines.extend(all_imports)
    lines.append("")
    lines.append(f"public class {class_name}Test {{")
    lines.append("")
    for body in test_bodies:
        indented = "\n".join("    " + l if l.strip() else l for l in body.splitlines())
        lines.append(indented)
        lines.append("")
    lines.append("}")
    lines.append("")
    return "\n".join(lines)


def inject_into_existing(test_code: str, imports: List[str], test_bodies: List[str]) -> str:
    """
    Inserts new import lines (deduped, right after the last existing import)
    and new test methods (right before the class's final closing brace).
    """
    # --- Insert imports ---
    current_imports = existing_imports(test_code)
    new_import_lines = [
        _normalize_import(i) for i in imports
        if _normalize_import(i) not in current_imports
    ]

    if new_import_lines:
        import_matches = list(re.finditer(r'^\s*import\s+[^;]+;[ \t]*$', test_code, re.MULTILINE))
        if import_matches:
            insert_at = import_matches[-1].end()
            test_code = (
                test_code[:insert_at] + "\n" + "\n".join(new_import_lines) + test_code[insert_at:]
            )
        else:
            # No imports at all yet — insert right after the package declaration, or at the top.
            pkg_match = re.search(r'^\s*package\s+[\w.]+\s*;\s*$', test_code, re.MULTILINE)
            insert_at = pkg_match.end() if pkg_match else 0
            test_code = (
                test_code[:insert_at] + "\n\n" + "\n".join(new_import_lines) + test_code[insert_at:]
            )

    # --- Insert test methods before the final closing brace ---
    last_brace_idx = test_code.rstrip().rfind("}")
    if last_brace_idx == -1:
        raise ValueError("Could not find a closing brace in the existing test file — "
                          "is it a valid Java file?")

    body_block = ""
    for body in test_bodies:
        indented = "\n".join("    " + l if l.strip() else l for l in body.splitlines())
        body_block += "\n" + indented + "\n"

    test_code = test_code[:last_brace_idx] + body_block + test_code[last_brace_idx:]
    return test_code
