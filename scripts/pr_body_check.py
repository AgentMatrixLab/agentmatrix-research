#!/usr/bin/env python3
"""PR body completeness check.

This module is the single source of truth for the PR body parser used by the
``pr-hygiene`` workflow. The workflow invokes this script directly so the
parser that CI executes is exactly the parser that the tests exercise.

Section boundaries are identified by independent Markdown heading lines
(``#`` through ``######`` at the start of a line, outside any code fence).
Code fence markers (including language-tagged fences such as `` ```python ``)
are never treated as body text or as headings, and headings inside code
fences do not terminate a section.

Exit codes:
    0 - body passes the completeness check
    1 - body failed the check (problems printed to stdout)
    2 - PR_BODY environment variable is not set (not a pull_request event)
"""

from __future__ import annotations

import os
import re
import sys

REQUIRED_SECTIONS = [
    "Summary",
    "AI Assistance Record",
    "Prompt / Instruction Record",
    "Validation Evidence",
    "Risk Checklist",
    "Reviewer Focus",
]

PLACEHOLDER_HITS = [
    "List files, functions, or code blocks that were primarily written or heavily modified by AI.",
    "Paste the exact commands you ran and the key output.",
    "List anything you did not run, did not check, or are not confident about.",
]

TEMPLATE_LINES = {
    "- What does this PR change?",
    "- Why is this change needed?",
    "- Which files/modules are the main review targets?",
}

_HEADING_RE = re.compile(r"^#{1,6}\s+\S")
_FENCE_RE = re.compile(r"^```")


def parse_sections(body: str) -> tuple[dict[str, list[str]], bool]:
    """Split a PR body into sections keyed by heading text.

    Only independent heading lines (outside code fences) start a new
    section. Fence marker lines (`` ``` `` / `` ```lang ``) never act as
    heading boundaries; they are kept with the section where the fence
    opens so code blocks can be located, but they do not count as prose
    content. Returns the section mapping and whether the body ends with
    an unclosed code fence.
    """
    sections: dict[str, list[str]] = {}
    current: str | None = None
    current_lines: list[str] = []
    in_fence = False

    for line in body.splitlines():
        stripped = line.strip()
        if in_fence:
            current_lines.append(line)
            if _FENCE_RE.match(stripped):
                in_fence = False
            continue
        if _FENCE_RE.match(stripped):
            # Fence marker (with optional language tag) is kept with its
            # section but is never treated as a heading boundary or as
            # prose content.
            in_fence = True
            if current is not None:
                current_lines.append(line)
            continue
        if _HEADING_RE.match(line):
            if current is not None:
                sections[current] = current_lines
            current = line.lstrip("#").strip()
            current_lines = []
            continue
        if current is not None:
            current_lines.append(line)

    if current is not None:
        sections[current] = current_lines
    return sections, in_fence


def find_code_blocks(lines: list[str]) -> list[list[str]]:
    """Return inner lines of each fenced code block within section lines."""
    blocks: list[list[str]] = []
    inside = False
    current: list[str] = []
    for line in lines:
        stripped = line.strip()
        if not inside and _FENCE_RE.match(stripped):
            inside = True
            current = []
            continue
        if inside and _FENCE_RE.match(stripped):
            inside = False
            blocks.append(current)
            current = []
            continue
        if inside:
            current.append(line)
    return blocks


_VALIDATION_DETAILS_RE = re.compile(r"^Validation details\b", re.IGNORECASE)


def check_body(body: str) -> list[str]:
    """Validate a PR body; return a list of problems (empty means pass)."""
    problems: list[str] = []

    sections, unclosed_fence = parse_sections(body)

    # Required sections are checked against the heading set returned by
    # parse_sections, not by substring search over the raw body: a section
    # only counts when it exists as an independent heading.
    missing = [name for name in REQUIRED_SECTIONS if name not in sections]
    unresolved = [item for item in PLACEHOLDER_HITS if item in body]

    if missing:
        problems.append("Missing required PR template sections:")
        problems.extend(f" - {item}" for item in missing)
    if unresolved:
        problems.append("PR body still contains placeholder text:")
        problems.extend(f" - {item}" for item in unresolved)

    if unclosed_fence:
        problems.append(
            "PR body contains an unclosed code fence: close every ``` block "
            "so section boundaries can be trusted."
        )

    summary_lines = sections.get("Summary", [])
    summary_real = [
        line.strip()
        for line in summary_lines
        if line.strip()
        and line.strip() not in TEMPLATE_LINES
        and not _FENCE_RE.match(line.strip())
    ]
    if not summary_real:
        problems.append(
            "# Summary has no real content: answer the three questions in your own words "
            "(what changed, why, main review targets)."
        )

    validation_lines = sections.get("Validation Evidence", [])
    label_idx = next(
        (
            i
            for i, line in enumerate(validation_lines)
            if _VALIDATION_DETAILS_RE.match(line.strip())
        ),
        None,
    )
    if label_idx is not None:
        # Real template: the command block must be the one that immediately
        # follows the "Validation details" label. A filled "Areas not
        # validated" block further down must not satisfy this check.
        rest = validation_lines[label_idx + 1 :]
        first_content_idx = next(
            (i for i, line in enumerate(rest) if line.strip()), None
        )
        if (
            first_content_idx is None
            or not _FENCE_RE.match(rest[first_content_idx].strip())
        ):
            problems.append(
                "# Validation Evidence is missing its `Validation details` "
                "command block: paste the exact commands you ran and key output."
            )
        else:
            blocks = find_code_blocks(rest[first_content_idx:])
            block = blocks[0] if blocks else None
            if block is None or not any(line.strip() for line in block):
                problems.append(
                    "# Validation Evidence `Validation details` command block "
                    "is empty: paste the exact commands you ran and key output."
                )
    else:
        blocks = find_code_blocks(validation_lines)
        if not blocks:
            problems.append(
                "# Validation Evidence is missing its command block: paste the exact commands you ran and key output."
            )
        elif not any(
            any(line.strip() for line in block) for block in blocks
        ):
            problems.append(
                "# Validation Evidence command block is empty: paste the exact commands you ran and key output."
            )

    return problems


def main() -> int:
    if "PR_BODY" not in os.environ:
        print("PR_BODY is not set; nothing to check (not a pull_request event).")
        return 2
    body = os.environ.get("PR_BODY", "") or ""
    problems = check_body(body)
    if problems:
        print("PR body completeness check failed:")
        for item in problems:
            print(f" - {item}" if not item.startswith(("Missing", "PR body", "#")) else item)
        return 1
    print("PR body completeness check passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
