"""
injector.py
Maps a Java source file to its Maven-convention test file and injects newly
generated test methods into it (or scaffolds a new test file if none exists).

Two layers of reliability improvement over pure text matching:

1. Optional AST-based extraction via `javalang` (a pure-Python Java parser)
   for class name / package / imports / existing test method names. This
   handles things regex silently gets wrong: multi-line annotations before
   a test method, records/enums as the main type, generics in return types.
   If javalang isn't installed, or fails to parse a file it doesn't support
   (e.g. very new syntax), every function here falls back to the original
   regex-based logic automatically — this module never hard-fails because
   of javalang specifically.

2. A dependency-free, string/comment-aware brace-depth matcher for finding
   the *specific* target class's closing brace, replacing the old
   "assume the last '}' in the whole file is the right one" heuristic. This
   is the part that was most likely to silently insert in the wrong place
   (trailing helper classes, `}` inside a string literal, etc.) and doesn't
   need a parser at all — it just needs to be scoped to the right class.
"""

import re
from pathlib import Path
from typing import List, Optional, Set

try:
    import javalang
    _HAS_JAVALANG = True
except ImportError:
    _HAS_JAVALANG = False


# ---------------------------------------------------------------------------
# Class name / package extraction
# ---------------------------------------------------------------------------

def get_class_name(source_code: str) -> str:
    if _HAS_JAVALANG:
        name = _get_class_name_ast(source_code)
        if name:
            return name
    return _get_class_name_regex(source_code)


def _get_class_name_ast(source_code: str) -> Optional[str]:
    try:
        tree = javalang.parse.parse(source_code)
    except Exception:
        return None
    if not tree.types:
        return None
    for t in tree.types:
        if t.modifiers and "public" in t.modifiers:
            return t.name
    return tree.types[0].name


def _get_class_name_regex(source_code: str) -> str:
    match = re.search(r'\bpublic\s+(?:final\s+|abstract\s+)?(?:class|interface|enum|record)\s+(\w+)', source_code)
    if not match:
        match = re.search(r'\b(?:class|interface|enum|record)\s+(\w+)', source_code)
    if not match:
        raise ValueError("Could not find a class/interface/enum/record declaration in source file")
    return match.group(1)


def get_package(source_code: str) -> Optional[str]:
    if _HAS_JAVALANG:
        try:
            tree = javalang.parse.parse(source_code)
            if tree.package:
                return tree.package.name
        except Exception:
            pass
    match = re.search(r'^\s*package\s+([\w.]+)\s*;', source_code, re.MULTILINE)
    return match.group(1) if match else None


# ---------------------------------------------------------------------------
# Test file path resolution (pure path logic — no Java parsing involved)
# ---------------------------------------------------------------------------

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


# ---------------------------------------------------------------------------
# Import handling
# ---------------------------------------------------------------------------

def _normalize_import(entry: str) -> str:
    entry = entry.strip().rstrip(";")
    if entry.startswith("import "):
        return entry + ";"
    return f"import {entry};"


def existing_imports(test_code: str) -> Set[str]:
    if _HAS_JAVALANG:
        result = _existing_imports_ast(test_code)
        if result is not None:
            return result
    return set(re.findall(r'^\s*(import\s+[^;]+;)', test_code, re.MULTILINE))


def _existing_imports_ast(test_code: str) -> Optional[Set[str]]:
    try:
        tree = javalang.parse.parse(test_code)
    except Exception:
        return None
    lines = set()
    for imp in tree.imports:
        prefix = "import static " if imp.static else "import "
        wildcard = ".*" if getattr(imp, "wildcard", False) else ""
        lines.add(f"{prefix}{imp.path}{wildcard};")
    return lines


# ---------------------------------------------------------------------------
# Existing @Test method name detection
# ---------------------------------------------------------------------------

_TEST_ANNOTATIONS = {"Test", "ParameterizedTest", "RepeatedTest", "TestFactory"}


def existing_test_method_names(test_code: str) -> Set[str]:
    if _HAS_JAVALANG:
        result = _existing_test_method_names_ast(test_code)
        if result is not None:
            return result
    return _existing_test_method_names_regex(test_code)


def _existing_test_method_names_ast(test_code: str) -> Optional[Set[str]]:
    try:
        tree = javalang.parse.parse(test_code)
    except Exception:
        return None
    names = set()
    # tree.filter walks the whole tree, including methods inside @Nested
    # inner classes — intentional, since we want to avoid name collisions
    # with a duplicate test method anywhere in the file, not just top level.
    for _, node in tree.filter(javalang.tree.MethodDeclaration):
        annotation_names = {a.name for a in (node.annotations or [])}
        if annotation_names & _TEST_ANNOTATIONS:
            names.add(node.name)
    return names


def _existing_test_method_names_regex(test_code: str) -> Set[str]:
    names = set()
    for m in re.finditer(
        r'@Test\b[^\n]*\n(?:\s*@\w+[^\n]*\n)*\s*(?:public|protected|private)?\s*\w[\w<>\[\], ]*\s+(\w+)\s*\(',
        test_code
    ):
        names.add(m.group(1))
    return names


# ---------------------------------------------------------------------------
# Precise insertion point: string/comment-aware brace matcher, scoped to the
# specific target class rather than "last '}' in the file".
# ---------------------------------------------------------------------------

def _find_class_body_end(source_code: str, class_name: str) -> int:
    """
    Returns the character offset of the '}' that closes `class_name`'s body,
    found by starting at that class's opening brace and walking forward
    counting brace depth — correctly skipping braces that appear inside
    string literals, char literals, line comments, and block comments.

    Falls back to "last '}' in the file" only if the class declaration
    itself can't be located (should not happen for a well-formed file whose
    class name we already extracted).
    """
    decl_match = re.search(
        rf'\b(?:class|interface|enum|record)\s+{re.escape(class_name)}\b', source_code
    )
    if not decl_match:
        return source_code.rstrip().rfind("}")

    open_idx = source_code.find("{", decl_match.end())
    if open_idx == -1:
        return source_code.rstrip().rfind("}")

    depth = 0
    i = open_idx
    n = len(source_code)
    in_line_comment = in_block_comment = in_string = in_char = False

    while i < n:
        c = source_code[i]
        nxt = source_code[i + 1] if i + 1 < n else ""

        if in_line_comment:
            if c == "\n":
                in_line_comment = False
        elif in_block_comment:
            if c == "*" and nxt == "/":
                in_block_comment = False
                i += 1
        elif in_string:
            if c == "\\":
                i += 1
            elif c == '"':
                in_string = False
        elif in_char:
            if c == "\\":
                i += 1
            elif c == "'":
                in_char = False
        else:
            if c == "/" and nxt == "/":
                in_line_comment = True
                i += 1
            elif c == "/" and nxt == "*":
                in_block_comment = True
                i += 1
            elif c == '"':
                in_string = True
            elif c == "'":
                in_char = True
            elif c == "{":
                depth += 1
            elif c == "}":
                depth -= 1
                if depth == 0:
                    return i
        i += 1

    # Unbalanced braces — shouldn't happen for valid Java. Fall back rather
    # than raising, since a caller can still recover with the naive heuristic.
    return source_code.rstrip().rfind("}")


# ---------------------------------------------------------------------------
# Scaffolding a brand-new test file
# ---------------------------------------------------------------------------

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


# ---------------------------------------------------------------------------
# Injecting into an existing test file
# ---------------------------------------------------------------------------

def inject_into_existing(test_code: str, imports: List[str], test_bodies: List[str]) -> str:
    """
    Inserts new import lines (deduped, right after the last existing import)
    and new test methods (right before the *target class's own* closing
    brace — located via a scoped brace-depth scan, not "the last '}' in the
    file").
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
            pkg_match = re.search(r'^\s*package\s+[\w.]+\s*;\s*$', test_code, re.MULTILINE)
            insert_at = pkg_match.end() if pkg_match else 0
            test_code = (
                test_code[:insert_at] + "\n\n" + "\n".join(new_import_lines) + test_code[insert_at:]
            )

    # --- Insert test methods before the target class's closing brace ---
    class_name = get_class_name(test_code)
    insert_idx = _find_class_body_end(test_code, class_name)
    if insert_idx == -1:
        raise ValueError("Could not find a closing brace in the existing test file — "
                          "is it a valid Java file?")

    body_block = ""
    for body in test_bodies:
        indented = "\n".join("    " + l if l.strip() else l for l in body.splitlines())
        body_block += "\n" + indented + "\n"

    test_code = test_code[:insert_idx] + body_block + test_code[insert_idx:]
    return test_code
