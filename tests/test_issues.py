import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from grok_repo_analyzer import issues
from grok_repo_analyzer.cli import main

REPORT = """# Repository report: demo

- Source: https://github.com/acme/demo
- Model: grok-4.7

## Risks and smells

1. **Not an issue** `src/app.py` is untested.

## Suggested first issues

1. **Add tests for `src/app.py`**
   Cover the `main` entry point.
   Use `tests/test_app.py`.

2) Fix typo in README: the install command is wrong.

3. **Document `src/ghost.py`** Explain what it does.

## Path check

2/3 cited paths exist in the repository.

Not found (treat claims that rely on these with suspicion):

- `src/ghost.py`
"""


class ParseTests(unittest.TestCase):
    def test_one_draft_per_item_only_from_the_section(self):
        drafts = issues.parse(REPORT)
        self.assertEqual([d.title for d in drafts], [
            "Add tests for `src/app.py`",
            "Fix typo in README: the install command is wrong.",
            "Document `src/ghost.py`",
        ])

    def test_continuation_lines_are_dedented_into_the_body(self):
        d = issues.parse(REPORT)[0]
        self.assertEqual(d.body, "Cover the `main` entry point.\nUse `tests/test_app.py`.")

    def test_text_after_bold_title_starts_the_body(self):
        self.assertEqual(issues.parse(REPORT)[2].body, "Explain what it does.")

    def test_paths_the_report_could_not_verify_are_flagged(self):
        drafts = issues.parse(REPORT)
        self.assertEqual(drafts[0].unverified_paths, [])
        self.assertEqual(drafts[2].unverified_paths, ["src/ghost.py"])
        self.assertIn("**Check first:** `src/ghost.py`",
                      issues.render_body(drafts[2], issues.source_of(REPORT)))

    def test_lists_inside_heading_items_stay_in_the_body(self):
        text = ("## Suggested first issues\n\n### Add regression tests\nCover these cases:\n"
                "- Empty input\n- Invalid input\n\n### Speed up startup\nCache it.\n")
        drafts = issues.parse(text)
        self.assertEqual([d.title for d in drafts], ["Add regression tests", "Speed up startup"])
        self.assertEqual(drafts[0].body, "Cover these cases:\n- Empty input\n- Invalid input")

    def test_bullets_inside_numbered_items_stay_in_the_body(self):
        text = ("## Suggested first issues\n\n1. **Add tests**\nCases:\n- empty\n- invalid\n"
                "2. **Fix typo**\n")
        drafts = issues.parse(text)
        self.assertEqual([d.title for d in drafts], ["Add tests", "Fix typo"])
        self.assertEqual(drafts[0].body, "Cases:\n- empty\n- invalid")

    def test_headings_and_items_inside_code_fences_are_body_text(self):
        text = ("## Suggested first issues\n\n### Split config loading\nExample:\n"
                "```python\n## Load configuration\n### not an issue\n- nor this\n```\n"
                "Then test it.\n\n### Speed up startup\n~~~~\n```\n## still code\n~~~~\n"
                "Cache it.\n\n## Path check\n")
        drafts = issues.parse(text)
        self.assertEqual([d.title for d in drafts], ["Split config loading", "Speed up startup"])
        self.assertEqual(drafts[0].body, "Example:\n```python\n## Load configuration\n"
                                         "### not an issue\n- nor this\n```\nThen test it.")
        self.assertEqual(drafts[1].body, "~~~~\n```\n## still code\n~~~~\nCache it.")

    def test_inline_code_at_line_start_does_not_open_a_fence(self):
        text = ("## Suggested first issues\n\n### Document fences\n"
                "```example``` is the literal syntax to document.\n\n### Second\nx\n\n"
                "## Path check\n\nNot found:\n\n- `ghost.py`\n")
        self.assertEqual([d.title for d in issues.parse(text)], ["Document fences", "Second"])
        self.assertEqual(issues.missing_paths(text), {"ghost.py"})

    def test_unclosed_or_tab_indented_fence_does_not_swallow_later_issues(self):
        for opener in ("\t```python", "```python"):
            text = ("## Suggested first issues\n\n### First\n" + opener + "\nx = 1\n\n"
                    "### Second\ny\n\n## Path check\n\nNot found:\n\n- `ghost.py`\n")
            with self.subTest(opener=opener):
                self.assertEqual([d.title for d in issues.parse(text)], ["First", "Second"])
                self.assertEqual(issues.missing_paths(text), {"ghost.py"})

    def test_heading_items_and_missing_section(self):
        text = "## Suggested first issues\n\n### Speed up startup\nCache the config.\n"
        self.assertEqual([(d.title, d.body) for d in issues.parse(text)],
                         [("Speed up startup", "Cache the config.")])
        self.assertEqual(issues.parse("## Summary\nnothing\n"), [])


class CommandTests(unittest.TestCase):
    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_json_output_carries_source(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "r.md"
            path.write_text(REPORT, encoding="utf-8")
            code, out, err = self.run_cli("issues", str(path), "--json")
        self.assertEqual(code, 0)
        data = json.loads(out)
        self.assertEqual(len(data), 3)
        self.assertIn("https://github.com/acme/demo", data[0]["body"])
        self.assertIn("1 with paths the report could not verify", err)

    def test_report_without_section_exits_1(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "r.md"
            path.write_text("## Summary\nok\n", encoding="utf-8")
            code, out, _ = self.run_cli("issues", str(path))
        self.assertEqual((code, out), (1, ""))

    def test_missing_report_exits_2_without_traceback(self):
        for cmd in (["issues", "no-such-report.md"],
                    ["check", "no-such-report.md", "."]):
            with self.subTest(cmd=cmd[0]):
                code, out, err = self.run_cli(*cmd)
                self.assertEqual((code, out), (2, ""))
                self.assertIn("cannot read report no-such-report.md", err)

    def test_check_against_missing_directory_exits_2(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "r.md"
            path.write_text(REPORT, encoding="utf-8")
            code, out, err = self.run_cli("check", str(path), str(Path(d) / "gone"))
        self.assertEqual((code, out), (2, ""))
        self.assertIn("not a directory", err)


if __name__ == "__main__":
    unittest.main()
