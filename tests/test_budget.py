"""Spending caps: no API call may happen once a cap would be crossed. No network."""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from grok_repo_analyzer import budget, cli, diffs, github, grok, review

DIFF = ("diff --git a/src/app.py b/src/app.py\n--- a/src/app.py\n+++ b/src/app.py\n"
        "@@ -0,0 +1 @@\n+x = 1\n")
# What PR #1's real comment looked like before running totals existed.
OLD_COMMENT = (review.MARKER + "\n## Grok review\n\n...\n\n"
               "<sub>grok-4.20-0309-non-reasoning · 1,151 in / 121 out · $0.0016</sub>\n")


class CostParsingTests(unittest.TestCase):
    def test_old_comment_uses_visible_cost(self):
        self.assertEqual(budget.comment_cost(OLD_COMMENT), 0.0016)

    def test_running_total_wins_and_is_replaced(self):
        body = budget.with_total(OLD_COMMENT, 0.0034)
        self.assertEqual(budget.comment_cost(body), 0.0034)
        body = budget.with_total(body, 0.005)
        self.assertEqual(body.count("grok-cost-total"), 1)
        self.assertEqual(budget.comment_cost(body), 0.005)

    def test_check(self):
        budget.check(3.47, 0.02, 3.5, "repo")  # 3.49 <= 3.5: allowed
        with self.assertRaises(budget.BudgetExceeded):
            budget.check(3.49, 0.02, 3.5, "repo")
        budget.check(100.0, 0.02, None, "repo")  # no cap


class RepoCommentsTests(unittest.TestCase):
    def test_paginates_and_filters_by_marker(self):
        page1 = [{"body": "chatter"}] * (github.PAGE_SIZE - 1) + [{"body": OLD_COMMENT}]
        page2 = [{"body": budget.with_total(review.MARKER, 1.0)}, {"body": "other"}]

        def request(method, url, token, body=None):
            return page1 if url.endswith("page=1") else page2

        found = github.repo_comments_with("o/r", review.MARKER, "t", request=request)
        self.assertEqual(sum(budget.comment_cost(c["body"]) for c in found), 1.0016)


class ActionBudgetTests(unittest.TestCase):
    def run_review(self, repo_comments, existing, *extra):
        with tempfile.TemporaryDirectory() as d:
            event = Path(d, "event.json")
            event.write_text(json.dumps({"pull_request": {
                "number": 3, "title": "t", "body": "",
                "base": {"sha": "B"}, "head": {"sha": "H"}}}), encoding="utf-8")
            env = {"GITHUB_EVENT_PATH": str(event), "GITHUB_TOKEN": "t",
                   "GITHUB_REPOSITORY": "o/r"}
            ask = mock.Mock(return_value=grok.GrokResult("ok", "m", 900, 100, 0.0015, "r"))
            with mock.patch.dict(os.environ, env), \
                 mock.patch.object(diffs, "git_diff", return_value=DIFF), \
                 mock.patch.object(grok, "ask", ask), \
                 mock.patch.object(github, "repo_comments_with", return_value=repo_comments), \
                 mock.patch.object(github, "find_pr_comment", return_value=existing), \
                 mock.patch.object(github, "upsert_comment", return_value="u") as up:
                code = cli.main(["--log", str(Path(d, "u.jsonl")), "review", "--post", *extra])
            return code, ask, up.call_args.args[2]

    def test_over_budget_makes_no_api_call_and_keeps_pr_total(self):
        spent = [{"body": budget.with_total(review.MARKER, 3.49)}]
        existing = {"id": 1, "body": budget.with_total(review.MARKER, 0.01)}
        code, ask, body = self.run_review(spent, existing, "--repo-budget-usd", "3.5")
        self.assertEqual(code, 0)
        ask.assert_not_called()
        self.assertIn("budget reached", body)
        self.assertEqual(budget.comment_cost(body), 0.01)  # earlier spend not erased

    def test_under_budget_reviews_and_adds_to_pr_total(self):
        existing = {"id": 1, "body": OLD_COMMENT}
        code, ask, body = self.run_review([{"body": OLD_COMMENT}], existing,
                                          "--repo-budget-usd", "3.5")
        self.assertEqual(code, 0)
        ask.assert_called_once()
        self.assertAlmostEqual(budget.comment_cost(body), 0.0016 + 0.0015)

    def test_no_cap_flag_means_no_cap(self):
        spent = [{"body": budget.with_total(review.MARKER, 99.0)}]
        code, ask, _ = self.run_review(spent, None)
        ask.assert_called_once()


class LocalBudgetTests(unittest.TestCase):
    def test_analyze_refuses_when_log_is_at_cap(self):
        with tempfile.TemporaryDirectory() as d, tempfile.TemporaryDirectory() as repo:
            log = Path(d, "u.jsonl")
            grok.log_usage(grok.GrokResult("x", "m", 1, 1, 0.45, "r"), "analyze", "x", log)
            Path(repo, "README.md").write_text("# r\n", encoding="utf-8")
            ask = mock.Mock()
            with mock.patch.object(grok, "ask", ask):
                code = cli.main(["--log", str(log), "--local-budget-usd", "0.5",
                                 "analyze", repo, "--out", d])
            self.assertEqual(code, 3)
            ask.assert_not_called()

    def test_chunked_analyze_stops_at_the_call_that_would_cross_cap(self):
        with tempfile.TemporaryDirectory() as d, tempfile.TemporaryDirectory() as repo:
            log = Path(d, "u.jsonl")
            for i in range(6):
                Path(repo, f"m{i}.py").write_text("x = 1\n" * 50, encoding="utf-8")
            ask = mock.Mock(return_value=grok.GrokResult("notes", "m", 1, 1, 0.2, "r"))
            with mock.patch.object(grok, "ask", ask):
                code = cli.main(["--log", str(log), "--local-budget-usd", "0.5",
                                 "analyze", repo, "--out", d, "--chunks", "3", "--budget", "700"])
            # 0.0+0.3 ok, 0.2+0.3 ok, 0.4+0.3 > 0.5 stop: two calls, never past the cap
            self.assertEqual(code, 3)
            self.assertEqual(ask.call_count, 2)
            self.assertLessEqual(grok.summarize_log(log)["cost_usd"], 0.5)

    def test_local_review_refuses_too(self):
        with tempfile.TemporaryDirectory() as d:
            log = Path(d, "u.jsonl")
            grok.log_usage(grok.GrokResult("x", "m", 1, 1, 0.49, "r"), "analyze", "x", log)
            ask = mock.Mock()
            with mock.patch.object(diffs, "git_diff", return_value=DIFF), \
                 mock.patch.object(grok, "ask", ask):
                code = cli.main(["--log", str(log), "review", "--base", "a", "--head", "b"])
            self.assertEqual(code, 3)
            ask.assert_not_called()


class CorruptUsageLogTests(unittest.TestCase):
    """A broken log line must stop local calls, never be skipped (that undercounts spend)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.log = Path(self.tmp.name) / "u.jsonl"
        self.log.write_text('{"cost_usd": 0.4}\n{"time": "2026-12-20", "task": "analy',
                            encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def test_summarize_names_the_broken_line(self):
        with self.assertRaises(grok.UsageLogError) as ctx:
            grok.summarize_log(self.log)
        self.assertIn(f"{self.log}:2", str(ctx.exception))

    def test_cli_exits_2_and_makes_no_api_call(self):
        import io
        from contextlib import redirect_stderr

        for argv in (["usage"], ["analyze", ".", "--budget", "1000"]):
            with self.subTest(cmd=argv[0]), mock.patch.object(grok, "ask") as ask:
                err = io.StringIO()
                with redirect_stderr(err):
                    code = cli.main(["--log", str(self.log)] + argv)
                self.assertEqual(code, 2)
                self.assertIn("is not valid JSON", err.getvalue())
                ask.assert_not_called()


if __name__ == "__main__":
    unittest.main()
