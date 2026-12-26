import ast
import hashlib
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
INSTALL_PS1 = REPO_ROOT / "install.ps1"
UNINSTALL_PS1 = REPO_ROOT / "uninstall.ps1"


def clean_env(home, extra_path=()):
    sys_root = os.environ.get("SystemRoot", r"C:\Windows")
    env = os.environ.copy()
    env["HOME"] = str(home)
    env["USERPROFILE"] = str(home)
    env["PATH"] = os.pathsep.join(
        list(extra_path) + [
            os.path.join(sys_root, "System32"),
            os.path.join(sys_root, "System32", "WindowsPowerShell", "v1.0"),
        ]
    )
    return env


def run_ps(script, args, env=None):
    cmd = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)] + list(args)
    return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", env=env)


@unittest.skipUnless(os.name == "nt", "Windows PowerShell installer tests")
class InstallerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.env = clean_env(self.home)

    def test_install_all_three_targets_and_uninstall_nopopup(self):
        (self.home / ".claude").mkdir()
        (self.home / ".codex").mkdir()
        (self.home / ".gemini" / "config").mkdir(parents=True)

        p = run_ps(INSTALL_PS1, ["-HomeDir", str(self.home), "-NoPopup"], env=self.env)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertFalse((self.home / ".sai-vat" / "config.json").exists())

        for rel in (
            ".claude/skills/sai-vat",
            ".codex/skills/sai-vat",
            ".gemini/config/skills/sai-vat",
        ):
            dest = self.home / rel
            self.assertTrue((dest / "SKILL.md").is_file(), rel)
            doc = (dest / "SKILL.md").read_text(encoding="utf-8")
            self.assertNotIn("{{DELEGATE_PY}}", doc)
            self.assertIn((dest.resolve() / "scripts" / "delegate.py").as_posix(), doc)
            self.assertTrue((dest / "scripts" / "delegate.py").is_file(), rel)

        self.assertFalse((self.home / "Startup").exists())
        receipt = json.loads((self.home / ".sai-vat-install.json").read_text(encoding="utf-8-sig"))
        for key in ("claude", "codex", "agy"):
            self.assertIsNotNone(receipt[key], key)
        self.assertIsNone(receipt["popup"])
        rule = self.home / ".codex/rules/sai-vat.rules"
        data = rule.read_bytes()
        self.assertEqual(receipt["codexRule"]["hash"], hashlib.sha256(data).hexdigest().upper())
        self.assertIn("outside the Codex sandbox", p.stdout)
        script = self.home / ".codex/skills/sai-vat/scripts/delegate.py"
        call = ast.parse(data.decode("utf-8"), mode="eval").body  # Also rejects a BOM.
        self.assertEqual(call.func.id, "prefix_rule")
        self.assertEqual(call.args, [])
        self.assertEqual({k.arg: ast.literal_eval(k.value) for k in call.keywords}, {
            "pattern": ["python", [script.as_posix(), str(script)]], "decision": "allow"})

        u = run_ps(UNINSTALL_PS1, ["-HomeDir", str(self.home)], env=self.env)
        self.assertEqual(u.returncode, 0, u.stdout + u.stderr)
        self.assertFalse((self.home / ".sai-vat-install.json").exists())
        self.assertFalse(rule.parent.exists())
        for rel in (
            ".claude/skills/sai-vat",
            ".codex/skills/sai-vat",
            ".gemini/config/skills/sai-vat",
        ):
            self.assertFalse((self.home / rel).exists(), rel)

    def test_no_codex_rule(self):
        (self.home / ".codex").mkdir()
        p = run_ps(INSTALL_PS1, ["-HomeDir", str(self.home), "-NoPopup", "-NoCodexRule"], env=self.env)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertTrue((self.home / ".codex/skills/sai-vat/scripts/delegate.py").is_file())
        self.assertFalse((self.home / ".codex/rules").exists())
        self.assertNotIn("outside the Codex sandbox", p.stdout)

    def test_foreign_and_edited_rules_survive_reinstall_and_uninstall(self):
        for foreign in (True, False):
            with self.subTest(foreign=foreign):
                home = self.home / ("foreign" if foreign else "edited")
                rule = home / ".codex/rules/sai-vat.rules"
                rule.parent.mkdir(parents=True)
                args = ["-HomeDir", str(home), "-NoPopup", "-Yes"]
                if not foreign:
                    p = run_ps(INSTALL_PS1, args, env=self.env)
                    self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
                    self.assertTrue(rule.is_file())
                rule.write_bytes(b"# custom rule\n")
                p = run_ps(INSTALL_PS1, args, env=self.env)
                self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
                self.assertEqual(rule.read_bytes(), b"# custom rule\n")
                u = run_ps(UNINSTALL_PS1, ["-HomeDir", str(home)], env=self.env)
                self.assertEqual(u.returncode, 0, u.stdout + u.stderr)
                self.assertEqual(rule.read_bytes(), b"# custom rule\n")

    def test_yes_replaces_existing_skill_with_single_backup_and_restores(self):
        dest = self.home / ".gemini" / "config" / "skills" / "sai-vat"
        dest.mkdir(parents=True)
        (dest / "SKILL.md").write_text("old custom skill\n", encoding="utf-8")

        p1 = run_ps(INSTALL_PS1, ["-HomeDir", str(self.home), "-NoPopup", "-Yes"], env=self.env)
        self.assertEqual(p1.returncode, 0, p1.stdout + p1.stderr)
        self.assertFalse((self.home / ".codex").exists())
        backup = self.home / ".gemini" / "config" / "sai-vat.before-install"
        self.assertEqual((backup / "SKILL.md").read_text(encoding="utf-8"), "old custom skill\n")
        self.assertNotEqual((dest / "SKILL.md").read_text(encoding="utf-8"), "old custom skill\n")

        # Second -Yes install updates without clobbering the original backup
        p2 = run_ps(INSTALL_PS1, ["-HomeDir", str(self.home), "-NoPopup", "-Yes"], env=self.env)
        self.assertEqual(p2.returncode, 0, p2.stdout + p2.stderr)
        self.assertEqual((backup / "SKILL.md").read_text(encoding="utf-8"), "old custom skill\n")

        u = run_ps(UNINSTALL_PS1, ["-HomeDir", str(self.home)], env=self.env)
        self.assertEqual(u.returncode, 0, u.stdout + u.stderr)
        self.assertFalse(backup.exists())
        self.assertEqual((dest / "SKILL.md").read_text(encoding="utf-8"), "old custom skill\n")
        self.assertFalse((self.home / ".sai-vat-install.json").exists())

    def test_uninstall_keeps_modified_skill(self):
        (self.home / ".gemini" / "config").mkdir(parents=True)
        p = run_ps(INSTALL_PS1, ["-HomeDir", str(self.home), "-NoPopup"], env=self.env)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)

        doc = self.home / ".gemini" / "config" / "skills" / "sai-vat" / "SKILL.md"
        doc.write_text("user edited\n", encoding="utf-8")

        u = run_ps(UNINSTALL_PS1, ["-HomeDir", str(self.home)], env=self.env)
        self.assertEqual(u.returncode, 0, u.stdout + u.stderr)
        self.assertEqual(doc.read_text(encoding="utf-8"), "user edited\n")
        self.assertTrue((self.home / ".sai-vat-install.json").exists())

    def test_missing_popup_requirements_warns_by_default_and_fails_with_popup_switch(self):
        (self.home / ".gemini" / "config").mkdir(parents=True)
        p_default = run_ps(INSTALL_PS1, ["-HomeDir", str(self.home), "-Yes"], env=self.env)
        self.assertEqual(p_default.returncode, 0, p_default.stdout + p_default.stderr)
        self.assertIn("Popup requires", p_default.stdout + p_default.stderr)
        self.assertTrue((self.home / ".gemini" / "config" / "skills" / "sai-vat" / "SKILL.md").is_file())
        self.assertFalse((self.home / "Startup").exists())

        p_explicit = run_ps(INSTALL_PS1, ["-HomeDir", str(self.home), "-Yes", "-Popup"], env=self.env)
        self.assertNotEqual(p_explicit.returncode, 0)
        self.assertIn("Popup requires", p_explicit.stdout + p_explicit.stderr)

    def test_old_codex_version_warning_only(self):
        (self.home / ".codex").mkdir()
        bin_dir = self.home / "fake-bin"
        bin_dir.mkdir()
        shim = bin_dir / "codex.cmd"

        shim.write_text("@echo codex-cli 0.179.0\n", encoding="utf-8")
        p_old = run_ps(INSTALL_PS1, ["-HomeDir", str(self.home), "-NoPopup", "-Yes"],
                       env=clean_env(self.home, extra_path=[str(bin_dir)]))
        self.assertEqual(p_old.returncode, 0, p_old.stdout + p_old.stderr)
        self.assertIn("npm install -g @openai/codex@latest", p_old.stdout + p_old.stderr)
        self.assertFalse((self.home / ".sai-vat" / "config.json").exists())

        shim.write_text("@echo codex-cli 0.180.0\n", encoding="utf-8")
        p_new = run_ps(INSTALL_PS1, ["-HomeDir", str(self.home), "-NoPopup", "-Yes"],
                       env=clean_env(self.home, extra_path=[str(bin_dir)]))
        self.assertEqual(p_new.returncode, 0, p_new.stdout + p_new.stderr)
        self.assertNotIn("npm install -g @openai/codex@latest", p_new.stdout + p_new.stderr)


if __name__ == "__main__":
    unittest.main()
