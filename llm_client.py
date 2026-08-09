"""
llm_client.py
Thin wrapper around the Anthropic Messages API for generating JUnit test methods.
Includes a --mock mode so the rest of the pipeline (file discovery, injection,
diffing) can be exercised without an API key or network access.
"""

import json
import os
import re
import textwrap
from dataclasses import dataclass
from typing import Optional
from dotenv import load_dotenv

load_dotenv()

DEFAULT_MODEL = "gemini-3.6-flash" 

SYSTEM_PROMPT = """You are an expert Java test engineer specializing in JUnit 5.

You will be given:
1. The full source of a Java class.
2. (Optionally) the resolved project-local collaborators of that class —
   either their full source or a public-API-only stub — so you know their
   real contracts instead of guessing. When a collaborator is given as a
   stub, mock it (e.g. with Mockito) rather than inventing its internal
   behavior.
3. (Optionally) the full source of its existing test file, so you can see the
   team's testing conventions (naming, assertion style, mocking framework) and
   avoid duplicating tests that already exist.
4. (Optionally) coverage-gap hints describing which lines/branches are not
   currently covered, so you can prioritize those.

Generate ONLY NEW JUnit 5 test methods that are not already present in the
existing test file, and that are not semantically redundant with a test
that's already there — a differently-named test that exercises the same
line/branch/scenario as an existing test still counts as a duplicate. If, after
reviewing the existing test file and any coverage-gap hints, you judge that
there is genuinely nothing new and useful to add, return an EMPTY "tests"
list rather than inventing a test just to have something to return. Match the
existing file's style (imports, assertion library, naming pattern) when one is
provided. Prefer Mockito for any dependencies that need mocking, and standard
JUnit 5 assertions otherwise.

Respond with STRICT JSON ONLY. No markdown fences, no prose, no commentary.
Schema:
{
  "imports": ["fully.qualified.Import1", "fully.qualified.Import2"],
  "tests": [
    {"name": "testSomethingSpecific", "body": "<full method source, including the @Test annotation and signature>"}
  ]
}
"""


@dataclass
class GenerationResult:
    imports: list
    tests: list  # list of {"name": str, "body": str}
    raw_response: Optional[str] = None


def _build_user_prompt(source_code: str, existing_test_code: Optional[str],
                        coverage_hints: Optional[str], class_name: str,
                        collaborator_context: Optional[str] = None) -> str:
    parts = [f"Class under test ({class_name}.java):\n```java\n{source_code}\n```"]

    if collaborator_context:
        parts.append(
            "The class under test depends on the following project-local classes/interfaces "
            "(resolved via static analysis, not a guess). Use their real method signatures and "
            "thrown exceptions when writing assertions or deciding what to mock — do not invent "
            "behavior for them beyond what's shown here:\n\n" + collaborator_context
        )

    if existing_test_code:
        parts.append(f"Existing test file:\n```java\n{existing_test_code}\n```")
    else:
        parts.append("There is no existing test file for this class yet. "
                      "Generate a solid initial set of tests covering the "
                      "public API, including edge cases and error paths.")

    if coverage_hints:
        parts.append(f"Coverage-gap hints (prioritize these):\n{coverage_hints}")

    parts.append("Return JSON only, matching the schema described in the system prompt.")
    return "\n\n".join(parts)


def _extract_json(text: str) -> dict:
    """Best-effort extraction in case the model wraps JSON in fences despite instructions."""
    text = text.strip()
    fence_match = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.DOTALL)
    if fence_match:
        text = fence_match.group(1)
    return json.loads(text)


# def generate_tests(source_code: str, existing_test_code: Optional[str],
#                     class_name: str, coverage_hints: Optional[str] = None,
#                     collaborator_context: Optional[str] = None,
#                     model: str = DEFAULT_MODEL, api_key: Optional[str] = None,
#                     mock: bool = False, extra_instructions: Optional[str] = None) -> GenerationResult:
#     """
#     Calls the Anthropic API (or fabricates a deterministic response in --mock
#     mode) and returns a parsed GenerationResult.
#     """
#     if mock:
#         return _mock_generate(class_name)

#     try:
#         import anthropic
#     except ImportError as e:
#         raise RuntimeError(
#             "The 'anthropic' package is required for live generation. "
#             "Install it with: pip install anthropic  (or run with --mock to test offline)"
#         ) from e

#     api_key = api_key or os.environ.get("ANTHROPIC_API_KEY")
#     if not api_key:
#         raise RuntimeError(
#             "No API key found. Set ANTHROPIC_API_KEY or pass --api-key, "
#             "or use --mock to test the pipeline offline."
#         )

#     client = anthropic.Anthropic(api_key=api_key)

#     user_prompt = _build_user_prompt(source_code, existing_test_code, coverage_hints,
#                                       class_name, collaborator_context)
#     if extra_instructions:
#         user_prompt += f"\n\nAdditional instructions:\n{extra_instructions}"

#     response = client.messages.create(
#         model=model,
#         max_tokens=4000,
#         system=SYSTEM_PROMPT,
#         messages=[{"role": "user", "content": user_prompt}],
#     )

#     raw_text = "".join(block.text for block in response.content if block.type == "text")

#     try:
#         parsed = _extract_json(raw_text)
#     except json.JSONDecodeError as e:
#         raise RuntimeError(f"Model did not return valid JSON:\n{raw_text}") from e

#     return GenerationResult(
#         imports=parsed.get("imports", []),
#         tests=parsed.get("tests", []),
#         raw_response=raw_text,
#     )

from google import genai
from google.genai import types
import os
import json


def generate_tests(
    source_code: str,
    existing_test_code: Optional[str],
    class_name: str,
    coverage_hints: Optional[str] = None,
    collaborator_context: Optional[str] = None,
    model: str = "gemini-2.5-flash",
    api_key: Optional[str] = None,
    mock: bool = False,
    extra_instructions: Optional[str] = None,
) -> GenerationResult:
    """
    Uses Google's Gemini API instead of Anthropic.
    """

    if mock:
        return _mock_generate(class_name)

    try:
        from google import genai
        from google.genai import types
    except ImportError as e:
        raise RuntimeError(
            "The 'google-genai' package is required.\n"
            "Install it with:\n"
            "pip install google-genai"
        ) from e

    api_key = api_key or os.getenv("GEMINI_API_KEY")

    if not api_key:
        raise RuntimeError(
            "No API key found. Set GEMINI_API_KEY or pass --api-key."
        )

    client = genai.Client(api_key=api_key)

    user_prompt = _build_user_prompt(
        source_code,
        existing_test_code,
        coverage_hints,
        class_name,
        collaborator_context,
    )

    if extra_instructions:
        user_prompt += f"\n\nAdditional instructions:\n{extra_instructions}"

    full_prompt = f"""
System Instructions:
{SYSTEM_PROMPT}

User Request:
{user_prompt}
"""

    response = client.models.generate_content(
        model=model,
        contents=full_prompt,
        config=types.GenerateContentConfig(
            temperature=0.0,
            max_output_tokens=4000,
        ),
    )

    raw_text = response.text

    try:
        parsed = _extract_json(raw_text)
    except json.JSONDecodeError as e:
        raise RuntimeError(
            f"Model did not return valid JSON:\n{raw_text}"
        ) from e

    return GenerationResult(
        imports=parsed.get("imports", []),
        tests=parsed.get("tests", []),
        raw_response=raw_text,
    )


def _mock_generate(class_name: str) -> GenerationResult:
    """
    Deterministic fake response so you can exercise the full CLI (discovery,
    injection, diffing, --apply) without hitting the network.
    """
    test_body = textwrap.dedent(f"""\
        @Test
        public void testMockGeneratedFor{class_name}() {{
            // TODO: replace with a real assertion — this method was produced
            // by --mock for offline pipeline testing.
            assertTrue(true);
        }}""")

    return GenerationResult(
        imports=["static org.junit.jupiter.api.Assertions.assertTrue"],
        tests=[{"name": f"testMockGeneratedFor{class_name}", "body": test_body}],
        raw_response=None,
    )
