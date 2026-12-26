import argparse
import importlib.util
import io
import json
import os
import subprocess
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


def isolate_home_env(testcase, home, extra=None):
    home = Path(home)
    home.mkdir(parents=True, exist_ok=True)
    updates = {"HOME": str(home), "USERPROFILE": str(home)}
    if extra:
        updates.update(extra)
    env = mock.patch.dict(os.environ, updates)
    env.start()
    testcase.addCleanup(env.stop)
    os.environ.pop("SAI_VAT_WORKER", None)
    os.environ.pop("CODEX_HOME", None)


def fake_worker_cmd(py_code):
    def _command(a, prompt, root, rundir):
        return [sys.executable, "-c", py_code], None
    return _command


class CodexBoundaryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.home = self.base / "home"
        self.work = self.home / "Local" / "Temp" / "project"
        self.work.mkdir(parents=True)
        self.brief = self.home / "brief.md"
        self.brief.write_text("test", encoding="utf-8")
        isolate_home_env(self, self.home, {
            "LOCALAPPDATA": str(self.home / "Local"), "APPDATA": str(self.base / "Roaming"),
        })
        os.environ.pop("CODEX_THREAD_ID", None)
        script = self.home / ".codex/skills/sai-vat/scripts/delegate.py"
        script.parent.mkdir(parents=True)
        script.write_bytes((SCRIPTS_DIR / "delegate.py").read_bytes())
        spec = importlib.util.spec_from_file_location("installed", script)
        self.locked = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.locked)

    def save_meta(self, **updates):
        folder = Path(self.locked.RUNS) / "old"
        folder.mkdir(parents=True, exist_ok=True)
        meta = vars(make_run_args(self.work, self.brief))
        meta.update(updates)
        (folder / "meta.json").write_text(json.dumps(meta), encoding="utf-8")

    def test_lock_follows_install_even_with_main_claude_and_saved_options(self):
        for opt in ("allow", "verify"):
            params = {opt: ["echo test"]}
            with self.subTest(opt=opt), self.assertRaisesRegex(SystemExit, "Run the checks yourself"):
                self.locked.run(make_run_args(self.work, self.brief, **params))
            with self.assertRaisesRegex(SystemExit, "Run the checks yourself"):
                self.locked.run(make_run_args(self.work, self.brief, cont="missing", **params))
            self.save_meta(**params)
            with self.assertRaisesRegex(SystemExit, "Run the checks yourself"):
                self.locked.run(make_run_args(self.work, self.brief, cont="old"))

    def test_protected_directories_before_quota_and_from_meta(self):
        for path in (Path(self.home.anchor), self.base, self.home, self.home / ".codex",
                     self.home / ".claude/skills", self.home / ".gemini", self.home / ".ssh/sub",
                     self.home / ".custom", self.base / "Roaming", self.base / "Roaming/sub",
                     self.home / "AppData/Local/agy", self.home / "Documents",
                     self.home / "Documents/PowerShell/sub"):
            with self.subTest(path=path), mock.patch.object(self.locked, "pick") as pick:
                with self.assertRaisesRegex(SystemExit, "protected --dir"):
                    self.locked.run(make_run_args(path, self.brief, agent=None, model=None, level="easy"))
                pick.assert_not_called()
        if os.name == "nt":
            with self.assertRaisesRegex(SystemExit, "protected --dir"):
                self.locked.work_dir("\\\\?\\" + str(self.home / ".codex"))
        self.save_meta(dir=str(self.home / ".codex"))
        with self.assertRaisesRegex(SystemExit, "protected --dir"):
            self.locked.run(make_run_args(self.work, self.brief, cont="old"))
        with self.assertRaisesRegex(SystemExit, "protected --dir"):
            self.locked.undo(argparse.Namespace(run_id="old"))
        self.save_meta()
        with self.assertRaisesRegex(SystemExit, "protected --dir"):
            self.locked.run(make_run_args(self.home, self.brief, cont="old"))

    def test_temp_and_nested_dot_folder_allowed_but_link_to_protected_folder_refused(self):
        for path in (self.work, self.work / ".nested", self.base / "Roaming-other", self.home / "AppData/Local/Temp/x",
                     self.home / "Documents/project"):
            self.assertEqual(self.locked.work_dir(path), str(path))
        link = self.work / "link"
        target = self.home / ".codex"
        if os.name == "nt":
            subprocess.run(["cmd", "/d", "/c", "mklink", "/J", str(link), str(target)],
                           check=True, capture_output=True)
        else:
            link.symlink_to(target, target_is_directory=True)
        with self.assertRaisesRegex(SystemExit, "protected --dir"):
            self.locked.work_dir(link / "skills")
        self.save_meta(before={"link/file": None}, after={"link/file": None})
        with self.assertRaisesRegex(SystemExit, "outside --dir"):
            self.locked.undo(argparse.Namespace(run_id="old"))

    def test_run_id_traversal_refused_on_every_host(self):
        for host in (delegate, self.locked):
            for bad in ("../old", "a/b", "a\\b", "a..b", "..", "C:old"):
                with self.subTest(bad=bad), self.assertRaisesRegex(SystemExit, "invalid run id"):
                    host.run(make_run_args(self.work, self.brief, cont=bad))
                with self.assertRaisesRegex(SystemExit, "invalid run id"):
                    host.undo(argparse.Namespace(run_id=bad))

    def test_startup_absolutizes_inputs_and_ignores_caller_programs(self):
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(self.home)
        for name in ("agy.cmd", "codex.bat", "agy", "codex"):
            (self.home / name).touch(mode=0o755)
        os.environ["PATH"] = os.pathsep.join((".", str(self.home)))
        with mock.patch.object(delegate, "run") as run, mock.patch.object(delegate, "sh") as sh:
            delegate.main(["run", "--dir", "Local/Temp/project", "--brief", "brief.md",
                           "--image", "a.png", "--image", "b.png"])
            args = run.call_args.args[0]
            self.assertEqual((args.dir, args.brief), (str(self.work), str(self.brief)))
            self.assertEqual(args.image, [str(self.home / name) for name in ("a.png", "b.png")])
            self.assertNotEqual(Path.cwd(), self.home)
            self.assertIsNone(delegate.find_agy())
            self.assertEqual(delegate.find_codex(), (None, ""))
            with redirect_stdout(io.StringIO()), self.assertRaises(SystemExit):
                delegate.pick("easy")
            sh.assert_not_called()

    def test_non_codex_install_still_verifies_in_dir_with_codex_main_and_thread(self):
        os.environ["CODEX_THREAD_ID"] = "thread"
        (self.work / "marker").touch()
        args = make_run_args(self.work, self.brief, main="codex", allow=["echo test"],
                             verify=[f'"{sys.executable}" -c "open(\'marker\').close()"'])
        worker = fake_worker_cmd("print('{\"response\":\"ok\"}')")
        with mock.patch.object(delegate, "RUNS", str(self.base / "runs")), \
             mock.patch.object(delegate, "command", side_effect=worker), redirect_stdout(io.StringIO()):
            self.assertEqual(delegate.run(args), 0)

    def test_sandbox_hint_and_login_failure(self):
        with mock.patch.object(delegate, "find_agy", return_value=None), \
             mock.patch.object(delegate, "find_codex", return_value=("codex", "")), \
             mock.patch.object(delegate, "sh", return_value=(1, "")):
            with redirect_stdout(io.StringIO()) as buf:
                self.assertEqual(delegate.check(), 3)
            self.assertNotIn("HINT:", buf.getvalue())
            self.assertIn("login check failed (not logged in, or blocked by a sandbox)", buf.getvalue())
            os.environ["CODEX_THREAD_ID"] = "thread"
            with redirect_stdout(io.StringIO()) as buf:
                self.assertEqual(delegate.check(), 3)
                with self.assertRaises(SystemExit) as exc:
                    delegate.pick("easy")
            self.assertEqual(exc.exception.code, 3)
            hints = [line for line in buf.getvalue().splitlines() if line.startswith("HINT:")]
            self.assertEqual(len(hints), 2)
            for hint in hints:
                self.assertIn(f'python "{Path(delegate.__file__).resolve()}"', hint)
                self.assertIn("no variables, pipes, ; or &", hint)
                self.assertIn("Do not read delegate.py", hint)


class DelegateHardeningTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.home = self.base / "home"
        isolate_home_env(self, self.home)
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
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        isolate_home_env(self, Path(self.tmp.name) / "home")

    def test_secret_values_are_masked(self):
        with tempfile.TemporaryDirectory() as root:
            with open(os.path.join(root, ".env"), "w", encoding="utf-8") as fh:
                fh.write('export API_KEY="fake-value-123456"\nDEBUG=1\n')
            values = delegate.secret_values(root, [".env"])
        self.assertEqual(values, {"fake-value-123456"})
        self.assertEqual(delegate.redact("got fake-value-123456, DEBUG=1", values), "got [secret], DEBUG=1")


class FallbackAndSelectionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.home = self.base / "home"
        isolate_home_env(self, self.home)
        self.runs = self.base / "runs"
        self.runs.mkdir()
        self.work = self.base / "work"
        self.work.mkdir()
        self.brief = self.base / "brief.md"
        self.brief.write_text("do the task", encoding="utf-8")
        p = mock.patch.object(delegate, "RUNS", str(self.runs))
        p.start()
        self.addCleanup(p.stop)

    def _mock_pick_env(self, offered, left):
        return (
            mock.patch.object(delegate, "find_agy", return_value="/fake/agy"),
            mock.patch.object(delegate, "sh", return_value=(0, "\n".join(f"{m}\tdesc" for m in offered))),
            mock.patch.object(delegate, "quota", return_value=(left, ["agy: ok", "gpt: ok"])),
        )

    def _run_with_workers(self, args, scripts_by_call, offered, left):
        seen = []

        def _command(a, prompt, root, rundir):
            seen.append((a.agent, a.model, a.effort))
            code = scripts_by_call[len(seen) - 1]
            return [sys.executable, "-c", code], None

        p1, p2, p3 = self._mock_pick_env(offered, left)
        buf = io.StringIO()
        with p1, p2, p3, mock.patch.object(delegate, "command", side_effect=_command), redirect_stdout(buf):
            rc = delegate.run(args)
        return rc, buf.getvalue(), seen

    def test_fallback_on_model_rejected_and_not_recognized_keeps_logs(self):
        offered = ["gemini-4-neon-medium", "gemini-helium-high"]
        left = {"agy": 80, "gpt": 80}
        workers = [
            "import sys; sys.stderr.write('Error: invalid model selection\\n'); sys.exit(1)",
            "import json, sys; print(json.dumps({'type': 'error', 'message': 'model not recognized'})); sys.exit(1)",
            "import json, pathlib; pathlib.Path('ok.txt').write_text('hi\\n'); print(json.dumps({'conversation_id': 'c3', 'response': 'done'}))",
        ]
        args = make_run_args(self.work, self.brief, level="normal", agent=None, model=None, write=True)
        rc, out, seen = self._run_with_workers(args, workers, offered, left)
        self.assertEqual(rc, 0)
        self.assertEqual([m for _, m, _ in seen], ["gemini-4-neon-medium", "gpt-6.2-sol", "gemini-helium-high"])
        self.assertIn("FALLBACK: gemini-4-neon-medium: model rejected -> gpt-6.2-sol", out)
        self.assertIn("FALLBACK: gpt-6.2-sol: model rejected -> gemini-helium-high", out)
        self.assertIn("DONE ", out)
        rundirs = [d for d in self.runs.iterdir() if d.is_dir() and d.name != "locks"]
        self.assertEqual(len(rundirs), 3)
        for d in rundirs:
            self.assertTrue((d / "log.txt").exists())

    def test_fallback_on_denied_permission_write_and_readonly(self):
        offered = ["gemini-4-neon-medium", "gemini-helium-high"]
        left = {"agy": 80}
        # Write run: denied action + no file change -> falls back even on exit 0
        workers = [
            "import json; print(json.dumps({'conversation_id': 'c1', 'response': 'cannot edit', 'denied_actions': [{'action': 'edit_file'}]}))",
            "import json, pathlib; pathlib.Path('x.txt').write_text('ok\\n'); print(json.dumps({'conversation_id': 'c2', 'response': 'fixed'}))",
        ]
        args = make_run_args(self.work, self.brief, level="normal", agent=None, model=None, write=True)
        rc, out, seen = self._run_with_workers(args, workers, offered, left)
        self.assertEqual(rc, 0)
        self.assertEqual([m for _, m, _ in seen], ["gemini-4-neon-medium", "gemini-helium-high"])
        self.assertIn("FALLBACK: gemini-4-neon-medium: tool permission denied -> gemini-helium-high", out)

        # Read-only run: denied action + empty response -> falls back
        workers_ro_fail = [
            "import json; print(json.dumps({'conversation_id': 'c1', 'response': '', 'denied_actions': [{'action': 'shell'}]}))",
            "import json; print(json.dumps({'conversation_id': 'c2', 'response': 'answer at a.py:1'}))",
        ]
        args_ro_fail = make_run_args(self.work, self.brief, level="normal", agent=None, model=None, write=False)
        rc_rof, out_rof, seen_rof = self._run_with_workers(args_ro_fail, workers_ro_fail, offered, left)
        self.assertEqual(rc_rof, 0)
        self.assertEqual(len(seen_rof), 2)
        self.assertIn("FALLBACK: gemini-4-neon-medium: tool permission denied -> gemini-helium-high", out_rof)

        # Read-only run with denied action + usable response does NOT fall back
        workers_ro = [
            "import json; print(json.dumps({'conversation_id': 'c1', 'response': 'answer at a.py:1', 'denied_actions': [{'action': 'shell'}]}))",
        ]
        args_ro = make_run_args(self.work, self.brief, level="normal", agent=None, model=None, write=False)
        rc_ro, out_ro, seen_ro = self._run_with_workers(args_ro, workers_ro, offered, left)
        self.assertEqual(rc_ro, 0)
        self.assertEqual(len(seen_ro), 1)
        self.assertNotIn("FALLBACK:", out_ro)

    def test_fallback_on_empty_output_and_exit_3_when_exhausted(self):
        offered = ["gemini-4-hydrogen-medium"]
        left = {"agy": 80}
        workers = [""]
        args = make_run_args(self.work, self.brief, level="easy", agent=None, model=None, write=False)
        p1, p2, p3 = self._mock_pick_env(offered, left)
        buf = io.StringIO()
        with p1, p2, p3, mock.patch.object(delegate, "command", side_effect=fake_worker_cmd(workers[0])), redirect_stdout(buf):
            with self.assertRaises(SystemExit) as ctx:
                delegate.run(args)
        self.assertEqual(ctx.exception.code, 3)
        self.assertIn("NOBODY AVAILABLE", buf.getvalue())
        self.assertNotIn("FALLBACK:", buf.getvalue())

    def test_no_fallback_after_files_changed_timeout_verify_or_continue(self):
        offered = ["gemini-4-neon-medium", "gemini-helium-high"]
        left = {"agy": 80}

        # 1) Files changed + empty output -> NO fallback
        w_changed = "import pathlib; pathlib.Path('dirty.txt').write_text('changed\\n')"
        args1 = make_run_args(self.work, self.brief, level="normal", agent=None, model=None, write=True)
        rc1, out1, seen1 = self._run_with_workers(args1, [w_changed], offered, left)
        self.assertEqual(rc1, 1)
        self.assertEqual(len(seen1), 1)
        self.assertNotIn("FALLBACK:", out1)

        # 2) Failing --verify -> NO fallback
        w_ok = "import json; print(json.dumps({'conversation_id': 'c1', 'response': 'done'}))"
        args2 = make_run_args(
            self.work, self.brief, level="normal", agent=None, model=None, write=False,
            verify=[f'"{sys.executable}" -c "import sys; sys.exit(1)"'],
        )
        rc2, out2, seen2 = self._run_with_workers(args2, [w_ok], offered, left)
        self.assertEqual(rc2, 1)
        self.assertEqual(len(seen2), 1)
        self.assertNotIn("FALLBACK:", out2)
        self.assertIn("CHECK FAIL (1):", out2)

        # 3) Timeout -> NO fallback
        w_sleep = "import time; time.sleep(5)"
        args3 = make_run_args(self.work, self.brief, level="normal", agent=None, model=None, write=False, timeout=0.005)
        rc3, out3, seen3 = self._run_with_workers(args3, [w_sleep], offered, left)
        self.assertEqual(rc3, 1)
        self.assertEqual(len(seen3), 1)
        self.assertIn("TIMED OUT", out3)
        self.assertNotIn("FALLBACK:", out3)

        # 4) --continue -> NO fallback even on empty output
        prev = self.runs / "prev-run"
        prev.mkdir()
        (prev / "meta.json").write_text(json.dumps({
            "dir": str(self.work), "write": False, "session": "s1",
            "agent": "agy", "model": "gemini-4-neon-medium", "effort": None,
            "allow": [], "verify": [],
        }), encoding="utf-8")
        args4 = make_run_args(self.work, self.brief, level="normal", cont="prev-run", agent=None, model=None, write=False)
        rc4, out4, seen4 = self._run_with_workers(args4, [""], offered, left)
        self.assertEqual(rc4, 1)
        self.assertEqual(len(seen4), 1)
        self.assertNotIn("FALLBACK:", out4)

    def test_fallback_secrets_cleanup_lock_and_undo(self):
        (self.work / ".env").write_text("S=KEEP_SECRET_111\n", encoding="utf-8")
        (self.work / "app.txt").write_text("before\n", encoding="utf-8")
        offered = ["gemini-4-neon-medium", "gemini-helium-high"]
        left = {"agy": 80}
        workers = [
            "",  # attempt 1: empty output -> fallback
            "import json, pathlib; pathlib.Path('app.txt').write_text('after\\n'); print(json.dumps({'conversation_id': 'c2', 'response': 'done'}))",
        ]
        args = make_run_args(self.work, self.brief, level="normal", agent=None, model=None, write=True)
        rc, out, seen = self._run_with_workers(args, workers, offered, left)
        self.assertEqual(rc, 0)
        self.assertEqual(len(seen), 2)

        # Lock must be released after run() returns
        lock = delegate.lock_dir(str(self.work))
        lock.close()

        # Both attempt logs exist; secret copies cleaned from both attempts
        rundirs = sorted(d for d in self.runs.iterdir() if d.is_dir() and d.name != "locks")
        self.assertEqual(len(rundirs), 2)
        for d in rundirs:
            self.assertTrue((d / "log.txt").exists())
            self.assertFalse((d / "before" / ".env").exists())

        # Extract reported run_id from DONE line and verify undo restores app.txt
        done_line = next(l for l in out.splitlines() if l.startswith("DONE "))
        reported_id = done_line.split()[1]
        undo_buf = io.StringIO()
        with redirect_stdout(undo_buf):
            delegate.undo(argparse.Namespace(run_id=reported_id))
        self.assertEqual((self.work / "app.txt").read_text(encoding="utf-8"), "before\n")

    def test_level_vs_agent_model_effort_overrides(self):
        offered = ["gemini-4-carbon-high", "gemini-4-neon-xhigh"]
        left = {"agy": 80, "gpt": 80}
        w_ok = "import json; print(json.dumps({'conversation_id': 'c1', 'response': 'ok'}))"

        # 1) --agent + --model wins over --level (no pick, no fallback)
        args_explicit = make_run_args(
            self.work, self.brief, level="hard", agent="agy", model="custom-model", effort="low", write=False,
        )
        w_bad = "import sys; sys.stderr.write('invalid model selection\\n'); sys.exit(1)"
        buf = io.StringIO()
        seen = []
        def _cmd(a, prompt, root, rundir):
            seen.append((a.agent, a.model, a.effort))
            return [sys.executable, "-c", w_bad], None
        with mock.patch.object(delegate, "pick", side_effect=AssertionError("pick must not be called")), \
             mock.patch.object(delegate, "command", side_effect=_cmd), redirect_stdout(buf):
            rc = delegate.run(args_explicit)
        self.assertEqual(rc, 1)
        self.assertEqual(seen, [("agy", "custom-model", "low")])
        self.assertNotIn("FALLBACK:", buf.getvalue())

        # 2) --agent alone limits pick() to that agent (and fallback stays in that agent)
        args_agent = make_run_args(
            self.work, self.brief, level="hard", agent="agy", model=None, effort=None, write=False,
        )
        workers = ["", w_ok]
        rc, out, seen = self._run_with_workers(args_agent, workers, offered, left)
        self.assertEqual(rc, 0)
        self.assertEqual(seen, [("agy", "gemini-4-carbon-high", None), ("agy", "gemini-4-neon-xhigh", None)])

        # 3) --model without --agent is an error (even with --level)
        args_no_agent = make_run_args(self.work, self.brief, level="hard", agent=None, model="some-model", write=False)
        with self.assertRaises(SystemExit) as ctx:
            delegate.run(args_no_agent)
        self.assertIn("--agent", str(ctx.exception))

        # 4) explicit --effort replaces the level's effort (on initial pick and fallback)
        args_effort = make_run_args(
            self.work, self.brief, level="hard", agent=None, model=None, effort="low", write=False,
        )
        workers = ["", w_ok]
        rc, out, seen = self._run_with_workers(args_effort, workers, offered, left)
        self.assertEqual(rc, 0)
        self.assertEqual(seen, [("gpt", "gpt-6.3-astra", "low"), ("agy", "gemini-4-carbon-high", "low")])


class TestRealRejectionMessage(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        isolate_home_env(self, Path(self.tmp.name) / "home")

    def test_codex_unsupported_model_is_a_rejection(self):
        out = '{"type": "turn.failed"}'
        text = "The 'x' model is not supported when using Codex with a ChatGPT account."
        a = argparse.Namespace(agent="gpt", write=True)
        self.assertEqual(delegate.fallback_reason(a, 1, False, out, "", text, [], []), "model rejected")
        self.assertIsNone(delegate.fallback_reason(a, 1, False, out, "", text, [], [("edit", "a.py", "")]))


class TestAgyMainAndNoRecursion(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.home = self.base / "home"
        isolate_home_env(self, self.home)
        self.runs = self.base / "runs"
        self.runs.mkdir()
        self.work = self.base / "work"
        self.work.mkdir()
        self.brief = self.base / "brief.md"
        self.brief.write_text("do the task", encoding="utf-8")
        p = mock.patch.object(delegate, "RUNS", str(self.runs))
        p.start()
        self.addCleanup(p.stop)

    def test_detect_install_paths(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("CODEX_THREAD_ID", None)
            main, home = delegate.detect_install(self.base / ".claude" / "skills" / "sai-vat" / "scripts" / "delegate.py")
            self.assertEqual((main, home), ("claude", (self.base / ".claude").resolve()))

            main, home = delegate.detect_install(self.base / ".codex" / "skills" / "sai-vat" / "scripts" / "delegate.py")
            self.assertEqual((main, home), ("codex", (self.base / ".codex").resolve()))

            main, home = delegate.detect_install(self.base / ".gemini" / "config" / "skills" / "sai-vat" / "scripts" / "delegate.py")
            self.assertEqual((main, home), ("agy", (self.base / ".gemini" / "config").resolve()))

            main, home = delegate.detect_install(self.base / "repo" / "skill" / "sai-vat" / "scripts" / "delegate.py")
            self.assertEqual((main, home), ("claude", Path.home() / ".sai-vat"))

        with mock.patch.dict(os.environ, {"CODEX_THREAD_ID": "t1"}):
            main, home = delegate.detect_install(self.base / ".gemini" / "config" / "skills" / "sai-vat" / "scripts" / "delegate.py")
            self.assertEqual((main, home), ("agy", (self.base / ".gemini" / "config").resolve()))

    def test_candidates_and_pick_for_agy_main(self):
        # easy keeps cheap agy model first
        self.assertEqual(delegate.candidates("easy", "agy")[0][:2], ("agy", "gemini-4-hydrogen-medium"))
        # normal, hard, design, review put gpt first, with agy models still present
        for level in ("normal", "hard", "design", "review"):
            cands = delegate.candidates(level, "agy")
            self.assertEqual(cands[0][0], "gpt", level)
            self.assertTrue(any(c[0] == "agy" for c in cands), level)

        # When gpt is out, agy models remain usable for all levels
        offered = ["gemini-4-hydrogen-medium", "gemini-4-neon-medium", "gemini-4-carbon-high", "claude-opus-5-5-high"]
        with mock.patch.object(delegate, "find_agy", return_value="/fake/agy"), \
             mock.patch.object(delegate, "sh", return_value=(0, "\n".join(f"{m}\tdesc" for m in offered))), \
             mock.patch.object(delegate, "quota", return_value=({"agy": 80, "agy-claude": 80}, ["agy: 80%"])):
            for level in ("easy", "normal", "hard", "design", "review"):
                agent, _, _ = delegate.pick(level, main="agy")
                self.assertEqual(agent, "agy", level)

        # Claude and Codex keep their existing order
        self.assertEqual(delegate.candidates("normal", "claude")[0][0], "agy")
        self.assertEqual(delegate.candidates("hard", "claude")[0][0], "gpt")
        self.assertEqual(delegate.candidates("design", "codex")[0][0], "agy")

    def test_no_recursion_guard_env_and_prompt(self):
        # Worker prompt tells worker not to delegate or use sai-vat
        for rules in (delegate.RULES_WRITE, delegate.RULES_READ):
            low = rules.lower()
            self.assertIn("worker", low)
            self.assertIn("sai-vat", low)
            self.assertIn("delegate", low)

        # Refuses to run when SAI_VAT_WORKER is set
        args = make_run_args(self.work, self.brief, write=False)
        with mock.patch.dict(os.environ, {"SAI_VAT_WORKER": "1"}), \
             mock.patch.object(delegate, "command", side_effect=AssertionError("must not launch worker")):
            with self.assertRaises(SystemExit) as ctx:
                delegate.run(args)
        self.assertIn("SAI_VAT_WORKER", str(ctx.exception))

        # Worker process receives SAI_VAT_WORKER=1
        worker = "import json, os; print(json.dumps({'conversation_id': 'c1', 'response': 'flag=' + os.environ.get('SAI_VAT_WORKER', '')}))"
        buf = io.StringIO()
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("SAI_VAT_WORKER", None)
            with mock.patch.object(delegate, "command", side_effect=fake_worker_cmd(worker)), redirect_stdout(buf):
                rc = delegate.run(args)
        self.assertEqual(rc, 0)
        self.assertIn("flag=1", buf.getvalue())

    def test_cli_accepts_main_agy_and_refuses_when_worker_env_set(self):
        import subprocess
        env = os.environ.copy()
        env["SAI_VAT_WORKER"] = "1"
        env["HOME"] = str(self.home)
        env["USERPROFILE"] = str(self.home)
        p = subprocess.run(
            [sys.executable, "-B", str(SCRIPTS_DIR / "delegate.py"), "run", "--main", "agy", "--dir", str(self.work)],
            input="brief", text=True, capture_output=True, env=env,
        )
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("SAI_VAT_WORKER", p.stderr)


class ConfigLockTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name).resolve()
        self.home = self.base / "home"
        isolate_home_env(self, self.home)
        self.runs = self.base / "runs"
        self.runs.mkdir()
        self.work = self.base / "work"
        self.work.mkdir()
        self.brief = self.base / "brief.md"
        self.brief.write_text("do the task", encoding="utf-8")
        p = mock.patch.object(delegate, "RUNS", str(self.runs))
        p.start()
        self.addCleanup(p.stop)

    def write_config(self, obj):
        cfg = self.home / ".sai-vat" / "config.json"
        cfg.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(obj, str):
            cfg.write_text(obj, encoding="utf-8")
        else:
            cfg.write_text(json.dumps(obj), encoding="utf-8")
        return cfg

    def test_config_replaces_levels_completely_and_never_adds_models(self):
        self.write_config({
            "levels": {
                "easy": [["agy", "gemini-4-neon-high", None], ["gpt", "gpt-6.3-astra", "high"]],
                "design": [["gpt", "gpt-6.3-astra", "high"]],
                "hard": [["agy", "gemini-4-carbon-high", None]],
            }
        })
        cfg = delegate.load_config()
        self.assertEqual([c[:3] for c in delegate.candidates("easy", "claude", cfg)],
                         [("agy", "gemini-4-neon-high", None), ("gpt", "gpt-6.3-astra", "high")])
        # --main codex/agy never adds models from hard into design
        self.assertEqual([c[:3] for c in delegate.candidates("design", "codex", cfg)],
                         [("gpt", "gpt-6.3-astra", "high")])
        self.assertEqual([c[:3] for c in delegate.candidates("design", "agy", cfg)],
                         [("gpt", "gpt-6.3-astra", "high")])
        # Unconfigured level has no candidates (never falls back to built-in LEVELS)
        self.assertEqual(delegate.candidates("review", "claude", cfg), [])
        # --skip and --agent never add models
        with mock.patch.object(delegate, "find_agy", return_value="/fake/agy"), \
             mock.patch.object(delegate, "sh", return_value=(0, "gemini-4-neon-high\tdesc\ngemini-4-carbon-high\tdesc")), \
             mock.patch.object(delegate, "quota", return_value=({"agy": 90, "gpt": 90}, ["ok"])), \
             redirect_stdout(io.StringIO()):
            self.assertEqual(delegate.pick("easy", agent="gpt", main="claude"), ("gpt", "gpt-6.3-astra", "high"))
            self.assertEqual(delegate.pick("easy", agent="agy", main="claude"), ("agy", "gemini-4-neon-high", None))
            with self.assertRaises(SystemExit) as ctx:
                delegate.pick("design", skip="gpt", main="codex")
            self.assertEqual(ctx.exception.code, 3)
            with self.assertRaises(SystemExit) as ctx2:
                delegate.pick("design", agent="agy", main="claude")
            self.assertEqual(ctx2.exception.code, 3)

    def test_config_order_beats_host_and_omitted_effort_is_filled(self):
        entries = [["agy", "gemini-4-neon-high", None], ["gpt", "gpt-6.3-astra", "high"]]
        self.write_config({"levels": {"normal": entries, "hard": entries[::-1]}})
        cfg = delegate.load_config()
        for main in ("claude", "codex", "agy"):
            self.assertEqual([c[0] for c in delegate.candidates("normal", main, cfg)], ["agy", "gpt"])
            self.assertEqual([c[0] for c in delegate.candidates("hard", main, cfg)], ["gpt", "agy"])
        seen = []

        def capture(a, *args):
            seen.append(a.effort)
            return fake_worker_cmd("import json; print(json.dumps({'response': 'ok'}))")(a, *args)

        with mock.patch.object(delegate, "command", side_effect=capture), \
             mock.patch.object(delegate, "parse", return_value=("s", "ok", {}, [])), redirect_stdout(io.StringIO()):
            delegate.run(make_run_args(self.work, self.brief, agent="gpt", model="gpt-6.3-astra",
                                       effort=None, write=False))
        self.assertEqual(seen, ["high"])

    def test_config_refuses_disallowed_model_effort_and_continue(self):
        self.write_config({
            "levels": {
                "easy": [["agy", "gemini-4-neon-high", None], ["gpt", "gpt-6.3-astra", "high"]],
            }
        })
        w_ok = "import json; print(json.dumps({'conversation_id': 'c1', 'response': 'ok'}))"
        # Disallowed model
        with self.assertRaises(SystemExit) as ctx:
            delegate.run(make_run_args(self.work, self.brief, agent="agy", model="gemini-4-hydrogen-medium", write=False))
        msg = str(ctx.exception)
        self.assertIn("gemini-4-neon-high", msg)
        self.assertIn("gpt-6.3-astra", msg)
        # Wrong effort for allowed model
        for bad_effort in ("medium", "xhigh"):
            with self.subTest(bad_effort=bad_effort), self.assertRaises(SystemExit) as ctx:
                delegate.run(make_run_args(self.work, self.brief, agent="gpt", model="gpt-6.3-astra",
                                           effort=bad_effort, write=False))
            self.assertIn("gpt-6.3-astra (effort=high)", str(ctx.exception))
        # Non-null effort for null-effort agy model
        with self.assertRaises(SystemExit) as ctx:
            delegate.run(make_run_args(self.work, self.brief, agent="agy", model="gemini-4-neon-high",
                                       effort="high", write=False))
        self.assertIn("gemini-4-neon-high", str(ctx.exception))
        # Wrong --effort with --level
        with self.assertRaises(SystemExit) as ctx:
            delegate.run(make_run_args(self.work, self.brief, level="easy", agent=None, model=None,
                                       effort="low", write=False))
        self.assertIn("gpt-6.3-astra", str(ctx.exception))
        # Allowed model + exact effort succeeds
        with mock.patch.object(delegate, "command", side_effect=fake_worker_cmd(w_ok)), redirect_stdout(io.StringIO()):
            self.assertEqual(
                delegate.run(make_run_args(self.work, self.brief, agent="agy", model="gemini-4-neon-high",
                                           effort=None, write=False)),
                0,
            )
        # --continue with disallowed model or wrong effort is refused
        for bad_meta in (
            {"agent": "agy", "model": "gemini-4-hydrogen-medium", "effort": None},
            {"agent": "gpt", "model": "gpt-6.3-astra", "effort": "low"},
        ):
            folder = self.runs / "old-run"
            folder.mkdir(exist_ok=True)
            meta = {"dir": str(self.work), "write": False, "session": "s1", "allow": [], "verify": []}
            meta.update(bad_meta)
            (folder / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
            with self.subTest(bad_meta=bad_meta), self.assertRaises(SystemExit) as ctx:
                delegate.run(make_run_args(self.work, self.brief, cont="old-run", agent=None, model=None, write=False))
            self.assertIn("gemini-4-neon-high", str(ctx.exception))
            self.assertIn("gpt-6.3-astra", str(ctx.exception))

    def test_invalid_or_unreadable_config_refuses_without_fallback(self):
        bad_configs = [
            "{not valid json",
            [],
            {},
            {"levels": {}},
            {"levels": {"easy": []}},
            {"levels": {"unknown": [["agy", "m", None]]}},
            {"levels": {"easy": [["agy", "m"]]}},
            {"levels": {"easy": [["bad", "m", None]]}},
            {"levels": {"easy": [["agy", "", None]]}},
            {"levels": {"easy": [["agy", "m", ""]]}},
            {"levels": {"easy": [["agy", "m", None]]}, "extra": 1},
            {"levels": {"easy": [["agy", "m", None]]}, "codex_homes": []},
            {"levels": {"easy": [["agy", "m", None]]}, "codex_homes": "~/.codex"},
        ]
        for bad in bad_configs:
            with self.subTest(bad=bad):
                self.write_config(bad)
                with self.assertRaisesRegex(SystemExit, "invalid"):
                    delegate.run(make_run_args(self.work, self.brief, level="easy", agent=None, model=None, write=False))
                with self.assertRaisesRegex(SystemExit, "invalid"):
                    delegate.check()
        # Unreadable config (directory instead of file)
        cfg = self.home / ".sai-vat" / "config.json"
        cfg.unlink()
        cfg.mkdir()
        with self.assertRaisesRegex(SystemExit, "invalid or unreadable"):
            delegate.run(make_run_args(self.work, self.brief, level="easy", agent=None, model=None, write=False))

    def test_sai_vat_dir_and_ancestors_refused_on_all_hosts(self):
        cfg_dir = self.home / ".sai-vat"
        sub = cfg_dir / "nested"
        sub.mkdir(parents=True)
        for bad_dir in (cfg_dir, sub, self.home, self.base, Path(self.home.anchor)):
            with self.subTest(bad_dir=bad_dir), self.assertRaisesRegex(SystemExit, "protected --dir"):
                delegate.run(make_run_args(bad_dir, self.brief, agent="agy", model="m", write=False))
        # Symlink/junction into ~/.sai-vat is also refused
        link = self.work / "link-cfg"
        if os.name == "nt":
            subprocess.run(["cmd", "/d", "/c", "mklink", "/J", str(link), str(cfg_dir)],
                           check=True, capture_output=True)
        else:
            link.symlink_to(cfg_dir, target_is_directory=True)
        with self.assertRaisesRegex(SystemExit, "protected --dir"):
            delegate.work_dir(link)
        # Sibling project folder is allowed
        self.assertEqual(delegate.work_dir(self.work), os.path.abspath(str(self.work)))


class CodexHomesAndLockTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name).resolve()
        self.home = self.base / "home"
        isolate_home_env(self, self.home)
        self.h1 = self.home / ".codex-nick2"
        self.h2 = self.home / ".codex-nick3"
        self.h1.mkdir(parents=True)
        self.h2.mkdir(parents=True)
        self.runs = self.base / "runs"
        self.runs.mkdir()
        self.work = self.base / "work"
        self.work.mkdir()
        self.brief = self.base / "brief.md"
        self.brief.write_text("do the task", encoding="utf-8")
        p = mock.patch.object(delegate, "RUNS", str(self.runs))
        p.start()
        self.addCleanup(p.stop)
        cfg = self.home / ".sai-vat" / "config.json"
        cfg.parent.mkdir(parents=True, exist_ok=True)
        cfg.write_text(json.dumps({
            "levels": {
                "hard": [["gpt", "gpt-6.3-astra", "high"], ["agy", "gemini-4-carbon-high", None]],
                "design": [["gpt", "gpt-6.3-astra", "high"]],
            },
            "codex_homes": ["~/.codex-nick2", "~/.codex-nick3"],
        }), encoding="utf-8")

    def test_check_shows_quota_per_home_and_does_not_mutate_env(self):
        seen_envs = []

        def fake_sh(cmd, timeout=40, env=None):
            if "login" in cmd:
                seen_envs.append((cmd, env.get("CODEX_HOME") if env else None))
                return 0, "logged in"
            return 1, "not installed"

        def fake_rpc(codex, method, params=None, timeout=25, env=None):
            h = env.get("CODEX_HOME") if env else None
            used = 95 if h == str(self.h1) else 20
            return {"rateLimits": {"primary": {"usedPercent": used, "windowDurationMins": 300}}}

        buf = io.StringIO()
        with mock.patch.object(delegate, "find_agy", return_value=None), \
             mock.patch.object(delegate, "find_codex", return_value=("/fake/codex", "0.180.0")), \
             mock.patch.object(delegate, "sh", side_effect=fake_sh), \
             mock.patch.object(delegate, "codex_rpc", side_effect=fake_rpc), \
             redirect_stdout(buf):
            rc = delegate.check()
        self.assertEqual(rc, 0)
        out = buf.getvalue()
        self.assertIn("gpt (.codex-nick2) 5h: 5% left", out)
        self.assertIn("gpt (.codex-nick3) 5h: 80% left", out)
        self.assertEqual([h for _, h in seen_envs], [str(self.h1), str(self.h2)])
        self.assertNotIn("CODEX_HOME", os.environ)

    def test_codex_homes_selects_first_with_enough_quota_saves_meta_and_reuses_on_continue(self):
        worker = (
            "import json, os\n"
            "print(json.dumps({'thread_id': 'th-1', 'type': 'item.completed', 'item': {'type': 'file_change'}}))\n"
            "print(json.dumps({'type': 'turn.completed', 'usage': {'input_tokens': 1, 'output_tokens': 1}}))\n"
            "open(os.environ['OUT_FILE'], 'w').write(os.environ.get('CODEX_HOME', ''))\n"
        )
        seen_homes = []

        def fake_cmd(a, prompt, root, rundir):
            marker = os.path.join(rundir, "seen_home.txt")
            code = (
                "import json, os, pathlib\n"
                f"pathlib.Path({marker!r}).write_text(os.environ.get('CODEX_HOME', ''), encoding='utf-8')\n"
                f"pathlib.Path({os.path.join(rundir, 'result.md')!r}).write_text('ok', encoding='utf-8')\n"
                "print(json.dumps({'thread_id': 'th-1', 'type': 'item.completed', 'item': {'type': 'cmd'}}))\n"
                "print(json.dumps({'type': 'turn.completed', 'usage': {'input_tokens': 1, 'output_tokens': 1}}))\n"
            )
            seen_homes.append(marker)
            return [sys.executable, "-c", code], None

        left = {"gpt": [(str(self.h1), 5.0), (str(self.h2), 70.0)], "agy": 80.0}
        buf = io.StringIO()
        with mock.patch.object(delegate, "find_agy", return_value="/fake/agy"), \
             mock.patch.object(delegate, "sh", return_value=(0, "gemini-4-carbon-high\tdesc")), \
             mock.patch.object(delegate, "quota", return_value=(left, ["ok"])), \
             mock.patch.object(delegate, "command", side_effect=fake_cmd), \
             redirect_stdout(buf):
            rc = delegate.run(make_run_args(self.work, self.brief, level="hard", agent=None, model=None, write=False))
        self.assertEqual(rc, 0)
        out = buf.getvalue()
        self.assertIn("SWITCH: gpt-6.3-astra (.codex-nick2) -> gpt-6.3-astra (.codex-nick3) (low quota)", out)
        self.assertEqual(Path(seen_homes[0]).read_text(encoding="utf-8"), str(self.h2))
        self.assertNotIn("CODEX_HOME", os.environ)
        done_line = next(l for l in out.splitlines() if l.startswith("DONE "))
        run_id = done_line.split()[1]
        meta = json.loads((self.runs / run_id / "meta.json").read_text(encoding="utf-8"))
        self.assertEqual(meta["codex_home"], str(self.h2))

        # --continue reuses stored codex_home without re-picking
        buf2 = io.StringIO()
        with mock.patch.object(delegate, "quota", side_effect=AssertionError("must not re-pick")), \
             mock.patch.object(delegate, "command", side_effect=fake_cmd), \
             redirect_stdout(buf2):
            rc2 = delegate.run(make_run_args(self.work, self.brief, cont=run_id, agent=None, model=None, write=False))
        self.assertEqual(rc2, 0)
        self.assertEqual(Path(seen_homes[1]).read_text(encoding="utf-8"), str(self.h2))

    def test_gpt_lock_held_marks_gpt_busy_and_uses_next_candidate_or_exits_3(self):
        held = delegate.try_lock_gpt()
        self.assertIsNotNone(held)
        try:
            left = {"gpt": [(str(self.h1), 80.0)], "agy": 80.0}
            w_ok = "import json; print(json.dumps({'conversation_id': 'c1', 'response': 'agy ok'}))"
            buf = io.StringIO()
            with mock.patch.object(delegate, "find_agy", return_value="/fake/agy"), \
                 mock.patch.object(delegate, "sh", return_value=(0, "gemini-4-carbon-high\tdesc")), \
                 mock.patch.object(delegate, "quota", return_value=(left, ["ok"])), \
                 mock.patch.object(delegate, "command", side_effect=fake_worker_cmd(w_ok)), \
                 redirect_stdout(buf):
                rc = delegate.run(make_run_args(self.work, self.brief, level="hard", agent=None, model=None, write=False))
            self.assertEqual(rc, 0)
            out = buf.getvalue()
            self.assertIn("SWITCH: gpt-6.3-astra -> gemini-4-carbon-high (gpt busy)", out)
            self.assertIn("gemini-4-carbon-high", out)

            # Design has only gpt -> exits 3 when gpt is busy
            buf2 = io.StringIO()
            with mock.patch.object(delegate, "find_agy", return_value=None), \
                 mock.patch.object(delegate, "quota", return_value=(left, ["ok"])), \
                 redirect_stdout(buf2), self.assertRaises(SystemExit) as ctx:
                delegate.run(make_run_args(self.work, self.brief, level="design", agent=None, model=None, write=False))
            self.assertEqual(ctx.exception.code, 3)
            self.assertIn("busy", buf2.getvalue().lower())
        finally:
            delegate.unlock_file(held)
        # Lock is available again after release
        reacq = delegate.try_lock_gpt()
        self.assertIsNotNone(reacq)
        delegate.unlock_file(reacq)

    def test_usage_limit_moves_to_next_home_then_next_model(self):
        seen, env_files = [], []

        def fake_cmd(a, prompt, root, rundir):
            idx = len(seen)
            seen.append((a.agent, a.model))
            env_file = os.path.join(rundir, "codex_home.txt")
            env_files.append(env_file)
            record = f"import os, pathlib; pathlib.Path({env_file!r}).write_text(os.environ.get('CODEX_HOME', ''), encoding='utf-8')\n"
            if idx < 2:
                code = record + (
                    "import json, sys\n"
                    "print(json.dumps({'type': 'turn.failed', 'error': {'message': \"You've hit your usage limit\"}}))\n"
                    "sys.exit(1)\n"
                )
            else:
                code = record + "import json; print(json.dumps({'conversation_id': 'c3', 'response': 'agy succeeded'}))"
            return [sys.executable, "-c", code], None

        left = {"gpt": [(str(self.h1), 80.0), (str(self.h2), 80.0)], "agy": 80.0}
        buf = io.StringIO()
        with mock.patch.object(delegate, "find_agy", return_value="/fake/agy"), \
             mock.patch.object(delegate, "sh", return_value=(0, "gemini-4-carbon-high\tdesc")), \
             mock.patch.object(delegate, "quota", return_value=(left, ["ok"])), \
             mock.patch.object(delegate, "command", side_effect=fake_cmd), \
             redirect_stdout(buf):
            rc = delegate.run(make_run_args(self.work, self.brief, level="hard", agent=None, model=None, write=False))
        self.assertEqual(rc, 0)
        self.assertEqual(seen, [("gpt", "gpt-6.3-astra"), ("gpt", "gpt-6.3-astra"), ("agy", "gemini-4-carbon-high")])
        self.assertEqual([Path(f).read_text(encoding="utf-8") for f in env_files], [str(self.h1), str(self.h2), ""])
        out = buf.getvalue()
        self.assertIn("FALLBACK: gpt-6.3-astra (.codex-nick2): usage limit -> gpt-6.3-astra (.codex-nick3)", out)
        self.assertIn("FALLBACK: gpt-6.3-astra (.codex-nick3): usage limit -> gemini-4-carbon-high", out)
        # Lock was released when switching to agy / finishing
        reacq = delegate.try_lock_gpt()
        self.assertIsNotNone(reacq)
        delegate.unlock_file(reacq)

    def test_usage_limit_does_not_fallback_if_files_changed(self):
        seen = []

        def fake_cmd(a, prompt, root, rundir):
            seen.append((a.agent, a.model))
            code = (
                "import json, pathlib, sys\n"
                "pathlib.Path('partial.txt').write_text('x\\n')\n"
                "print(json.dumps({'type': 'turn.failed', 'error': {'message': \"You've hit your usage limit\"}}))\n"
                "sys.exit(1)\n"
            )
            return [sys.executable, "-c", code], None

        left = {"gpt": [(str(self.h1), 80.0), (str(self.h2), 80.0)], "agy": 80.0}
        buf = io.StringIO()
        with mock.patch.object(delegate, "find_agy", return_value="/fake/agy"), \
             mock.patch.object(delegate, "sh", return_value=(0, "gemini-4-carbon-high\tdesc")), \
             mock.patch.object(delegate, "quota", return_value=(left, ["ok"])), \
             mock.patch.object(delegate, "command", side_effect=fake_cmd), \
             redirect_stdout(buf):
            rc = delegate.run(make_run_args(self.work, self.brief, level="hard", agent=None, model=None, write=True))
        self.assertEqual(rc, 1)
        self.assertEqual(len(seen), 1)
        self.assertNotIn("FALLBACK:", buf.getvalue())


class CodexDiscoveryVersionAndNewModelsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name).resolve()
        self.home = self.base / "home"
        isolate_home_env(self, self.home, {"LOCALAPPDATA": str(self.base / "Local")})
        self.runs = self.base / "runs"
        self.runs.mkdir()
        self.work = self.base / "work"
        self.work.mkdir()
        self.brief = self.base / "brief.md"
        self.brief.write_text("do the task", encoding="utf-8")
        p = mock.patch.object(delegate, "RUNS", str(self.runs))
        p.start()
        self.addCleanup(p.stop)

    def test_find_codex_ignores_vscode_and_desktop_and_prefers_npm_native_exe(self):
        # Put newer codex.exe in VS Code and Desktop locations; PATH has no codex -> must return (None, "")
        vsc = self.home / ".vscode/extensions/openai.chatgpt-9.9.9/bin/win32-x64/codex.exe"
        vsc.parent.mkdir(parents=True)
        vsc.write_bytes(b"fake")
        desk = self.base / "Local/OpenAI/Codex/bin/codex.exe"
        desk.parent.mkdir(parents=True)
        desk.write_bytes(b"fake")
        with mock.patch.object(delegate.shutil, "which", return_value=None), \
             mock.patch.object(delegate, "sh") as sh_mock:
            self.assertEqual(delegate.find_codex(), (None, ""))
            sh_mock.assert_not_called()

        # On Windows, npm .cmd shim prefers native codex.exe inside node_modules/@openai/codex...
        npm_dir = self.base / "npm"
        shim = npm_dir / "codex.cmd"
        shim.parent.mkdir(parents=True)
        shim.write_text("@echo off\n", encoding="utf-8")
        native = npm_dir / "node_modules/@openai/codex/vendor/x86_64-pc-windows-msvc/codex/codex.exe"
        native.parent.mkdir(parents=True)
        native.write_bytes(b"fake")
        with mock.patch.object(delegate.shutil, "which", return_value=str(shim)), \
             mock.patch.object(delegate, "sh", return_value=(0, "codex-cli 0.181.0")) as sh_mock:
            path, ver = delegate.find_codex()
        if os.name == "nt":
            self.assertEqual(Path(path), native)
        else:
            self.assertEqual(Path(path), shim)
        self.assertEqual(ver, "0.181.0")
        sh_mock.assert_called_once_with([path, "--version"])

        # Without native exe, falls back to shim on PATH
        native.unlink()
        with mock.patch.object(delegate.shutil, "which", return_value=str(shim)), \
             mock.patch.object(delegate, "sh", return_value=(0, "codex-cli 0.175.0")):
            path2, ver2 = delegate.find_codex()
        self.assertEqual(Path(path2), shim)
        self.assertEqual(ver2, "0.175.0")

    def test_old_codex_and_rejected_model_warnings(self):
        # check() warns when codex < 0.180.0 (warning only, exit 0)
        buf = io.StringIO()
        with mock.patch.object(delegate, "find_agy", return_value=None), \
             mock.patch.object(delegate, "find_codex", return_value=("/fake/codex", "0.179.9")), \
             mock.patch.object(delegate, "sh", return_value=(0, "logged in")), \
             mock.patch.object(delegate, "codex_rpc",
                               return_value={"rateLimits": {"primary": {"usedPercent": 10, "windowDurationMins": 300}}}), \
             redirect_stdout(buf):
            rc = delegate.check()
        self.assertEqual(rc, 0)
        self.assertIn("npm install -g @openai/codex@latest", buf.getvalue())

        # check() does NOT warn at >= 0.180.0
        buf_ok = io.StringIO()
        with mock.patch.object(delegate, "find_agy", return_value=None), \
             mock.patch.object(delegate, "find_codex", return_value=("/fake/codex", "0.180.0")), \
             mock.patch.object(delegate, "sh", return_value=(0, "logged in")), \
             mock.patch.object(delegate, "codex_rpc",
                               return_value={"rateLimits": {"primary": {"usedPercent": 10, "windowDurationMins": 300}}}), \
             redirect_stdout(buf_ok):
            rc_ok = delegate.check()
        self.assertEqual(rc_ok, 0)
        self.assertNotIn("npm install -g @openai/codex@latest", buf_ok.getvalue())

        # command() warns when codex is old, and run() warns when codex rejects a model
        buf_cmd = io.StringIO()
        with mock.patch.object(delegate, "find_codex", return_value=("/fake/codex", "0.170.0")), \
             redirect_stdout(buf_cmd):
            delegate.command(make_run_args(self.work, self.brief, agent="gpt", model="m1"), "p", str(self.work), str(self.runs))
        self.assertIn("npm install -g @openai/codex@latest", buf_cmd.getvalue())

        w_rej = "import json, sys; print(json.dumps({'type': 'turn.failed', 'error': {'message': 'model is not supported'}})); sys.exit(1)"
        buf_rej = io.StringIO()
        with mock.patch.object(delegate, "command", side_effect=fake_worker_cmd(w_rej)), redirect_stdout(buf_rej):
            rc_rej = delegate.run(make_run_args(self.work, self.brief, agent="gpt", model="bad-m", write=False))
        self.assertEqual(rc_rej, 1)
        self.assertIn("npm install -g @openai/codex@latest", buf_rej.getvalue())

    def test_check_new_models_silent_first_run_detects_new_and_ack(self):
        h1 = self.home / ".codex-a"
        h2 = self.home / ".codex-b"
        h1.mkdir()
        h2.mkdir()
        (h1 / "models_cache.json").write_text(json.dumps({"models": [{"slug": "gpt-6.3-astra"}]}), encoding="utf-8")
        (h2 / "models_cache.json").write_text(json.dumps({"models": [{"slug": "gpt-6-luna"}]}), encoding="utf-8")
        cfg_path = self.home / ".sai-vat" / "config.json"
        cfg_path.parent.mkdir(parents=True)
        cfg_text = json.dumps({
            "levels": {"easy": [["agy", "gemini-4-neon-high", None]]},
            "codex_homes": ["~/.codex-a", "~/.codex-b"],
        })
        cfg_path.write_text(cfg_text, encoding="utf-8")
        known_path = self.home / ".sai-vat" / "known-models.json"

        agy_list = ["gemini-4-neon-high\tdesc"]

        def fake_sh(cmd, timeout=40, env=None):
            if "models" in cmd:
                return 0, "\n".join(agy_list)
            return 0, "ok"

        # 1) First check: no known-models.json yet -> records silently, no NEW MODELS
        buf1 = io.StringIO()
        with mock.patch.object(delegate, "find_agy", return_value="/fake/agy"), \
             mock.patch.object(delegate, "quota", return_value=({"agy": 80}, ["agy: 80%"])), \
             mock.patch.object(delegate, "sh", side_effect=fake_sh), \
             redirect_stdout(buf1):
            self.assertEqual(delegate.check(), 0)
        self.assertNotIn("NEW MODELS:", buf1.getvalue())
        self.assertTrue(known_path.is_file())
        self.assertEqual(json.loads(known_path.read_text(encoding="utf-8")),
                         {"agy": ["gemini-4-neon-high"], "gpt": ["gpt-6-luna", "gpt-6.3-astra"]})
        self.assertEqual(cfg_path.read_text(encoding="utf-8"), cfg_text)

        # 2) New models appear in agy and second codex home -> printed as NEW MODELS
        agy_list.append("gemini-5-new\tdesc")
        (h2 / "models_cache.json").write_text(
            json.dumps({"models": [{"slug": "gpt-6-luna"}, {"slug": "gpt-7-new"}]}), encoding="utf-8")
        buf2 = io.StringIO()
        with mock.patch.object(delegate, "find_agy", return_value="/fake/agy"), \
             mock.patch.object(delegate, "quota", return_value=({"agy": 80}, ["agy: 80%"])), \
             mock.patch.object(delegate, "sh", side_effect=fake_sh), \
             redirect_stdout(buf2):
            self.assertEqual(delegate.check(), 0)
        out2 = buf2.getvalue()
        self.assertIn("NEW MODELS:", out2)
        self.assertIn("gemini-5-new", out2)
        self.assertIn("gpt-7-new", out2)
        self.assertIn("ask the user before using", out2)
        self.assertEqual(cfg_path.read_text(encoding="utf-8"), cfg_text)

        # 3) check --ack records current list; subsequent check has no NEW MODELS
        buf3 = io.StringIO()
        with mock.patch.object(delegate, "leave_caller_dir"), \
             mock.patch.object(delegate, "find_agy", return_value="/fake/agy"), \
             mock.patch.object(delegate, "quota", return_value=({"agy": 80}, ["agy: 80%"])), \
             mock.patch.object(delegate, "sh", side_effect=fake_sh), \
             redirect_stdout(buf3):
            self.assertEqual(delegate.main(["check", "--ack"]), 0)
        self.assertNotIn("NEW MODELS:", buf3.getvalue())
        self.assertEqual(cfg_path.read_text(encoding="utf-8"), cfg_text)

        buf4 = io.StringIO()
        with mock.patch.object(delegate, "find_agy", return_value="/fake/agy"), \
             mock.patch.object(delegate, "quota", return_value=({"agy": 80}, ["agy: 80%"])), \
             mock.patch.object(delegate, "sh", side_effect=fake_sh), \
             redirect_stdout(buf4):
            self.assertEqual(delegate.check(), 0)
        self.assertNotIn("NEW MODELS:", buf4.getvalue())
        self.assertEqual(cfg_path.read_text(encoding="utf-8"), cfg_text)


if __name__ == "__main__":
    unittest.main()
