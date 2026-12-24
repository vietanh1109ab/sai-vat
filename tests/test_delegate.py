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
        env = mock.patch.dict(os.environ, {
            "HOME": str(self.home), "USERPROFILE": str(self.home),
            "LOCALAPPDATA": str(self.home / "Local"), "APPDATA": str(self.base / "Roaming"),
        })
        env.start()
        self.addCleanup(env.stop)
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


class FallbackAndSelectionTests(unittest.TestCase):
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
        p = subprocess.run(
            [sys.executable, "-B", str(SCRIPTS_DIR / "delegate.py"), "run", "--main", "agy", "--dir", str(self.work)],
            input="brief", text=True, capture_output=True, env=env,
        )
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("SAI_VAT_WORKER", p.stderr)


if __name__ == "__main__":
    unittest.main()
