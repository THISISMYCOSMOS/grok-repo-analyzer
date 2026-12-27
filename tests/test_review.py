"""PR review: diff trimming, review rendering, comment upsert, CLI flow. No network."""

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from grok_repo_analyzer import cli, diffs, github, grok, review


def file_diff(path: str, body_lines: int = 3, marker: str = "x") -> str:
    lines = "".join(f"+{marker}{i}\n" for i in range(body_lines))
    return (f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n"
            f"@@ -0,0 +1,{body_lines} @@\n{lines}")


class TrimTests(unittest.TestCase):
    def test_split_counts_lines(self):
        fds = diffs.split(file_diff("a.py", 3) + file_diff("b.py", 5))
        self.assertEqual([(f.path, f.added) for f in fds], [("a.py", 3), ("b.py", 5)])

    def test_drops_lockfiles_and_binaries(self):
        binary = "diff --git a/logo.png b/logo.png\nBinary files a/logo.png and b/logo.png differ\n"
        d = diffs.trim(file_diff("src/app.py") + file_diff("package-lock.json", 500) + binary
                       + file_diff("web/app.min.js"))
        self.assertEqual(d.files, ["src/app.py"])
        self.assertEqual(sorted(d.dropped), ["logo.png", "package-lock.json", "web/app.min.js"])

    def test_truncates_big_file(self):
        d = diffs.trim(file_diff("big.py", 2000), max_file_chars=1000)
        self.assertEqual(d.truncated, ["big.py"])
        self.assertLessEqual(len(d.text), 1000 + len("... [diff truncated]\n"))
        self.assertTrue(d.text.endswith("... [diff truncated]\n"))

    def test_budget_keeps_small_files_in_diff_order(self):
        raw = file_diff("huge.py", 400) + file_diff("a.py", 2) + file_diff("b.py", 2)
        d = diffs.trim(raw, max_chars=400, max_file_chars=100_000)
        self.assertEqual(d.files, ["a.py", "b.py"])
        self.assertEqual(d.dropped, ["huge.py"])


class GitDiffTests(unittest.TestCase):
    def test_three_dot_diff_against_real_repo(self):
        with tempfile.TemporaryDirectory() as d:
            def git(*a):
                subprocess.run(["git", "-C", d, "-c", "user.name=t", "-c", "user.email=t@t", *a],
                               check=True, capture_output=True)
            git("init", "-q", "-b", "main")
            Path(d, "app.py").write_text("a = 1\n", encoding="utf-8")
            git("add", "."); git("commit", "-q", "-m", "base")
            git("checkout", "-q", "-b", "feature")
            Path(d, "app.py").write_text("a = 2\n", encoding="utf-8")
            git("commit", "-qam", "change")
            git("checkout", "-q", "main")
            Path(d, "other.py").write_text("main only\n", encoding="utf-8")
            git("add", "."); git("commit", "-q", "-m", "main moves on")

            raw = diffs.git_diff(Path(d), "main", "feature")
            self.assertEqual([f.path for f in diffs.split(raw)], ["app.py"])  # not other.py
            self.assertIn("+a = 2", raw)


class FakeAsk:
    def __init__(self, text="### What changed\n- x\n\n### Issues\n- `src/app.py:1` bad\n- `src/gone.py:3` bad"):
        self.text = text
        self.kwargs = []

    def __call__(self, system, user, **kw):
        self.kwargs.append(kw)
        return grok.GrokResult(self.text, kw.get("model", "m"), 900, 120, 0.0014, "r1")


class ReviewTests(unittest.TestCase):
    def test_run_passes_cost_controls_and_flags_unknown_paths(self):
        fake = FakeAsk()
        with mock.patch.object(grok, "ask", fake):
            rv = review.run(diffs.trim(file_diff("src/app.py")), title="Fix thing")
        self.assertEqual(fake.kwargs[0]["max_output_tokens"], 1200)
        self.assertIs(fake.kwargs[0]["store"], False)
        self.assertEqual(fake.kwargs[0]["model"], review.REVIEW_MODEL)
        self.assertTrue(rv.body.startswith(review.MARKER))
        self.assertIn("`src/gone.py`", rv.body)
        self.assertIn("$0.0014", rv.body)

    def test_empty_diff_makes_no_call(self):
        fake = FakeAsk()
        with mock.patch.object(grok, "ask", fake):
            rv = review.run(diffs.trim(file_diff("yarn.lock")))
        self.assertEqual(fake.kwargs, [])
        self.assertIn("no API call", rv.body)


class UpsertTests(unittest.TestCase):
    def fake_request(self, existing):
        calls = []

        def request(method, url, token, body=None):
            calls.append((method, url, body))
            if method == "GET":
                return existing
            return {"html_url": "https://github.com/o/r/pull/1#c"}
        return request, calls

    def test_updates_existing_comment(self):
        req, calls = self.fake_request([{"id": 5, "body": "hi"},
                                        {"id": 9, "body": review.MARKER + " old"}])
        github.upsert_comment("o/r", 1, "new", review.MARKER, "t", request=req)
        self.assertEqual(calls[-1][0], "PATCH")
        self.assertTrue(calls[-1][1].endswith("/issues/comments/9"))

    def test_finds_comment_on_second_page(self):
        page1 = [{"id": i, "body": "chatter"} for i in range(github.PAGE_SIZE)]
        page2 = [{"id": 500, "body": review.MARKER + " old"}]
        calls = []

        def request(method, url, token, body=None):
            calls.append((method, url))
            if method == "GET":
                return page1 if url.endswith("page=1") else page2
            return {"html_url": "u"}

        github.upsert_comment("o/r", 1, "new", review.MARKER, "t", request=request)
        self.assertEqual([m for m, _ in calls], ["GET", "GET", "PATCH"])
        self.assertTrue(calls[-1][1].endswith("/issues/comments/500"))

    def test_stops_at_max_pages_and_creates_comment(self):
        full = [{"id": i, "body": "chatter"} for i in range(github.PAGE_SIZE)]
        calls = []

        def request(method, url, token, body=None):
            calls.append(method)
            return full if method == "GET" else {"html_url": "u"}

        github.upsert_comment("o/r", 1, "new", review.MARKER, "t", request=request)
        self.assertEqual(calls.count("GET"), github.MAX_PAGES)
        self.assertEqual(calls[-1], "POST")

    def test_creates_comment_when_none(self):
        req, calls = self.fake_request([{"id": 5, "body": "hi"}])
        github.upsert_comment("o/r", 1, "new", review.MARKER, "t", request=req)
        self.assertEqual(calls[-1][0], "POST")
        self.assertEqual(calls[-1][2], {"body": "new"})


class ReviewCommandTests(unittest.TestCase):
    def test_actions_flow_posts_comment(self):
        with tempfile.TemporaryDirectory() as d:
            event = Path(d, "event.json")
            event.write_text(json.dumps({"pull_request": {
                "number": 7, "title": "Add feature", "body": "desc",
                "base": {"sha": "BASE"}, "head": {"sha": "HEAD1"}}}), encoding="utf-8")
            env = {"GITHUB_EVENT_PATH": str(event), "GITHUB_TOKEN": "t",
                   "GITHUB_REPOSITORY": "o/r"}
            fake = FakeAsk()
            with mock.patch.dict(os.environ, env), \
                 mock.patch.object(diffs, "git_diff", return_value=file_diff("src/app.py")) as gd, \
                 mock.patch.object(grok, "ask", fake), \
                 mock.patch.object(github, "find_pr_comment", return_value=None), \
                 mock.patch.object(github, "upsert_comment", return_value="u") as up:
                code = cli.main(["--log", str(Path(d, "u.jsonl")), "review", "--post"])
            self.assertEqual(code, 0)
            self.assertEqual(gd.call_args.args[1:], ("BASE", "HEAD1"))
            repo, number, body, marker, token = up.call_args.args
            self.assertEqual((repo, number, marker, token), ("o/r", 7, review.MARKER, "t"))
            self.assertIn("## Grok review", body)
            self.assertEqual(grok.summarize_log(Path(d, "u.jsonl"))["calls"], 1)


class ReviewWithoutEventTests(unittest.TestCase):
    def run_cli(self, *argv):
        import io
        from contextlib import redirect_stderr
        from unittest import mock
        from grok_repo_analyzer.cli import main

        err = io.StringIO()
        with mock.patch.dict(os.environ, {}, clear=False), redirect_stderr(err):
            os.environ.pop("GITHUB_EVENT_PATH", None)
            code = main(list(argv))
        return code, err.getvalue()

    def test_missing_base_outside_actions_explains_how_to_run(self):
        code, err = self.run_cli("review", "--dry-run")
        self.assertEqual(code, 2)
        self.assertIn("pass --base", err)

    def test_post_outside_actions_says_it_needs_a_pr_workflow(self):
        code, err = self.run_cli("review", "--base", "HEAD", "--post")
        self.assertEqual(code, 2)
        self.assertIn("--post only works inside a pull_request workflow", err)


if __name__ == "__main__":
    unittest.main()
