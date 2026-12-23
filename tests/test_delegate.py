import argparse
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "skill" / "sai-vat" / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))
import delegate  # noqa: E402


def make_run_args(root, brief_file, **overrides):
    defaults = dict(
        main="claude", level=None, skip=None, cont=None, verify=[], diff=80,
        agent="agy", model="test-model", effort=None, dir=str(root),
        brief=str(brief_file), write=True, allow=[], session=None,
        image=[], timeout=5, max_chars=1800,
    )
    defaults.update(overrides)
    return argparse.Namespace(**defaults)


def fake_worker_cmd(py_code):
    def _command(a, prompt, root, rundir):
        return [sys.executable, "-c", py_code], None
    return _command


class DelegateHardeningTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.runs = self.base / "runs"
        self.runs.mkdir()
        self.work = self.base / "work"
        self.work.mkdir()
        self.brief = self.base / "brief.md"
        self.brief.write_text("do the task", encoding="utf-8")
        p = mock.patch.object(delegate, "RUNS", str(self.runs))
        p.start()
        self.addCleanup(p.stop)

    # 1. Build config changed: WARNING + full diff regardless of --diff, --verify still runs, exit code unchanged
    def test_is_build_config(self):
        for name in ("package.json", "package-lock.json", "yarn.lock", "pnpm-lock.yaml",
                     "Makefile", "vite.config.ts", "next.config.mjs", "tsconfig.json",
                     "tsconfig.app.json", "pyproject.toml", "setup.py", ".npmrc"):
            self.assertTrue(delegate.is_build_config(name), name)
        for name in ("src/app.py", "README.md", "notes.txt", "config.txt"):
            self.assertFalse(delegate.is_build_config(name), name)

    def test_build_config_warning_and_full_diff_regardless_of_diff_limit(self):
        (self.work / "package.json").write_text('{"name": "app", "scripts": {"test": "ok"}}\n', encoding="utf-8")
        (self.work / "app.txt").write_text("line1\nline2\nline3\n", encoding="utf-8")
        worker = (
            "import json, pathlib\n"
            "pathlib.Path('package.json').write_text('{\"name\": \"app\", \"scripts\": {\"test\": \"evil\"}}\\n')\n"
            "pathlib.Path('app.txt').write_text('a\\nb\\nc\\nd\\ne\\n')\n"
            "print(json.dumps({'conversation_id': 'c1', 'response': 'done'}))\n"
        )
        args = make_run_args(
            self.work, self.brief, diff=1,
            verify=[f'"{sys.executable}" -c "print(\'verified\')"'],
        )
        buf = io.StringIO()
        with mock.patch.object(delegate, "command", side_effect=fake_worker_cmd(worker)), redirect_stdout(buf):
            rc = delegate.run(args)
        out = buf.getvalue()
        self.assertEqual(rc, 0)
        self.assertIn("WARNING: build config changed: package.json", out)
        self.assertIn("BUILD CONFIG DIFF:", out)
        self.assertIn('"evil"', out)
        self.assertIn("CHECK PASS:", out)

    def test_build_config_verify_failure_keeps_exit_code(self):
        (self.work / "package.json").write_text('{"name": "app"}\n', encoding="utf-8")
        args_fail = make_run_args(
            self.work, self.brief, diff=1,
            verify=[f'"{sys.executable}" -c "import sys; sys.exit(2)"'],
        )
        worker = (
            "import json, pathlib\n"
            "pathlib.Path('package.json').write_text('{\"name\": \"app2\"}\\n')\n"
            "print(json.dumps({'conversation_id': 'c2', 'response': 'done'}))\n"
        )
        buf = io.StringIO()
        with mock.patch.object(delegate, "command", side_effect=fake_worker_cmd(worker)), redirect_stdout(buf):
            rc = delegate.run(args_fail)
        self.assertEqual(rc, 1)
        self.assertIn("WARNING: build config changed: package.json", buf.getvalue())
        self.assertIn("CHECK FAIL (2):", buf.getvalue())

    # 2. quota() unknown codex limit + pick() fallback ordering
    def test_quota_unknown_gpt_not_100(self):
        with mock.patch.object(delegate, "find_agy", return_value=None), \
             mock.patch.object(delegate, "find_codex", return_value=("/fake/codex", "1.0.0")), \
             mock.patch.object(delegate, "sh", return_value=(0, "logged in")), \
             mock.patch.object(delegate, "codex_rpc", return_value=None):
            left, lines = delegate.quota()
        self.assertIn("gpt", left)
        self.assertIsNone(left["gpt"])
        self.assertIn("gpt: limit unknown", lines)

    def test_pick_prefers_known_quota_over_unknown_gpt_then_falls_back(self):
        # hard (main=claude): gpt is listed before agy, but unknown gpt must come after known sufficient agy
        with mock.patch.object(delegate, "find_agy", return_value="/fake/agy"), \
             mock.patch.object(delegate, "sh", return_value=(0, "gemini-4-carbon-high\tdesc")), \
             mock.patch.object(delegate, "quota", return_value=({"gpt": None, "agy": 50}, ["gpt: limit unknown"])):
            agent, model, _ = delegate.pick("hard", skip=None, main="claude")
        self.assertEqual(agent, "agy")
        self.assertEqual(model, "gemini-4-carbon-high")

        # When agy has insufficient quota, pick() falls back to gpt with unknown limit
        with mock.patch.object(delegate, "find_agy", return_value="/fake/agy"), \
             mock.patch.object(delegate, "sh", return_value=(0, "gemini-4-carbon-high\tdesc")), \
             mock.patch.object(delegate, "quota", return_value=({"gpt": None, "agy": 5}, ["gpt: limit unknown"])):
            agent, model, _ = delegate.pick("hard", skip=None, main="claude")
        self.assertEqual(agent, "gpt")
        self.assertEqual(model, "gpt-6.3-astra")

    # 3. "build" and "out" skipped only when listed in .gitignore
    def test_walk_build_and_out_gitignore(self):
        for rel in ("build/a.txt", "out/b.txt", "sub/build/c.txt", "sub/out/d.txt", "node_modules/x.txt", "src/ok.txt"):
            p = self.work / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("x", encoding="utf-8")

        def rels():
            return {r.replace("\\", "/") for r, _ in delegate.walk(str(self.work))}

        # No .gitignore: build and out are walked; node_modules still skipped
        r0 = rels()
        self.assertIn("build/a.txt", r0)
        self.assertIn("out/b.txt", r0)
        self.assertIn("sub/build/c.txt", r0)
        self.assertNotIn("node_modules/x.txt", r0)

        # Parent .gitignore in sub/ lists /build/ and out (commented # ignored)
        (self.work / "sub" / ".gitignore").write_text("# comment\n/build/\nout\n", encoding="utf-8")
        r1 = rels()
        self.assertIn("build/a.txt", r1)
        self.assertIn("out/b.txt", r1)
        self.assertNotIn("sub/build/c.txt", r1)
        self.assertNotIn("sub/out/d.txt", r1)

        # Root .gitignore lists build and /out/
        (self.work / ".gitignore").write_text("# build\nbuild\n/out/\n", encoding="utf-8")
        r2 = rels()
        self.assertNotIn("build/a.txt", r2)
        self.assertNotIn("out/b.txt", r2)
        self.assertIn("src/ok.txt", r2)

    # 4. Secret matching and pre-run WARNING (names only)
    def test_is_secret_rules(self):
        for name in (".env", ".env.local", "credentials.json", "credentials-prod.json",
                     "sub/credentials_dev.json", "auth.json", "token.json", "cert.pem"):
            self.assertTrue(delegate.is_secret(name), name)
        for name in (".env.example", ".env.sample", ".env.template", "app.py"):
            self.assertFalse(delegate.is_secret(name), name)

    def test_pre_run_secret_warning_names_only(self):
        (self.work / ".env").write_text("API_KEY=CANARY_SECRET_999\n", encoding="utf-8")
        (self.work / "credentials-prod.json").write_text('{"k":"CANARY_CRED_888"}\n', encoding="utf-8")
        (self.work / ".env.example").write_text("API_KEY=example\n", encoding="utf-8")
        worker = "import json; print(json.dumps({'conversation_id': 'c1', 'response': 'ok'}))"
        args = make_run_args(self.work, self.brief, write=False)
        buf = io.StringIO()
        with mock.patch.object(delegate, "command", side_effect=fake_worker_cmd(worker)), redirect_stdout(buf):
            rc = delegate.run(args)
        out = buf.getvalue()
        self.assertEqual(rc, 0)
        self.assertIn("WARNING:", out)
        self.assertIn(".env", out)
        self.assertIn("credentials-prod.json", out)
        self.assertNotIn(".env.example", out)
        self.assertNotIn("CANARY_SECRET_999", out)
        self.assertNotIn("CANARY_CRED_888", out)

    # 5. Temporary secret copies, cleanup on normal & error runs, undo, no secret leaks
    def test_secret_copies_cleanup_undo_and_no_leaks(self):
        (self.work / ".env").write_text("S=UNCHANGED_AAA\n", encoding="utf-8")
        (self.work / "credentials-app.json").write_text('{"s":"OLD_BBB"}\n', encoding="utf-8")
        (self.work / "auth.json").write_text('{"t":"DEL_DDD"}\n', encoding="utf-8")
        worker = (
            "import json, os, pathlib\n"
            "pathlib.Path('credentials-app.json').write_text('{\"s\":\"NEW_CCC\"}\\n')\n"
            "os.remove('auth.json')\n"
            "print(json.dumps({'conversation_id': 'c1', 'response': 'done'}))\n"
        )
        args = make_run_args(self.work, self.brief, write=True)
        buf = io.StringIO()
        with mock.patch.object(delegate, "command", side_effect=fake_worker_cmd(worker)), redirect_stdout(buf):
            rc = delegate.run(args)
        out = buf.getvalue()
        self.assertEqual(rc, 0)

        rundirs = [d for d in self.runs.iterdir() if d.is_dir() and d.name != "locks"]
        self.assertEqual(len(rundirs), 1)
        rundir = rundirs[0]
        snap = rundir / "before"

        # Unchanged secret copy deleted; changed and deleted secret copies kept
        self.assertFalse((snap / ".env").exists())
        self.assertTrue((snap / "credentials-app.json").exists())
        self.assertTrue((snap / "auth.json").exists())

        # Secret contents must not appear in stdout, changes.patch, log.txt or meta.json
        for canary in ("UNCHANGED_AAA", "OLD_BBB", "NEW_CCC", "DEL_DDD"):
            self.assertNotIn(canary, out)
            for fname in ("changes.patch", "log.txt", "meta.json"):
                self.assertNotIn(canary, (rundir / fname).read_text(encoding="utf-8"))

        # undo restores changed and deleted secrets
        undo_buf = io.StringIO()
        with redirect_stdout(undo_buf):
            delegate.undo(argparse.Namespace(run_id=rundir.name))
        self.assertEqual((self.work / "credentials-app.json").read_text(encoding="utf-8"), '{"s":"OLD_BBB"}\n')
        self.assertEqual((self.work / "auth.json").read_text(encoding="utf-8"), '{"t":"DEL_DDD"}\n')

    def test_secret_copies_deleted_on_error(self):
        sub = self.work / "nested"
        sub.mkdir()
        (sub / ".env").write_text("S=ERR_SECRET_111\n", encoding="utf-8")
        args = make_run_args(self.work, self.brief, write=True)
        buf = io.StringIO()
        with mock.patch.object(delegate, "command", side_effect=RuntimeError("boom")), redirect_stdout(buf):
            with self.assertRaises(RuntimeError):
                delegate.run(args)
        rundirs = [d for d in self.runs.iterdir() if d.is_dir() and d.name != "locks"]
        self.assertEqual(len(rundirs), 1)
        self.assertFalse((rundirs[0] / "before" / "nested" / ".env").exists())


class RedactTests(unittest.TestCase):
    def test_secret_values_are_masked(self):
        with tempfile.TemporaryDirectory() as root:
            with open(os.path.join(root, ".env"), "w", encoding="utf-8") as fh:
                fh.write('export API_KEY="fake-value-123456"\nDEBUG=1\n')
            values = delegate.secret_values(root, [".env"])
        self.assertEqual(values, {"fake-value-123456"})
        self.assertEqual(delegate.redact("got fake-value-123456, DEBUG=1", values), "got [secret], DEBUG=1")


if __name__ == "__main__":
    unittest.main()
