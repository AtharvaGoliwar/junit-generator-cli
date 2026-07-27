# junit-generator

A CLI tool that generates JUnit 5 test methods for a Java class and injects
them directly into the correct test file, following Maven/Gradle convention
(`src/main/java/...` → `src/test/java/...FooTest.java`).

## Files

| File | Purpose |
|---|---|
| `junit_gen.py` | CLI entry point |
| `llm_client.py` | Calls the Anthropic API to generate test methods; also has `--mock` for offline testing |
| `injector.py` | Maps source → test path, parses existing test files, injects new methods/imports |
| `coverage.py` | Parses a JaCoCo CSV report to build coverage-gap hints for the prompt |
| `sample-project/` | A tiny Maven-style project to try the tool against |

`sample-project` layout (matches the structure you asked for):

```
sample-project/
  src/main/java/com/example/folder1/Calculator.java      <- has an existing partial test file
  src/main/java/com/example/folder2/StringUtils.java      <- has NO test file yet
  src/test/java/com/example/folder1/CalculatorTest.java
  src/test/java/com/example/folder2/...                   <- doesn't exist until you run the tool
```

## Install

```bash
pip install -r requirements.txt        # only needed for live generation, not --mock
export ANTHROPIC_API_KEY=sk-ant-...
```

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

## Live generation (real Claude output)

```bash
python3 junit_gen.py \
  --source sample-project/src/main/java/com/example/folder1/Calculator.java \
  --project-root sample-project
# suggestion-only by default; add --apply to inject directly
```

With coverage-gap targeting (after running `mvn test jacoco:report` in a real project):

```bash
python3 junit_gen.py \
  --source src/main/java/com/example/folder1/Calculator.java \
  --project-root . \
  --coverage-csv target/site/jacoco/jacoco.csv \
  --apply
```

## Cross-file dependency resolution (`--resolve-deps`)

By default the tool only sends the single class-under-test to the model. If
that class depends on other project classes (constructor-injected
collaborators, method calls into another package, etc.), the model has to
guess their behavior. `--resolve-deps` fixes this using a **real, compiler-
grade AST + type resolver** (JavaParser's Symbol Solver) instead of guessing
from text — it correctly handles the class actually being in a different
package, generics, inherited members, and so on.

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

### Build the resolver (required once, on your machine — not done in this sandbox)

```bash
cd dep-resolver
mvn -q package
# produces dep-resolver/target/dep-resolver.jar
```

I could not verify this compiles from this sandbox — Maven Central isn't on
the network allowlist here. Before building, double check
`javaparser.version` in `dep-resolver/pom.xml` against
https://mvnrepository.com/artifact/com.github.javaparser/javaparser-symbol-solver-core
in case a newer version has shipped since Jan 2026.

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
```

Add `--auto-classpath` if you also want library types (not just project-local
ones) resolved correctly — it shells out to
`mvn dependency:build-classpath` first. This matters if a project class
extends/implements a *library* class/interface and you need its inherited
members resolved; it's not required for the common case of one project class
depending on another.

If the jar isn't built yet, or `java`/the jar fails for any reason,
`--resolve-deps` fails **soft**: it prints a warning to stderr and falls back
to the original single-file prompt rather than crashing the run.

### What it deliberately does NOT do

- It doesn't do transitive resolution (collaborators-of-collaborators). One
  hop is usually enough for unit tests and keeps the prompt bounded; going
  deeper risks pulling in large swaths of the codebase for diminishing
  return.
- It doesn't resolve callers of the class-under-test (who *uses* this class),
  only its own dependencies — that direction matters more for integration
  tests than unit tests.
- It re-runs full resolution on every invocation rather than caching a
  project-wide symbol index. Fine for one-off/PR-triggered runs; if you're
  running this across many classes in one CI job, the next optimization
  would be having the Java helper build a whole-project index once and answer
  many queries against it in one process, instead of re-parsing per class.

## Key design choices (matches what you were evaluating)

- **PR-suggestion-only by default.** Without `--apply`, the tool never touches
  the real test file — it writes a `<Test>.suggested.java` sibling and prints
  a unified diff, so this fits a "propose a PR, don't silently commit" workflow
  for teams with low Copilot adoption. `--apply` is opt-in.
- **Few-shot from the existing test file.** If a test file already exists, its
  full contents (imports, naming style, assertion library) are sent to the
  model so new tests match house style, and duplicate method names are
  detected and skipped automatically.
- **Coverage-gap targeting.** `--coverage-csv` feeds JaCoCo line/branch/method
  coverage percentages for the specific class into the prompt so the model
  prioritizes untested paths instead of re-testing the happy path.
- **No behavior change to source.** The tool only ever writes to the test
  tree; it never touches `src/main`.

## What's stubbed vs. what you'd add for production use

- **Compile-run-retry loop**: not wired in yet. The natural extension is:
  after injection, shell out to `mvn -q test -Dtest=<ClassName>Test`
  (or `javac`+`junit-platform-console-standalone.jar` for a lighter check),
  and on failure feed the compiler/test error back to `llm_client.generate_tests`
  via `extra_instructions` for a bounded number of retries (2-3) before
  falling back to suggestion-only output.
- **Java parsing** is regex-based (works well for typical single-top-level-class
  files). For nested classes or unusual brace placement, swap `injector.py`'s
  regex logic for a proper Java parser (e.g. `javalang` via a subprocess, or
  JavaParser through a small Java helper) if you hit edge cases.
- **Model name**: defaults to `claude-sonnet-5`; pass `--model` to override,
  or check current model names at https://docs.claude.com if this drifts.
