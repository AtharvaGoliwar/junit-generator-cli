#!/usr/bin/env python3
"""
junit_gen.py
CLI tool that generates new JUnit 5 test methods for a Java class and injects
them directly into the correct test file, following Maven/Gradle conventions
(src/main/java/... -> src/test/java/...FooTest.java).

Default mode is PR-suggestion-only: it writes a `<Test>.suggested.java` file
next to the real test file and prints a diff, so a reviewer can see exactly
what would change before anything is applied. Pass --apply to inject the
methods directly into the real test file.

Examples:
  # Dry run (writes a .suggested.java file, prints a diff)
  python junit_gen.py --source sample-project/src/main/java/com/example/folder1/Calculator.java \\
                       --project-root sample-project --mock

  # Apply directly to the real test file
  python junit_gen.py --source sample-project/src/main/java/com/example/folder2/StringUtils.java \\
                       --project-root sample-project --mock --apply

  # Live generation with coverage-gap targeting (single class)
  python junit_gen.py --source src/main/java/com/example/folder1/Calculator.java \\
                       --project-root . --coverage-csv target/site/jacoco/jacoco.csv --apply

  # Project-wide, JaCoCo-driven iterative coverage improvement (no --source needed)
  python junit_gen.py --project-root . --coverage --coverage-target 90 --apply
"""

import argparse
import difflib
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional

import coverage_report
import dependency_resolver
import injector
import llm_client


def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Generate and inject JUnit 5 tests for a Java class or project.")
    p.add_argument("--source", type=Path, default=None,
                    help="Path to a single Java source file under src/main/java/... "
                         "Required unless --coverage (project-wide mode) is used.")
    p.add_argument("--project-root", required=True, type=Path,
                    help="Root of the Maven/Gradle project (the dir containing src/).")
    p.add_argument("--apply", action="store_true",
                    help="Inject directly into the real test file(s). Without this flag, "
                         "'<Test>.suggested.java' file(s) are written instead (PR-suggestion mode).")
    p.add_argument("--mock", action="store_true",
                    help="Skip the API call and use a deterministic fake response. "
                         "Useful for testing the CLI's file discovery/injection logic offline.")
    p.add_argument("--coverage-csv", type=Path, default=None,
                    help="Path to a JaCoCo CSV report, used to target coverage gaps for a single "
                         "--source class. Ignored in --coverage (project-wide) mode.")
    p.add_argument("--resolve-deps", action="store_true",
                    help="Resolve each class's real project-local collaborators via the Java "
                         "AST/symbol-solver helper (dep-resolver) and include their contracts "
                         "in the prompt, instead of relying on the single file alone.")
    p.add_argument("--dep-resolver-jar", type=Path,
                    default=Path(__file__).parent / "dep-resolver" / "target" / "dep-resolver.jar",
                    help="Path to the built dep-resolver.jar (default: dep-resolver/target/dep-resolver.jar).")
    p.add_argument("--source-root", action="append", dest="source_roots", type=Path, default=None,
                    help="A Java source root to resolve types against (e.g. src/main/java). "
                         "Can be passed multiple times. Defaults to <project-root>/src/main/java.")
    p.add_argument("--auto-classpath", action="store_true",
                    help="Run `mvn dependency:build-classpath` in --project-root to also resolve "
                         "types coming from library dependencies (optional; project-local "
                         "resolution works without this).")
    p.add_argument("--model", default=llm_client.DEFAULT_MODEL,
                    help=f"Model to use (default: {llm_client.DEFAULT_MODEL}).")
    p.add_argument("--api-key", default=None,
                    help="API key for the LLM provider. Defaults to the provider's usual env var.")
    p.add_argument("--instructions", default=None,
                    help="Extra free-text instructions to append to the generation prompt "
                         "(e.g. 'use Mockito for the repository dependency').")

    # --- project-wide, JaCoCo-driven coverage mode ---
    p.add_argument("--coverage", action="store_true",
                    help="Project-wide mode: automatically discover Java sources under "
                         "--project-root, run Maven tests + JaCoCo, prioritize coverage gaps "
                         "across the whole project, and iteratively generate tests for them. "
                         "Does not require --source.")
    p.add_argument("--coverage-target", type=float, default=90.0,
                    help="Stop iterating once project-wide line AND branch coverage both reach "
                         "this percentage (default: 90).")
    p.add_argument("--max-iterations", type=int, default=5,
                    help="Maximum number of generate/test/measure cycles in --coverage mode (default: 5).")
    p.add_argument("--batch-size", type=int, default=8,
                    help="How many classes to target per iteration in --coverage mode (default: 8).")
    p.add_argument("--min-coverage-gain", type=float, default=0.5,
                    help="Minimum combined line+branch coverage percentage-point gain an iteration "
                         "must produce to be considered meaningful, otherwise the bot stops (default: 0.5).")
    p.add_argument("--jacoco-version", default=None,
                    help="jacoco-maven-plugin version to use when the project does not already "
                         "configure JaCoCo itself (default: 0.8.11).")
    p.add_argument("--max-tests-per-class", type=int, default=None,
                    help="Optional cap on new test methods accepted per class per iteration.")
    p.add_argument("--max-attempts-per-class", type=int, default=3,
                    help="Stop targeting a class after this many generation attempts across "
                         "runs (persisted in .junit-coverage-bot-state.json in the project "
                         "root) without reaching the coverage target, so live generation that "
                         "isn't closing a gap doesn't pile up unbounded near-duplicate tests "
                         "across repeated invocations (default: 3). Set to 0 to disable.")
    p.add_argument("--reset-coverage-state", action="store_true",
                    help="Delete the persisted per-class attempt ledger before running, so "
                         "every class gets a fresh attempt budget.")
    return p


def print_diff(before: str, after: str, path_label: str) -> None:
    diff = difflib.unified_diff(
        before.splitlines(keepends=True),
        after.splitlines(keepends=True),
        fromfile=f"{path_label} (before)",
        tofile=f"{path_label} (after)",
    )
    sys.stdout.writelines(diff)


def resolve_maven_classpath_if_requested(auto_classpath: bool, project_root: Path):
    if not auto_classpath:
        return None
    cp = dependency_resolver.resolve_maven_classpath(project_root)
    if cp is None:
        print("Dependencies : --auto-classpath requested but `mvn dependency:build-classpath` "
              "failed; continuing with project-local resolution only.", file=sys.stderr)
    return cp


# ---------------------------------------------------------------------------
# Shared single-class generation pipeline.
#
# This is the one piece of generation/injection logic in the whole tool —
# both the direct `--source` CLI path (main(), below) and the project-wide
# `--coverage` orchestrator (coverage_orchestrator.py) call this same
# function, so there is exactly one place that talks to the LLM and exactly
# one place that decides how to inject the result.
# ---------------------------------------------------------------------------

@dataclass
class ClassGenerationResult:
    source_path: Path
    class_name: str
    package: Optional[str]
    test_path: Path
    test_existed: bool
    existing_test_code: Optional[str]
    new_tests: List[dict]
    skipped: List[dict]
    imports: List[str]
    updated_code: Optional[str]  # None if there's nothing to inject

    @property
    def has_changes(self) -> bool:
        return self.updated_code is not None


def generate_for_class(
    source_path: Path,
    project_root: Path,
    *,
    mock: bool = False,
    model: str = llm_client.DEFAULT_MODEL,
    api_key: Optional[str] = None,
    coverage_hint_text: Optional[str] = None,
    resolve_deps: bool = False,
    dep_resolver_jar: Optional[Path] = None,
    source_roots: Optional[List[Path]] = None,
    classpath: Optional[str] = None,
    extra_instructions: Optional[str] = None,
    max_new_tests: Optional[int] = None,
    log: bool = True,
) -> ClassGenerationResult:
    """
    Generates (or extends) the test file for a single Java class: resolves
    the test path, optionally resolves collaborators, calls the LLM, dedupes
    against existing tests, and builds the updated test file content. Does
    NOT write anything to disk — that's the caller's decision (see
    apply_or_suggest below), so batch callers like the coverage orchestrator
    can decide when/whether to write.
    """
    source_code = source_path.read_text(encoding="utf-8")
    class_name = injector.get_class_name(source_code)
    package = injector.get_package(source_code)

    test_path = injector.resolve_test_path(source_path, project_root)
    test_exists = test_path.exists()
    existing_test_code = test_path.read_text(encoding="utf-8") if test_exists else None

    collaborator_context = None
    if resolve_deps:
        roots = source_roots or [project_root / "src" / "main" / "java"]
        try:
            resolution = dependency_resolver.resolve_dependencies(
                source_file=source_path,
                source_roots=roots,
                dep_resolver_jar=dep_resolver_jar,
                classpath=classpath,
            )
            collaborator_context = dependency_resolver.build_collaborator_context(resolution)
            if log:
                n = len(resolution.get("dependencies", []))
                print(f"  Dependencies : resolved {n} project-local collaborator(s)"
                      f"{' - ' + ', '.join(d['className'] for d in resolution['dependencies']) if n else ''}")
        except dependency_resolver.DependencyResolutionError as e:
            if log:
                print(f"  Dependencies : resolution failed, falling back to single-file context ({e})",
                      file=sys.stderr)

    result = llm_client.generate_tests(
        source_code=source_code,
        existing_test_code=existing_test_code,
        class_name=class_name,
        coverage_hints=coverage_hint_text,
        collaborator_context=collaborator_context,
        model=model,
        api_key=api_key,
        mock=mock,
        extra_instructions=extra_instructions,
    )

    already = injector.existing_test_method_names(existing_test_code) if existing_test_code else set()
    new_tests = [t for t in result.tests if t["name"] not in already]
    skipped = [t for t in result.tests if t["name"] in already]

    if max_new_tests is not None:
        new_tests = new_tests[:max_new_tests]

    if not new_tests:
        return ClassGenerationResult(
            source_path=source_path, class_name=class_name, package=package,
            test_path=test_path, test_existed=test_exists, existing_test_code=existing_test_code,
            new_tests=[], skipped=skipped, imports=[], updated_code=None,
        )

    test_bodies = [t["body"] for t in new_tests]
    if test_exists:
        updated_code = injector.inject_into_existing(existing_test_code, result.imports, test_bodies)
    else:
        updated_code = injector.scaffold_test_file(package, class_name, result.imports, test_bodies)

    return ClassGenerationResult(
        source_path=source_path, class_name=class_name, package=package,
        test_path=test_path, test_existed=test_exists, existing_test_code=existing_test_code,
        new_tests=new_tests, skipped=skipped, imports=result.imports, updated_code=updated_code,
    )


def apply_or_suggest(result: ClassGenerationResult, apply: bool) -> Path:
    """
    Writes `result.updated_code` to the real test file (--apply) or to a
    sibling '<Test>.suggested.java' file (default). Never touches production
    source, never deletes anything, never wholesale-replaces an existing
    test file — always an additive inject/scaffold produced by
    generate_for_class. Returns the path actually written.
    """
    if apply:
        result.test_path.parent.mkdir(parents=True, exist_ok=True)
        result.test_path.write_text(result.updated_code, encoding="utf-8")
        return result.test_path

    suggestion_path = result.test_path.with_suffix(".suggested.java")
    suggestion_path.parent.mkdir(parents=True, exist_ok=True)
    suggestion_path.write_text(result.updated_code, encoding="utf-8")
    return suggestion_path


def main() -> int:
    args = build_arg_parser().parse_args()
    project_root: Path = args.project_root.resolve()

    if args.coverage:
        import coverage_orchestrator
        return coverage_orchestrator.run(args, project_root)

    if not args.source:
        print("error: --source is required unless --coverage is used.", file=sys.stderr)
        return 1

    source_path: Path = args.source.resolve()
    if not source_path.exists():
        print(f"error: source file not found: {source_path}", file=sys.stderr)
        return 1

    coverage_hints = None
    if args.coverage_csv:
        source_code = source_path.read_text(encoding="utf-8")
        class_name = injector.get_class_name(source_code)
        package = injector.get_package(source_code)
        coverage_hints = coverage_report.summarize_gaps(args.coverage_csv, package, class_name)

    classpath = resolve_maven_classpath_if_requested(args.auto_classpath, project_root)
    source_roots = args.source_roots or [project_root / "src" / "main" / "java"]

    result = generate_for_class(
        source_path=source_path,
        project_root=project_root,
        mock=args.mock,
        model=args.model,
        api_key=args.api_key,
        coverage_hint_text=coverage_hints,
        resolve_deps=args.resolve_deps,
        dep_resolver_jar=args.dep_resolver_jar,
        source_roots=source_roots,
        classpath=classpath,
        extra_instructions=args.instructions,
    )

    print(f"Source class : {result.package + '.' if result.package else ''}{result.class_name}")
    print(f"Test file    : {result.test_path} {'(exists)' if result.test_existed else '(will be created)'}")
    if coverage_hints:
        print(f"Coverage     : {coverage_hints}")
    print(f"Mode         : {'mock' if args.mock else 'live'} generation, "
          f"{'apply' if args.apply else 'suggestion-only'} injection")
    print("-" * 70)

    for t in result.skipped:
        print(f"  skip (already exists): {t['name']}")

    if not result.new_tests and not result.skipped:
        print("No new tests were generated (model found no gaps, or returned nothing).")
        return 0
    if not result.has_changes:
        print("All generated tests already exist in the test file. Nothing to do.")
        return 0

    for t in result.new_tests:
        print(f"  + {t['name']}")
    print("-" * 70)

    before = result.existing_test_code or ""
    written_path = apply_or_suggest(result, args.apply)
    if args.apply:
        print(f"Applied: {written_path}")
    else:
        print(f"Suggestion written (not applied): {written_path}")
        print("Run with --apply to inject directly into the real test file.")
    print()
    print_diff(before, result.updated_code, str(result.test_path))

    return 0


if __name__ == "__main__":
    sys.exit(main())
