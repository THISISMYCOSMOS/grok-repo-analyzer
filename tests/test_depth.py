"""Chunked analysis and path checking. No network: grok.ask is replaced by a fake."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from grok_repo_analyzer import cli, collector, grok, verify


def make_repo(root: Path, n_src: int = 6, size: int = 300) -> None:
    (root / "README.md").write_text("# demo\n", encoding="utf-8")
    (root / "pkg").mkdir()
    for i in range(n_src):
        (root / "pkg" / f"mod{i}.py").write_text("x = 1\n" * (size // 6), encoding="utf-8")


class PackChunksTests(unittest.TestCase):
    def test_splits_and_caps_chunks(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            make_repo(root)
            # each block is ~330 chars; 700 fits two per chunk
            repo = collector.pack_chunks(root, chunk_chars=700, max_chunks=2)
            self.assertEqual(len(repo.chunks), 2)
            self.assertTrue(all(len(c) <= 700 for c in repo.chunks))
            self.assertEqual(repo.chunk_files[0][0], "README.md")
            packed = sum(len(f) for f in repo.chunk_files)
            self.assertEqual(packed + repo.skipped, 7)
            self.assertGreater(repo.skipped, 0)

    def test_small_files_backfill_earlier_chunks(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "README.md").write_text("r" * 100, encoding="utf-8")
            (root / "a_big.py").write_text("b" * 900, encoding="utf-8")
            (root / "z_small.py").write_text("s" * 100, encoding="utf-8")
            repo = collector.pack_chunks(root, chunk_chars=1000, max_chunks=2)
            # README opens chunk 1, the big file needs chunk 2, the small file fits back in chunk 1
            self.assertEqual(repo.chunk_files, [["README.md", "z_small.py"], ["a_big.py"]])

    def test_everything_fits_in_one_chunk(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            make_repo(root)
            repo = collector.pack_chunks(root, chunk_chars=100_000, max_chunks=4)
            self.assertEqual(len(repo.chunks), 1)
            self.assertEqual(repo.skipped, 0)


class VerifyTests(unittest.TestCase):
    FILES = ["README.md", "pyproject.toml", "src/itsdangerous/signer.py",
             "src/itsdangerous/timed.py", "tests/test_signer.py"]

    def test_cited_paths_filters_identifiers(self):
        text = ("See `src/itsdangerous/signer.py:42`, `json.dumps`, `2.3.0`, "
                "`hmac.compare_digest`, `pyproject.toml`, `Signer`, `src/itsdangerous/`.")
        self.assertEqual(verify.cited_paths(text),
                         ["src/itsdangerous/signer.py", "pyproject.toml", "src/itsdangerous"])

    def test_check_marks_missing(self):
        text = ("`src/itsdangerous/signer.py::Signer.sign` and `itsdangerous/timed.py` "
                "and `src/itsdangerous/crypto.py` and `docs/index.rst`")
        r = verify.check(text, self.FILES)
        self.assertEqual(r.verified, ["src/itsdangerous/signer.py", "itsdangerous/timed.py"])
        self.assertEqual(r.missing, ["src/itsdangerous/crypto.py", "docs/index.rst"])
        out = verify.render(r)
        self.assertIn("2/4 cited paths exist", out)
        self.assertIn("- `docs/index.rst`", out)


class FakeGrok:
    def __init__(self):
        self.calls = []

    def __call__(self, system, user, model=grok.DEFAULT_MODEL, timeout=300):
        self.calls.append((system, user))
        text = ("## Summary\nDemo. See `pkg/mod0.py` and `pkg/ghost.py`."
                if system == cli.SYSTEM_PROMPT else f"notes {len(self.calls)}: `pkg/mod1.py`")
        return grok.GrokResult(text, model, 100, 10, 0.001, f"resp_{len(self.calls)}")


class AnalyzeCommandTests(unittest.TestCase):
    def run_cli(self, root: Path, out: Path, *extra):
        fake = FakeGrok()
        with mock.patch.object(grok, "ask", fake), \
             mock.patch.dict(os.environ, {}, clear=False):
            code = cli.main(["--log", str(out / "u.jsonl"), "analyze", str(root),
                             "--out", str(out), *extra])
        return code, fake

    def test_chunked_makes_n_plus_one_calls_and_checks_paths(self):
        with tempfile.TemporaryDirectory() as d, tempfile.TemporaryDirectory() as o:
            root, out = Path(d), Path(o)
            make_repo(root)
            code, fake = self.run_cli(root, out, "--chunks", "3", "--budget", "700")
            self.assertEqual(code, 0)
            self.assertEqual(len(fake.calls), 4)  # 3 chunks + merge
            self.assertTrue(all(s == cli.CHUNK_PROMPT for s, _ in fake.calls[:3]))
            merge_user = fake.calls[-1][1]
            self.assertIn("Notes from part 1", merge_user)
            self.assertIn("Notes from part 3", merge_user)

            report = (out / f"{root.resolve().name}.md").read_text(encoding="utf-8")
            self.assertIn("- API calls: 4", report)
            self.assertIn("- Cost: $0.0040", report)
            self.assertIn("1/2 cited paths exist", report)
            self.assertIn("- `pkg/ghost.py`", report)
            self.assertEqual(grok.summarize_log(out / "u.jsonl")["calls"], 4)

    def test_default_is_single_call(self):
        with tempfile.TemporaryDirectory() as d, tempfile.TemporaryDirectory() as o:
            root, out = Path(d), Path(o)
            make_repo(root)
            code, fake = self.run_cli(root, out)
            self.assertEqual(code, 0)
            self.assertEqual(len(fake.calls), 1)


if __name__ == "__main__":
    unittest.main()
