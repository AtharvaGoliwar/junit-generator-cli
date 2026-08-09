# junit-generator

A CLI tool that generates JUnit 5 test methods for a Java class and injects
them directly into the correct test file, following Maven/Gradle convention
(`src/main/java/...` → `src/test/java/...FooTest.java`).

It has two modes:

1. **Direct mode** (`--source`) — point it at one class, get tests for that
   class. This is the original tool.
2. **Project-wide coverage mode** (`--coverage`) — point it at a Maven
   project root, and it automatically discovers every class, runs your
   tests + JaCoCo, prioritizes the classes/lines/branches with the biggest
   coverage gaps, generates targeted tests for them, re-runs everything, and
   repeats until a coverage target is hit or nothing more is worth doing.
   You never select a class by hand.

Both modes default to **suggestion-only**: nothing real gets permanently
modified unless you pass `--apply`. In `--coverage` mode this still means
the loop fully iterates against real Maven/JaCoCo runs internally (see
"Suggestion-only vs `--apply`" below) — it just reverts everything at the
end instead of a single un-measured pass.

## Files

| File                       | Purpose                                                                                                                                                                                                                                          |
| -------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `junit_gen.py`             | CLI entry point for both modes; also holds the shared `generate_for_class()` pipeline both modes call                                                                                                                                            |
| `llm_client.py`            | Calls the Gemini API to generate test methods; loads `.env` automatically; also has `--mock` for offline testing                                                                                                                                 |
| `injector.py`              | Maps source → test path, parses existing test files, injects new methods/imports (string/comment-aware, class-scoped)                                                                                                                            |
| `coverage_report.py`       | Parses a JaCoCo **CSV** report for single-class `--coverage-csv` targeting (class-level percentages only)                                                                                                                                        |
| `dependency_resolver.py`   | Calls the `dep-resolver` Java helper to resolve a class's real project-local collaborators                                                                                                                                                       |
| `project_analyzer.py`      | Discovers Maven project layout (pom.xml, source roots, JaCoCo config) without needing `--source`                                                                                                                                                 |
| `coverage_gap_analyzer.py` | Parses JaCoCo **XML** for line/branch-level gaps and builds the prioritized, project-wide queue                                                                                                                                                  |
| `test_runner.py`           | Runs `mvn test` + JaCoCo report generation, without ever writing to the project's `pom.xml`; resolves the real `mvn`/`mvn.cmd` executable cross-platform                                                                                         |
| `coverage_orchestrator.py` | Drives the project-wide iterative coverage-improvement loop, including the apply-then-revert logic for suggestion-only sessions                                                                                                                  |
| `coverage_state.py`        | Persists a per-class "how many times has the bot tried this" ledger across separate CLI invocations, so live (non-deterministic) generation can't pile up unbounded near-duplicate tests on a class that isn't actually closing its coverage gap |
| `dep-resolver/`            | Standalone Java helper (JavaParser + Symbol Solver) used by `dependency_resolver.py`                                                                                                                                                             |
| `sample-project/`          | A tiny Maven-style project to try the tool against                                                                                                                                                                                               |

`sample-project` layout:

```
sample-project/
  src/main/java/com/example/folder1/Calculator.java        <- has an existing partial test file
  src/main/java/com/example/folder2/StringUtils.java        <- has NO test file yet
  src/main/java/com/example/folder2/HalfUpRoundingStrategy.java  <- has real coverage gaps (good for --coverage demos)
  src/main/java/com/example/folder3/OrderService.java       <- depends on other project classes (good for --resolve-deps demos)
  src/test/java/com/example/folder1/CalculatorTest.java
  pom.xml                                                    <- already has jacoco-maven-plugin configured
```

## Install

```bash
pip install -r requirements.txt        # only needed for live generation, not --mock
```

Then set your API key via a `.env` file (loaded automatically at startup —
no need to `export` it yourself):

```bash
cp .env.example .env
# then edit .env and set:
# GEMINI_API_KEY=your-actual-key-here
```

`.env` is already in `.gitignore`, so it won't get committed by accident.
(`--api-key` on the command line still works too, and overrides `.env`.)

Project-wide `--coverage` mode also needs `mvn` and a JDK on your `PATH`.
On Windows, `mvn` is really `mvn.cmd` — `test_runner.py` resolves this for
you via `shutil.which`, so no extra setup is needed beyond `mvn -v` working
in the terminal you're launching the tool from.

## Optional: install it as a real CLI command

By default you run the tool as `python3 junit_gen.py ...` from inside the
repo. If you'd rather run it as a plain `junit-gen` command from anywhere
(no `python3`, no relative paths), a `pyproject.toml` is already set up for
this:

```bash
pip install -e .
```

That installs a `junit-gen` console script backed by this same codebase —
editable, so any changes you make to the `.py` files take effect immediately
without reinstalling. Verify it:

```bash
junit-gen --project-root /path/to/your/java/project --coverage --mock
```

Both modes work identically under the new name — `junit-gen --source ...`
for a single class, `junit-gen --project-root ... --coverage` for the
project-wide bot. There's deliberately only one command name (`junit-gen`)
rather than a separate `junit-bot` for coverage mode: it's the same tool,
the same shared generation pipeline, and the same `--project-root` you'd
already be passing either way — one binary with a mode flag is simpler to
remember and script around than two.

If you'd rather not install it at all, everything above works exactly the
same with `python3 junit_gen.py` in place of `junit-gen` — the console
script is a convenience, not a requirement.

## Try it immediately, offline (no API key needed)

```bash
# 1. Inject into an EXISTING test file, suggestion-only (default — nothing is modified)
python3 junit_gen.py \
  --source sample-project/src/main/java/com/example/folder1/Calculator.java \
  --project-root sample-project \
  --mock
# -> writes CalculatorTest.suggested.java next to the real file, prints a diff

# 2. Create a BRAND NEW test file and apply it directly
python3 junit_gen.py \
  --source sample-project/src/main/java/com/example/folder2/StringUtils.java \
  --project-root sample-project \
  --mock --apply
# -> creates sample-project/src/test/java/com/example/folder2/StringUtilsTest.java

# 3. Run it again — it detects the test already exists and skips it (idempotent)
python3 junit_gen.py \
  --source sample-project/src/main/java/com/example/folder2/StringUtils.java \
  --project-root sample-project \
  --mock --apply
```

## Live generation (direct mode)

```bash
python3 junit_gen.py \
  --source sample-project/src/main/java/com/example/folder1/Calculator.java \
  --project-root sample-project
# suggestion-only by default; add --apply to inject directly
```

With coverage-gap targeting for a single class (after running
`mvn test jacoco:report` in a real project):

```bash
python3 junit_gen.py \
  --source src/main/java/com/example/folder1/Calculator.java \
  --project-root . \
  --coverage-csv target/site/jacoco/jacoco.csv \
  --apply
```

**Note on live-generation determinism:** repeated runs of the same command
against unchanged source aren't guaranteed byte-identical, since the model
isn't deterministic even at `temperature=0.0`. Duplicate detection is by
exact test-method name, so a differently-named-but-equivalent test from a
second run won't be caught as a duplicate. The prompt explicitly tells the
model to return no tests if it judges the existing test file already covers
the class adequately, which helps, but isn't a hard guarantee — `--mock`
mode, by contrast, is fully deterministic and idempotent since it always
returns the same test name for the same class. `--coverage` mode has an
additional, sturdier safeguard for this — see the attempt-ledger section
below.

## Project-wide coverage mode (`--coverage`)

Give it a project root — no `--source` needed. It discovers every class,
establishes a baseline with `mvn test` + JaCoCo, builds a prioritized queue
of coverage gaps (by uncovered branches, then lines, then methods, then
overall deficit), generates tests for the top batch, injects them, re-runs
tests, re-measures coverage, and repeats.

```bash
python3 junit_gen.py --project-root . --coverage --coverage-target 90 \
  --max-iterations 5 --batch-size 8
# suggestion-only by default (see below); add --apply to keep the changes for real
```

### Suggestion-only vs `--apply`

Both modes run the **exact same iterative loop** — real `mvn test`, real
JaCoCo reports, real coverage numbers, every iteration. The only difference
is what happens to the files at the end:

```
--apply set:
  baseline → generate → inject for real → mvn test → measure → repeat → stop
  (real test files are left exactly as the loop produced them)

--apply NOT set:
  baseline → generate → inject for real → mvn test → measure → repeat → stop
  → write the final accumulated result per file to <Test>.suggested.java
  → revert every real test file to its exact pre-run content
```

This means suggestion-only runs take roughly the same time as `--apply`
runs (same number of Maven invocations) — that's the necessary cost of
getting genuine, coverage-verified results instead of a single guess. Your
repo is byte-identical to before the run either way when `--apply` is
omitted; verify with `git status` / `git diff` after a run.

### Persisted attempt ledger (`--max-attempts-per-class`)

Because live generation isn't deterministic, a class whose generated tests
don't actually close its coverage gap (a shallow assertion, a test that
gets reverted for failing, etc.) would otherwise keep coming back to the top
of the priority queue on every future invocation and accumulating more
differently-named tests forever. `coverage_state.py` tracks, per class,
how many times the bot has already tried it — stored in
`.junit-coverage-bot-state.json` in your project root — and once a class
hits `--max-attempts-per-class` (default `3`) attempts without reaching the
coverage target, it's excluded from future queues and reported as such
instead of silently piling on more tests. A class's counter resets if its
coverage measurably improves. Delete the state file (or pass
`--reset-coverage-state`) any time to give every class a fresh budget — it
only affects prioritization, never your source or test files.

### Coverage-mode flags

| Flag                       | Default  | Meaning                                                                                                                    |
| -------------------------- | -------- | -------------------------------------------------------------------------------------------------------------------------- |
| `--coverage`               | off      | Enables project-wide mode. `--source` is not required with this.                                                           |
| `--coverage-target`        | `90`     | Stop once project-wide line **and** branch coverage both reach this %.                                                     |
| `--max-iterations`         | `5`      | Hard cap on generate → test → measure cycles.                                                                              |
| `--batch-size`             | `8`      | How many classes to target per iteration.                                                                                  |
| `--min-coverage-gain`      | `0.5`    | Minimum combined line+branch percentage-point gain an iteration must produce, or the bot stops.                            |
| `--jacoco-version`         | `0.8.11` | Version used when invoking JaCoCo ad-hoc (only matters if the project doesn't already configure JaCoCo).                   |
| `--max-tests-per-class`    | none     | Optional cap on new test methods accepted per class per iteration.                                                         |
| `--max-attempts-per-class` | `3`      | Stop targeting a class after this many attempts across separate runs without reaching the target. `0` disables the ledger. |
| `--reset-coverage-state`   | off      | Delete the persisted attempt ledger before running.                                                                        |

All the direct-mode flags (`--apply`, `--mock`, `--resolve-deps`,
`--auto-classpath`, `--model`, `--api-key`, `--instructions`) work the same
way in coverage mode — they're applied to every class the orchestrator
targets.

### How it decides what to work on

`jacoco.xml` (not the CSV — only XML has per-line/branch detail) is parsed
into, per class: uncovered lines, partially-covered lines, and lines with
uncovered branches (e.g. an `if` where only the `TRUE` side was ever taken).
Each class gets a priority score weighted toward branches, since each
uncovered branch is a distinct untested code path:

```
score = 3 × uncovered_branches + 1.5 × uncovered_lines
      + 2 × uncovered_methods + 0.5 × (100 - line%) + 0.5 × (100 - branch%)
```

The model is given the actual uncovered line numbers, which branches are
missing, the surrounding source with the gap lines marked, and an explicit
instruction to target those lines/branches specifically — not a generic
"write tests for this class" prompt.

### Safety behavior

- Only files under the test source tree are ever written — production
  `src/main` code is never touched.
- `pom.xml` is never modified. If JaCoCo isn't already configured, it's
  invoked ad-hoc via fully-qualified goal coordinates
  (`org.jacoco:jacoco-maven-plugin:<version>:prepare-agent`/`:report`)
  instead of being added to the pom.
- Existing test methods are never deleted or replaced — new tests are only
  ever appended.
- `--apply` is required to permanently keep real test-file changes, in both
  direct and coverage mode. Without it, coverage mode still injects
  internally to measure real coverage, but reverts every touched file to
  its original content at the end and writes the final result to
  `.suggested.java` instead (see "Suggestion-only vs `--apply`" above).
- Before applying, it prints exactly which test files will be touched.
- If applying a batch of generated tests breaks the build (compile error or
  test failure), that iteration is reverted, one corrective retry is
  attempted with the Maven failure fed back into the prompt, and if that
  also fails the bot reverts and stops rather than generating more tests on
  top of a known-broken state — this revert happens regardless of whether
  `--apply` was passed.
- The persisted attempt ledger (above) prevents unbounded near-duplicate
  test accumulation across repeated invocations of live generation.

### Large-project considerations

Each class's prompt only includes: its own source, its coverage-gap detail,
its existing test file (if any), and (with `--resolve-deps`) its resolved
project-local collaborators — never the rest of the codebase. Iterations are
batched (`--batch-size`) rather than firing one LLM call per class in the
whole project at once.

For projects with deep or wide dependency graphs between classes, see
`--resolve-deps` below — by default a class's collaborators are invisible to
the model, which matters more as inter-class complexity grows.

## Cross-file dependency resolution (`--resolve-deps`)

By default the tool only sends the single class-under-test to the model. If
that class depends on other project classes (constructor-injected
collaborators, method calls into another package, etc.), the model has to
guess their behavior. `--resolve-deps` fixes this using a **real, compiler-
grade AST + type resolver** (JavaParser's Symbol Solver) instead of guessing
from text — it correctly handles the class actually being in a different
package, generics, inherited members, and so on. Works in both direct mode
and `--coverage` mode.

`sample-project/src/main/java/com/example/folder3/OrderService.java` exists
specifically to demonstrate this: it depends on `Calculator` (folder1) and
`StringUtils` (folder2, via `Calculator`'s own `RoundingStrategy`
dependency), so generating good tests for it requires knowing those classes'
real method signatures.

### How it works

1. `dep-resolver/` is a tiny standalone Java project (JavaParser + Symbol
   Solver) that, given a target `.java` file and the project's source roots,
   parses the file's AST and resolves every field type, constructor/method
   parameter type, `new X(...)` target, and method-call receiver type back to
   its declaring class — filtering out anything that isn't backed by a
   source file in your project (i.e. dropping JDK/library types, keeping only
   real project-local collaborators). It prints the result as JSON.
2. `dependency_resolver.py` shells out to that jar, parses the JSON, and
   builds a bounded "collaborator context" block: small collaborators get
   their **full source** included, larger ones get a **signature-only stub**
   (so context size scales with "how many classes does this one touch," not
   with total codebase size).
3. That block gets folded into the same prompt as the class-under-test, with
   explicit instructions to the model: use the real signatures, mock
   interface-only stubs rather than inventing behavior for them.

### Build the resolver (required once, on your machine)

```bash
cd dep-resolver
mvn -q package
# produces dep-resolver/target/dep-resolver.jar
```

Double check `javaparser.version` in `dep-resolver/pom.xml` against
https://mvnrepository.com/artifact/com.github.javaparser/javaparser-symbol-solver-core
in case a newer version has shipped, and report back any `javac`/`mvn
package` errors so they can be fixed.

### Run it

```bash
# Offline pipeline test (mock generation, but REAL dependency resolution)
python3 junit_gen.py \
  --source sample-project/src/main/java/com/example/folder3/OrderService.java \
  --project-root sample-project \
  --resolve-deps --mock

# Live generation with resolved collaborators
python3 junit_gen.py \
  --source sample-project/src/main/java/com/example/folder3/OrderService.java \
  --project-root sample-project \
  --resolve-deps --apply

# Same, but project-wide
python3 junit_gen.py --project-root sample-project --coverage --resolve-deps --apply
```

Add `--auto-classpath` if you also want library types (not just project-local
ones) resolved correctly — it shells out to `mvn dependency:build-classpath`
first. This matters if a project class extends/implements a _library_
class/interface and you need its inherited members resolved; it's not
required for the common case of one project class depending on another.

If the jar isn't built yet, or `java`/the jar fails for any reason,
`--resolve-deps` fails **soft**: it prints a warning to stderr and falls back
to the original single-file prompt rather than crashing the run.

### What it deliberately does NOT do

- It doesn't do transitive resolution (collaborators-of-collaborators). One
  hop is usually enough for unit tests and keeps the prompt bounded; going
  deeper risks pulling in large swaths of the codebase for diminishing
  return. For a class with a genuinely deep dependency chain, only its
  immediate collaborators get real signatures — anything further out is
  invisible to the model unless it's also reachable as a one-hop dependency
  of one of those collaborators in a later run.
- It doesn't resolve callers of the class-under-test (who _uses_ this class),
  only its own dependencies — that direction matters more for integration
  tests than unit tests.
- It re-runs full resolution on every invocation rather than caching a
  project-wide symbol index. Fine for one-off/PR-triggered runs; if you're
  running this across many classes with heavy interdependency in one CI job,
  the next optimization would be having the Java helper build a whole-project
  index once and answer many queries against it in one process, instead of
  re-parsing per class.

## Key design choices

- **Suggestion-only by default, in a way that still gets real answers.**
  Direct mode writes a `<Test>.suggested.java` sibling and a diff without
  `--apply`. Coverage mode still runs its full iterative loop against real
  Maven/JaCoCo without `--apply` — it just reverts real files at the end
  instead of skipping the measurement entirely.
- **Few-shot from the existing test file.** If a test file already exists,
  its full contents (imports, naming style, assertion library) are sent to
  the model so new tests match house style, and duplicate method names are
  detected and skipped automatically.
- **Real coverage-gap targeting, not just percentages.** Direct mode's
  `--coverage-csv` gives class-level percentages; `--coverage` mode parses
  JaCoCo's XML report for the actual uncovered line numbers and branches and
  puts them in the prompt, so the model is told exactly what to exercise.
- **Class-scoped, string/comment-aware injection.** New test methods are
  inserted before the _target class's own_ closing brace, found via a
  brace-depth scan that correctly skips braces inside string/char literals
  and comments — not "the last `}` in the file."
- **No behavior change to source.** The tool only ever writes to the test
  tree; it never touches `src/main` or `pom.xml`.
- **Project-wide mode never asks you to pick a class.** It discovers,
  prioritizes, and iterates automatically — designed for projects with
  hundreds or thousands of classes, where manual selection doesn't scale.
- **Bounded, persisted attempt budget per class.** `coverage_state.py`
  guards against a non-deterministic live model quietly accumulating more
  and more tests on a class it can't actually get past, across separate
  invocations of the bot.

## What's stubbed vs. what you'd add for production use

- **Compile-run-retry loop**: implemented for `--coverage` mode (one
  corrective retry per iteration, with the Maven failure output fed back
  into the prompt via `extra_instructions`, then revert-and-stop if it still
  fails). Direct (`--source`) mode does not run this loop itself — wire it
  up the same way if you want single-class runs to self-correct too.
- **Java parsing**: class/package/import/test-method-name extraction uses
  `javalang` (a pure-Python parser) with a regex fallback if `javalang`
  isn't installed or can't parse a file. Injection point-finding uses a
  dependency-free brace-depth scanner. Neither needs a JVM.
- **Duplicate detection is name-based**, not semantic — see the
  "Note on live-generation determinism" callout above. The persisted attempt
  ledger bounds the damage in `--coverage` mode; direct mode has no
  equivalent yet. A more robust version would compare method _bodies_ or the
  specific line/branch each test actually exercises, rather than just names.
- **Model name**: defaults to whatever `llm_client.DEFAULT_MODEL` is set to;
  pass `--model` to override. Note the live generation path currently calls
  the **Gemini** API (`google-genai`, reading `GEMINI_API_KEY` from `.env` or
  the environment), not Anthropic, despite some naming/docs elsewhere
  referring to Claude/Anthropic — check `llm_client.py` if you're wiring in a
  different provider.
- **No retry on transient API errors** (e.g. Gemini `503 UNAVAILABLE` under
  load). A single failed generation call currently drops that class for the
  iteration rather than retrying with backoff — worth adding for long,
  unattended `--coverage` runs.
- **Gradle**: not supported. `--coverage` mode requires a `pom.xml`.
- **Transitive dependency resolution / caching a whole-project symbol
  index**: see the "what it deliberately does NOT do" section above.
