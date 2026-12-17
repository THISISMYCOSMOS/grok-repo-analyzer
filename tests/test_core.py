import json
import tempfile
import unittest
from pathlib import Path

from grok_repo_analyzer import collector, grok
from grok_repo_analyzer.cli import _slug


class PackTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        (root / "README.md").write_text("# demo\n", encoding="utf-8")
        (root / "src").mkdir()
        (root / "src" / "app.py").write_text("print('hi')\n", encoding="utf-8")
        (root / "node_modules").mkdir()
        (root / "node_modules" / "x.js").write_text("junk", encoding="utf-8")
        (root / "logo.png").write_bytes(b"\x89PNG\x00\x01")
        self.root = root

    def tearDown(self):
        self.tmp.cleanup()

    def test_skips_vendor_dirs_and_binaries(self):
        packed = collector.pack(self.root)
        self.assertEqual(packed.included, ["README.md", "src/app.py"])
        self.assertNotIn("node_modules", packed.tree)
        self.assertEqual(packed.skipped, 1)  # logo.png

    def test_readme_comes_first(self):
        packed = collector.pack(self.root)
        self.assertLess(packed.body.index("README.md"), packed.body.index("src/app.py"))

    def test_budget_is_respected(self):
        packed = collector.pack(self.root, budget_chars=len("README.md\nlogo.png\nsrc/app.py") + 40)
        self.assertLessEqual(packed.chars, len("README.md\nlogo.png\nsrc/app.py") + 40)
        self.assertEqual(packed.included, ["README.md"])


class ResponseParsingTests(unittest.TestCase):
    SAMPLE = {
        "id": "resp_123",
        "model": "grok-4.7",
        "output": [
            {"type": "reasoning", "summary": []},
            {"type": "message", "role": "assistant",
             "content": [{"type": "output_text", "text": "## Summary\nok"}]},
        ],
        "usage": {"input_tokens": 1000, "output_tokens": 200,
                  "cost_in_usd_ticks": 32_000_000},
    }

    def test_extract_text(self):
        self.assertEqual(grok.extract_text(self.SAMPLE), "## Summary\nok")

    def test_extract_usage_from_ticks(self):
        self.assertEqual(grok.extract_usage(self.SAMPLE), (1000, 200, 0.0032))

    def test_extract_usage_legacy_names(self):
        data = {"usage": {"prompt_tokens": 5, "completion_tokens": 7}}
        self.assertEqual(grok.extract_usage(data), (5, 7, None))

    def test_usage_log_roundtrip(self):
        with tempfile.TemporaryDirectory() as d:
            log = Path(d) / "u.jsonl"
            r = grok.GrokResult("x", "grok-4.7", 1000, 200, 0.0032, "resp_1")
            grok.log_usage(r, "analyze", "repo", log)
            grok.log_usage(r, "analyze", "repo", log)
            s = grok.summarize_log(log)
            self.assertEqual(s, {"calls": 2, "input_tokens": 2000,
                                 "output_tokens": 400, "cost_usd": 0.0064})
            self.assertEqual(json.loads(log.read_text().splitlines()[0])["task"], "analyze")


class SlugTests(unittest.TestCase):
    def test_github_url(self):
        self.assertEqual(_slug("https://github.com/psf/requests.git"), "psf-requests")
        self.assertEqual(_slug("https://github.com/psf/requests/"), "psf-requests")

    def test_ssh_url_names_the_report_like_https(self):
        self.assertEqual(_slug("git@github.com:psf/requests.git"), "psf-requests")
        self.assertEqual(_slug("git@github.com:psf/requests"), "psf-requests")


class OptionValidationTests(unittest.TestCase):
    def test_size_options_reject_zero_and_negative_values(self):
        import io
        from contextlib import redirect_stderr
        from grok_repo_analyzer.cli import main

        cases = [["analyze", ".", "--budget", "0", "--dry-run"],
                 ["analyze", ".", "--chunks", "-2", "--dry-run"],
                 ["review", "--max-diff-chars", "0", "--dry-run"],
                 ["review", "--max-output-tokens", "-1", "--dry-run"]]
        for argv in cases:
            with self.subTest(argv=argv):
                err = io.StringIO()
                with redirect_stderr(err), self.assertRaises(SystemExit) as ctx:
                    main(argv)
                self.assertEqual(ctx.exception.code, 2)
                self.assertIn("must be at least 1", err.getvalue())


class CloneErrorTests(unittest.TestCase):
    def test_failed_clone_raises_clone_error_and_leaves_no_temp_dir(self):
        before = set(Path(tempfile.gettempdir()).glob("gra-*"))
        with tempfile.TemporaryDirectory() as d:
            url = (Path(d) / "missing-repo").as_uri()
            with self.assertRaises(collector.CloneError) as ctx:
                collector.clone(url)
        self.assertIn("could not clone", str(ctx.exception))
        self.assertEqual(set(Path(tempfile.gettempdir()).glob("gra-*")), before)

    def test_check_with_unclonable_url_exits_2(self):
        import io
        from contextlib import redirect_stderr
        from unittest import mock
        from grok_repo_analyzer.cli import main

        with tempfile.TemporaryDirectory() as d:
            report = Path(d) / "r.md"
            report.write_text("## Summary\nok\n", encoding="utf-8")
            err = io.StringIO()
            with mock.patch.object(collector, "clone",
                                   side_effect=collector.CloneError("could not clone x: nope")), \
                    redirect_stderr(err):
                code = main(["check", str(report), "https://example.invalid/x/y"])
        self.assertEqual(code, 2)
        self.assertIn("could not clone x: nope", err.getvalue())


if __name__ == "__main__":
    unittest.main()
