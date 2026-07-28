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

  # Live generation with coverage-gap targeting
  python junit_gen.py --source src/main/java/com/example/folder1/Calculator.java \\
                       --project-root . --coverage-csv target/site/jacoco/jacoco.csv --apply
"""

import argparse
import difflib
import sys
from pathlib import Path

import coverage_report
import dependency_resolver
import injector
import llm_client


def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Generate and inject JUnit 5 tests for a Java class.")
    p.add_argument("--source", required=True, type=Path,
                    help="Path to the Java source file under src/main/java/...")
    p.add_argument("--project-root", required=True, type=Path,
                    help="Root of the Maven/Gradle project (the dir containing src/).")
    p.add_argument("--apply", action="store_true",
                    help="Inject directly into the real test file. Without this flag, "
                         "a '<Test>.suggested.java' file is written instead (PR-suggestion mode).")
    p.add_argument("--mock", action="store_true",
                    help="Skip the API call and use a deterministic fake response. "
                         "Useful for testing the CLI's file discovery/injection logic offline.")
    p.add_argument("--coverage-csv", type=Path, default=None,
                    help="Path to a JaCoCo CSV report, used to target coverage gaps.")
    p.add_argument("--resolve-deps", action="store_true",
                    help="Resolve the class's real project-local collaborators via the Java "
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
                    help=f"Anthropic model to use (default: {llm_client.DEFAULT_MODEL}).")
    p.add_argument("--api-key", default=None,
                    help="Anthropic API key. Defaults to the ANTHROPIC_API_KEY env var.")
    p.add_argument("--instructions", default=None,
                    help="Extra free-text instructions to append to the generation prompt "
                         "(e.g. 'use Mockito for the repository dependency').")
    return p


def print_diff(before: str, after: str, path_label: str) -> None:
    diff = difflib.unified_diff(
        before.splitlines(keepends=True),
        after.splitlines(keepends=True),
        fromfile=f"{path_label} (before)",
        tofile=f"{path_label} (after)",
    )
    sys.stdout.writelines(diff)


def resolve_maven_classpath_if_requested(args, project_root: Path):
    if not args.auto_classpath:
        return None
    cp = dependency_resolver.resolve_maven_classpath(project_root)
    if cp is None:
        print("Dependencies : --auto-classpath requested but `mvn dependency:build-classpath` "
              "failed; continuing with project-local resolution only.", file=sys.stderr)
    return cp


def main() -> int:
    args = build_arg_parser().parse_args()

    source_path: Path = args.source.resolve()
    project_root: Path = args.project_root.resolve()

    if not source_path.exists():
        print(f"error: source file not found: {source_path}", file=sys.stderr)
        return 1

    source_code = source_path.read_text(encoding="utf-8")
    class_name = injector.get_class_name(source_code)
    package = injector.get_package(source_code)

    test_path = injector.resolve_test_path(source_path, project_root)
    test_exists = test_path.exists()
    existing_test_code = test_path.read_text(encoding="utf-8") if test_exists else None

    coverage_hints = None
    if args.coverage_csv:
        coverage_hints = coverage_report.summarize_gaps(args.coverage_csv, package, class_name)

    collaborator_context = None
    if args.resolve_deps:
        source_roots = args.source_roots or [project_root / "src" / "main" / "java"]
        classpath = resolve_maven_classpath_if_requested(args, project_root)
        try:
            resolution = dependency_resolver.resolve_dependencies(
                source_file=source_path,
                source_roots=source_roots,
                dep_resolver_jar=args.dep_resolver_jar,
                classpath=classpath,
            )
            collaborator_context = dependency_resolver.build_collaborator_context(resolution)
            n = len(resolution.get("dependencies", []))
            print(f"Dependencies : resolved {n} project-local collaborator(s)"
                  f"{' - ' + ', '.join(d['className'] for d in resolution['dependencies']) if n else ''}")
        except dependency_resolver.DependencyResolutionError as e:
            print(f"Dependencies : resolution failed, falling back to single-file context ({e})",
                  file=sys.stderr)

    print(f"Source class : {package + '.' if package else ''}{class_name}")
    print(f"Test file    : {test_path} {'(exists)' if test_exists else '(will be created)'}")
    if coverage_hints:
        print(f"Coverage     : {coverage_hints}")
    print(f"Mode         : {'mock' if args.mock else 'live'} generation, "
          f"{'apply' if args.apply else 'suggestion-only'} injection")
    print("-" * 70)

    result = llm_client.generate_tests(
        source_code=source_code,
        existing_test_code=existing_test_code,
        class_name=class_name,
        coverage_hints=coverage_hints,
        collaborator_context=collaborator_context,
        model=args.model,
        api_key=args.api_key,
        mock=args.mock,
        extra_instructions=args.instructions,
    )

    if not result.tests:
        print("No new tests were generated (model found no gaps, or returned nothing).")
        return 0

    # Skip anything that duplicates an already-existing test method name.
    already = injector.existing_test_method_names(existing_test_code) if existing_test_code else set()
    new_tests = [t for t in result.tests if t["name"] not in already]
    skipped = [t for t in result.tests if t["name"] in already]

    for t in skipped:
        print(f"  skip (already exists): {t['name']}")

    if not new_tests:
        print("All generated tests already exist in the test file. Nothing to do.")
        return 0

    test_bodies = [t["body"] for t in new_tests]
    for t in new_tests:
        print(f"  + {t['name']}")

    if test_exists:
        updated_code = injector.inject_into_existing(existing_test_code, result.imports, test_bodies)
    else:
        updated_code = injector.scaffold_test_file(package, class_name, result.imports, test_bodies)

    print("-" * 70)

    if args.apply:
        test_path.parent.mkdir(parents=True, exist_ok=True)
        before = existing_test_code or ""
        test_path.write_text(updated_code, encoding="utf-8")
        print(f"Applied: {test_path}")
        print()
        print_diff(before, updated_code, str(test_path))
    else:
        suggestion_path = test_path.with_suffix(".suggested.java")
        suggestion_path.parent.mkdir(parents=True, exist_ok=True)
        suggestion_path.write_text(updated_code, encoding="utf-8")
        print(f"Suggestion written (not applied): {suggestion_path}")
        print("Run with --apply to inject directly into the real test file.")
        print()
        before = existing_test_code or ""
        print_diff(before, updated_code, str(test_path))

    return 0


if __name__ == "__main__":
    sys.exit(main())
