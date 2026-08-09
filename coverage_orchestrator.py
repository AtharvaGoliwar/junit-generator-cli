"""
coverage_orchestrator.py
Drives the project-wide `--coverage` mode: analyze the Maven project,
establish a baseline JaCoCo report, build a prioritized queue of coverage
gaps across the whole project, generate targeted tests for the top batch
(reusing junit_gen.generate_for_class — the same pipeline the single-class
CLI path uses), apply them, re-run tests + JaCoCo, and repeat until the
coverage target is hit, an iteration produces no meaningful improvement, or
the iteration limit is reached.

Safety invariants (see project spec section 16), enforced here:
  * Never modifies production Java source — only test_path files, always
    via junit_gen.apply_or_suggest, which only injects/scaffolds (additive).
  * Never touches the project's pom.xml (see test_runner.py).
  * Never deletes or wholesale-replaces an existing test file.
  * If an iteration's applied changes break the build, that iteration is
    reverted (not left half-applied) and the bot stops rather than
    generating more tests on top of a known-broken state.
  * Without --apply, real test files ARE modified internally during the run
    (that's the only way to get real Maven/JaCoCo numbers back each
    iteration), but every one of those files is reverted to its exact
    pre-run content at the end, and the final accumulated result across all
    iterations is written to a '<Test>.suggested.java' sibling instead. So
    "no --apply" still means your repo is byte-identical when the run ends,
    it just no longer limits you to a single un-measured pass.
"""

import sys
from pathlib import Path
from typing import Dict, List, Optional

import coverage_gap_analyzer as gap_analyzer
import injector
import project_analyzer
import test_runner
from junit_gen import ClassGenerationResult, apply_or_suggest, generate_for_class


SEPARATOR = "=" * 60


def _snapshot(paths: List[Path]) -> Dict[Path, Optional[str]]:
    return {p: (p.read_text(encoding="utf-8") if p.exists() else None) for p in paths}


def _restore(snapshot: Dict[Path, Optional[str]]) -> None:
    for path, content in snapshot.items():
        if content is None:
            if path.exists():
                path.unlink()
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")


def _note_originals(paths: List[Path], session_originals: Dict[Path, Optional[str]]) -> None:
    """
    Records each path's pre-session content the FIRST time it's touched in
    this run (not per-iteration) — this is what lets suggestion-only mode
    apply changes internally across multiple iterations to get real JaCoCo
    numbers, then revert everything back to exactly how it started at the
    end, regardless of how many iterations happened in between.
    """
    for p in paths:
        if p not in session_originals:
            session_originals[p] = p.read_text(encoding="utf-8") if p.exists() else None


def _load_project_coverage(report_path: Path) -> gap_analyzer.ProjectCoverage:
    if report_path.suffix.lower() != ".xml":
        raise gap_analyzer.CoverageReportError(
            f"Found a JaCoCo report at {report_path}, but project-wide coverage mode needs "
            f"the XML report (jacoco.xml) for line/branch-level gap targeting — the CSV report "
            f"only has class-level percentages. Check that the jacoco-maven-plugin `report` "
            f"goal is producing XML output (it does by default)."
        )
    return gap_analyzer.parse_jacoco_xml(report_path)


def _print_coverage_banner(label: str, cov: gap_analyzer.ProjectCoverage) -> None:
    print(f"{label} coverage:")
    print(f"  Lines:    {cov.line_pct}%")
    print(f"  Branches: {cov.branch_pct}%")
    print(f"  Methods:  {cov.method_pct}%")


def _target_reached(cov: gap_analyzer.ProjectCoverage, target: float) -> bool:
    return cov.line_pct >= target and cov.branch_pct >= target


def run(args, project_root: Path) -> int:
    print(SEPARATOR)
    print(" JUnit Coverage Bot")
    print(SEPARATOR)
    print()
    print(f"Project: {project_root}")

    try:
        project_info = project_analyzer.analyze_project(project_root)
    except project_analyzer.ProjectAnalysisError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1

    print(f"pom.xml: {project_info.pom_path}")
    print(f"Source roots: {', '.join(str(r) for r in project_info.source_roots)}")
    print(f"JaCoCo: {'already configured (v' + str(project_info.jacoco_version) + ')' if project_info.jacoco_configured and project_info.jacoco_version else ('already configured' if project_info.jacoco_configured else 'not configured — will be invoked ad-hoc, pom.xml will not be modified')}")

    all_sources = project_analyzer.discover_source_files(project_info.source_roots)
    print(f"Java source files discovered: {len(all_sources)}")
    print()

    jacoco_version = args.jacoco_version or project_info.jacoco_version

    def run_maven_and_load_coverage(label: str):
        print(f"Running Maven tests{' + JaCoCo' if label else ''}...")
        try:
            maven_result = test_runner.run_tests_and_generate_coverage(
                project_root=project_root,
                jacoco_configured=project_info.jacoco_configured,
                jacoco_version=jacoco_version,
            )
        except RuntimeError as e:
            print(f"error: {e}", file=sys.stderr)
            return None, None
        if maven_result.timed_out:
            print("error: Maven run timed out.", file=sys.stderr)
            return maven_result, None
        if maven_result.compilation_failed:
            print("Compilation failed:", file=sys.stderr)
            for line in maven_result.compile_errors[:20]:
                print(f"  {line}", file=sys.stderr)
            return maven_result, None
        if not maven_result.build_succeeded:
            summary = maven_result.summary_line
            print(f"Maven tests failed{': ' + summary if summary else ''}.", file=sys.stderr)
            for name in maven_result.failed_tests[:20]:
                print(f"  FAILED: {name}", file=sys.stderr)
            return maven_result, None

        print("Tests passed." if maven_result.build_succeeded else "Tests completed.")
        report_path = test_runner.find_jacoco_report(project_root)
        if report_path is None:
            print("error: no JaCoCo report was produced (expected target/site/jacoco/jacoco.xml).",
                  file=sys.stderr)
            return maven_result, None
        try:
            cov = _load_project_coverage(report_path)
        except gap_analyzer.CoverageReportError as e:
            print(f"error: {e}", file=sys.stderr)
            return maven_result, None
        return maven_result, cov

    # --- Baseline ---
    maven_result, baseline_cov = run_maven_and_load_coverage("baseline")
    if baseline_cov is None:
        print()
        print("Could not establish a baseline coverage report; stopping.", file=sys.stderr)
        return 1

    print()
    _print_coverage_banner("Baseline", baseline_cov)
    print()

    if _target_reached(baseline_cov, args.coverage_target):
        print(f"Coverage target ({args.coverage_target}%) already reached. Nothing to do.")
        return 0

    if not args.apply:
        print("Note: --apply not set. Test files WILL be modified internally during this run "
              "so real coverage can be measured after each iteration, but everything is "
              "reverted at the end and the final result is written as .suggested.java files.")
        print()

    classpath = None
    if args.auto_classpath:
        from junit_gen import resolve_maven_classpath_if_requested
        classpath = resolve_maven_classpath_if_requested(True, project_root)

    total_new_tests = 0
    modified_files: set = set()
    session_originals: Dict[Path, Optional[str]] = {}
    current_cov = baseline_cov
    iterations_run = 0
    stop_reason = None

    for iteration in range(1, args.max_iterations + 1):
        iterations_run = iteration
        queue = gap_analyzer.build_prioritized_queue(
            current_cov, project_info.source_roots, coverage_target=args.coverage_target,
        )
        if not queue:
            stop_reason = "no remaining coverage gaps"
            break

        batch = [g for g in queue if g.source_path is not None][: args.batch_size]
        unresolved = [g for g in queue[: args.batch_size] if g.source_path is None]
        for g in unresolved:
            print(f"  (skipping {g.coverage.class_name}: could not locate its source file under "
                  f"the discovered source roots)")

        if not batch:
            stop_reason = "remaining gap classes' source files could not be located"
            break

        print(f"Iteration {iteration}/{args.max_iterations}")
        print()
        total_uncovered_lines = sum(g.coverage.line_missed for g in queue)
        total_uncovered_branches = sum(g.coverage.branch_missed for g in queue)
        print(f"Coverage gaps discovered:")
        print(f"  Classes:            {len(queue)}")
        print(f"  Uncovered lines:    {total_uncovered_lines}")
        print(f"  Uncovered branches: {total_uncovered_branches}")
        print()
        print("Generating tests...")
        print()

        results: List[ClassGenerationResult] = []
        for idx, gap in enumerate(batch, start=1):
            cov = gap.coverage
            print(f"[{idx}/{len(batch)}] {cov.class_name}")
            source_code = gap.source_path.read_text(encoding="utf-8")
            hint_text = gap_analyzer.format_gap_hint(gap, source_code=source_code)
            try:
                result = generate_for_class(
                    source_path=gap.source_path,
                    project_root=project_root,
                    mock=args.mock,
                    model=args.model,
                    api_key=args.api_key,
                    coverage_hint_text=hint_text,
                    resolve_deps=args.resolve_deps,
                    dep_resolver_jar=args.dep_resolver_jar,
                    source_roots=project_info.source_roots,
                    classpath=classpath,
                    extra_instructions=args.instructions,
                    max_new_tests=args.max_tests_per_class,
                    log=False,
                )
            except Exception as e:
                print(f"      ! generation failed: {e}", file=sys.stderr)
                continue

            if result.has_changes:
                print(f"      + {len(result.new_tests)} test(s) generated")
                results.append(result)
            elif result.skipped:
                print(f"      = {len(result.skipped)} test(s) already present, nothing new")
            else:
                print(f"      (no new tests generated)")

        print()
        if not results:
            stop_reason = "no new tests could be generated for this iteration's targets"
            break

        print("Files to be modified:")
        for r in results:
            print(f"  - {r.test_path}")
        print()

        touched_paths = [r.test_path for r in results]
        _note_originals(touched_paths, session_originals)
        backup = _snapshot(touched_paths)
        for r in results:
            apply_or_suggest(r, apply=True)

        maven_result, new_cov = run_maven_and_load_coverage("post-generation")

        if new_cov is None:
            print()
            print("Build/tests failed after applying this iteration's tests. Attempting one "
                  "corrective retry with the failure output fed back to the generator...")
            failure_snippet = "\n".join(
                (maven_result.compile_errors or maven_result.failed_tests or
                 [maven_result.summary_line or "(no summary available)"])[:20]
            )
            _restore(backup)

            retry_results: List[ClassGenerationResult] = []
            for r in results:
                gap = next(g for g in batch if g.source_path == r.source_path)
                source_code = gap.source_path.read_text(encoding="utf-8")
                hint_text = gap_analyzer.format_gap_hint(gap, source_code=source_code)
                fix_instructions = (
                    f"{args.instructions + chr(10) if args.instructions else ''}"
                    f"IMPORTANT: a previous attempt at tests for this class caused this Maven "
                    f"build/test failure — fix the generated tests so they compile and pass:\n"
                    f"{failure_snippet}"
                )
                try:
                    retry_result = generate_for_class(
                        source_path=gap.source_path,
                        project_root=project_root,
                        mock=args.mock,
                        model=args.model,
                        api_key=args.api_key,
                        coverage_hint_text=hint_text,
                        resolve_deps=args.resolve_deps,
                        dep_resolver_jar=args.dep_resolver_jar,
                        source_roots=project_info.source_roots,
                        classpath=classpath,
                        extra_instructions=fix_instructions,
                        max_new_tests=args.max_tests_per_class,
                        log=False,
                    )
                except Exception as e:
                    print(f"  ! retry generation failed for {r.class_name}: {e}", file=sys.stderr)
                    continue
                if retry_result.has_changes:
                    retry_results.append(retry_result)

            if not retry_results:
                print("Retry produced no usable tests. Reverting this iteration and stopping.",
                      file=sys.stderr)
                stop_reason = "unrecoverable build/test failure"
                break

            backup2 = _snapshot([r.test_path for r in retry_results])
            _note_originals([r.test_path for r in retry_results], session_originals)
            for r in retry_results:
                apply_or_suggest(r, apply=True)

            maven_result, new_cov = run_maven_and_load_coverage("retry")
            if new_cov is None:
                print("Retry still failed. Reverting this iteration and stopping.", file=sys.stderr)
                _restore(backup2)
                _restore(backup)
                stop_reason = "unrecoverable build/test failure after retry"
                break

            results = retry_results
            touched_paths = [r.test_path for r in retry_results]

        for p in touched_paths:
            modified_files.add(p)
        total_new_tests += sum(len(r.new_tests) for r in results)

        print()
        print("Generating JaCoCo report... done")
        print()
        line_before, branch_before, method_before = current_cov.line_pct, current_cov.branch_pct, current_cov.method_pct
        print("Coverage:")
        print(f"  Lines:    {line_before}% \u2192 {new_cov.line_pct}%  ({new_cov.line_pct - line_before:+.1f}%)")
        print(f"  Branches: {branch_before}% \u2192 {new_cov.branch_pct}%  ({new_cov.branch_pct - branch_before:+.1f}%)")
        print(f"  Methods:  {method_before}% \u2192 {new_cov.method_pct}%  ({new_cov.method_pct - method_before:+.1f}%)")
        print()

        gain = (new_cov.line_pct - line_before) + (new_cov.branch_pct - branch_before)
        if _target_reached(new_cov, args.coverage_target):
            current_cov = new_cov
            stop_reason = "target reached"
            break
        if gain < args.min_coverage_gain:
            current_cov = new_cov
            stop_reason = "no meaningful coverage improvement"
            break

        current_cov = new_cov

    else:
        stop_reason = "iteration limit reached"

    suggested_paths: List[Path] = []
    if not args.apply and modified_files:
        for p in sorted(modified_files):
            final_content = p.read_text(encoding="utf-8") if p.exists() else None
            original_content = session_originals.get(p)
            if final_content is not None:
                suggestion_path = p.with_suffix(".suggested.java")
                suggestion_path.parent.mkdir(parents=True, exist_ok=True)
                suggestion_path.write_text(final_content, encoding="utf-8")
                suggested_paths.append(suggestion_path)
            if original_content is None:
                if p.exists():
                    p.unlink()
            else:
                p.write_text(original_content, encoding="utf-8")

    print(SEPARATOR)
    print(" Coverage Improvement Complete" if args.apply else " Coverage Suggestions Complete")
    print(SEPARATOR)
    print()
    print("Final coverage:" if args.apply else "Coverage reached during the session (real test files have been reverted):")
    print(f"  Lines:    {current_cov.line_pct}%")
    print(f"  Branches: {current_cov.branch_pct}%")
    print(f"  Methods:  {current_cov.method_pct}%")
    print()
    print(f"Tests generated: {total_new_tests}")
    print(f"Test files {'modified' if args.apply else 'suggested'}: {len(modified_files)}")
    print(f"Iterations: {iterations_run}")
    print(f"Stop reason: {stop_reason or 'unknown'}")
    print()
    print(f"Coverage target: {args.coverage_target}%")
    print("\u2713 Target reached" if _target_reached(current_cov, args.coverage_target) else "\u2717 Target not reached")

    if not args.apply and suggested_paths:
        print()
        print("Suggestions written (real files reverted to their original content):")
        for p in suggested_paths:
            print(f"  {p}")
        print("Run the same command with --apply to inject these for real.")

    return 0
