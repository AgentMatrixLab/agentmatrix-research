"""Tests for the PR body completeness parser used by the pr-hygiene workflow.

The tests import the exact module the workflow executes
(``scripts/pr_body_check.py``), so the parser under test is the parser CI
runs. All fixtures are synthetic Markdown bodies; nothing here is market
data or factor-validity evidence.
"""

from __future__ import annotations

import importlib.util
import pathlib
import sys

import pytest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
_SCRIPT = REPO_ROOT / "scripts" / "pr_body_check.py"
_spec = importlib.util.spec_from_file_location("pr_body_check", _SCRIPT)
pr_body_check = importlib.util.module_from_spec(_spec)
sys.modules.setdefault("pr_body_check", pr_body_check)
_spec.loader.exec_module(pr_body_check)


def _body(
    summary: str = "This PR hardens the statistical correction gates.",
    validation: str = "```bash\npython -m pytest -q tests/test_pr_body_check.py\n```",
    heading_style: str = "#",
) -> str:
    """Build a synthetic PR body with all six required sections."""
    h = heading_style
    return "\n".join(
        [
            f"{h} Summary",
            "",
            "- What does this PR change?",
            summary,
            "",
            f"{h} AI Assistance Record",
            "",
            "AI drafted the parser refactor; the human reviewed and approved it.",
            "",
            f"{h} Prompt / Instruction Record",
            "",
            'Instruction: "add re-validation after PR body edits".',
            "",
            f"{h} Validation Evidence",
            "",
            "Commands run and key output:",
            "",
            validation,
            "",
            f"{h} Risk Checklist",
            "",
            "- Did not run the full production factor sweep; no live data touched.",
            "",
            f"{h} Reviewer Focus",
            "",
            "- Check the fence-aware section boundary logic.",
        ]
    )


def _problems(body: str) -> list[str]:
    return pr_body_check.check_body(body)


class TestValidBody:
    def test_valid_h1_body_passes(self):
        assert _problems(_body()) == []

    def test_valid_h2_sections_pass(self):
        body = _body(heading_style="##")
        assert _problems(body) == []

    def test_mixed_heading_levels_pass(self):
        body = _body()
        body = body.replace("## Summary", "# Summary").replace(
            "# Validation Evidence", "## Validation Evidence"
        )
        assert _problems(body) == []


class TestEmptySummary:
    def test_h1_summary_without_content_fails(self):
        body = _body().replace(
            "- What does this PR change?\nThis PR hardens the statistical correction gates.",
            "- What does this PR change?",
        )
        problems = _problems(body)
        assert any("# Summary has no real content" in item for item in problems)

    def test_h2_summary_without_content_fails(self):
        body = _body(heading_style="##").replace(
            "- What does this PR change?\nThis PR hardens the statistical correction gates.",
            "- What does this PR change?",
        )
        problems = _problems(body)
        assert any("# Summary has no real content" in item for item in problems)

    def test_summary_with_only_template_lines_fails(self):
        body = _body(summary="")
        problems = _problems(body)
        assert any("# Summary has no real content" in item for item in problems)


class TestValidationEvidenceBlock:
    def test_language_tag_only_block_fails(self):
        body = _body(validation="```python\n```")
        problems = _problems(body)
        assert any("command block is empty" in item for item in problems)

    def test_unclosed_block_fails(self):
        body = _body(validation="```bash\npython -m pytest -q tests/\n(no closing fence)")
        problems = _problems(body)
        assert any("unclosed code fence" in item for item in problems)

    def test_block_borrowed_from_next_section_fails(self):
        # Summary is empty; the only code block sits under the NEXT heading.
        # A boundary-blind parser would borrow it; the real parser must not.
        body = "\n".join(
            [
                "# Summary",
                "",
                "- What does this PR change?",
                "",
                "## Validation Evidence",
                "",
                "```bash",
                "python -m pytest -q tests/",
                "output: 1 passed",
                "```",
            ]
        )
        problems = _problems(body)
        assert any("# Summary has no real content" in item for item in problems)
        # The block belongs to Validation Evidence, not to Summary.
        assert not any("missing its command block" in item for item in problems)

    def test_heading_inside_fence_is_not_a_boundary(self):
        # A heading-looking line inside a code fence must not terminate the
        # section, and the fence content still counts as Validation Evidence.
        body = _body(
            validation=(
                "```bash\n"
                "# Validation Evidence\n"
                "python -m pytest -q tests/\n"
                "```"
            )
        )
        assert _problems(body) == []


class TestMissingSectionsAndPlaceholders:
    def test_missing_sections_fail(self):
        body = _body()
        body = body.split("# Risk Checklist")[0]
        problems = _problems(body)
        assert any("Missing required PR template sections" in item for item in problems)

    def test_placeholder_text_fails(self):
        body = _body().replace(
            "AI drafted the parser refactor; the human reviewed and approved it.",
            "List files, functions, or code blocks that were primarily written or heavily modified by AI.",
        )
        problems = _problems(body)
        assert any("placeholder text" in item for item in problems)


class TestScriptEntryPoint:
    def test_main_passes_on_valid_body(self, monkeypatch):
        monkeypatch.setenv("PR_BODY", _body())
        assert pr_body_check.main() == 0

    def test_main_fails_on_empty_body(self, monkeypatch):
        monkeypatch.setenv("PR_BODY", "")
        assert pr_body_check.main() == 1

    def test_main_skips_when_env_unset(self, monkeypatch):
        monkeypatch.delenv("PR_BODY", raising=False)
        assert pr_body_check.main() == 2


_TEMPLATE_PATH = REPO_ROOT / ".github" / "PULL_REQUEST_TEMPLATE.md"


def _filled_template_body() -> str:
    """Load the real PR template and fill every placeholder with real content."""
    body = _TEMPLATE_PATH.read_text(encoding="utf-8")
    body = body.replace(
        "- What does this PR change?",
        "- What does this PR change?\n"
        "Scope the Validation Evidence check to the `Validation details` command block.",
    )
    body = body.replace(
        "- Why is this change needed?",
        "- Why is this change needed?\n"
        "A filled `Areas not validated` block must not stand in for the required command block.",
    )
    body = body.replace(
        "- Which files/modules are the main review targets?",
        "- Which files/modules are the main review targets?\n"
        "`scripts/pr_body_check.py` and `tests/test_pr_body_check.py`.",
    )
    body = body.replace(
        "List files, functions, or code blocks that were primarily written or heavily modified by AI.",
        "scripts/pr_body_check.py — scope the command-block check to the Validation details label.",
    )
    body = body.replace(
        "Paste the exact commands you ran and the key output.\nDo not leave this block empty.",
        "$ python -m pytest -q tests/test_pr_body_check.py\n"
        "18 passed in 0.12s",
    )
    body = body.replace(
        "List anything you did not run, did not check, or are not confident about.\nIf none, write \"none\".",
        "none",
    )
    body = body.replace(
        "Describe the specific risk and the exact verification you ran.",
        "No factor or data-path behavior changed; only PR body validation scope. Verified with the end-to-end regressions in tests/test_pr_body_check.py.",
    )
    return body


class TestEndToEndRealTemplate:
    """End-to-end regressions driven by the real PR template file."""

    def test_complete_template_with_nonempty_command_block_passes(self, monkeypatch):
        body = _filled_template_body()
        assert pr_body_check.check_body(body) == []
        monkeypatch.setenv("PR_BODY", body)
        assert pr_body_check.main() == 0

    def test_missing_required_section_fails_end_to_end(self, monkeypatch):
        body = _filled_template_body().split("# Reviewer Focus")[0]
        problems = pr_body_check.check_body(body)
        assert any("Missing required PR template sections" in item for item in problems)
        assert any("- Reviewer Focus" in item for item in problems)
        monkeypatch.setenv("PR_BODY", body)
        assert pr_body_check.main() == 1

    def test_areas_not_validated_cannot_substitute_for_validation_details(self, monkeypatch):
        # Empty out the `Validation details` command block while the
        # `Areas not validated` block stays filled: the check must fail.
        body = _filled_template_body().replace(
            "$ python -m pytest -q tests/test_pr_body_check.py\n"
            "18 passed in 0.12s",
            "",
        )
        problems = pr_body_check.check_body(body)
        assert any(
            "`Validation details` command block" in item for item in problems
        )
        monkeypatch.setenv("PR_BODY", body)
        assert pr_body_check.main() == 1
