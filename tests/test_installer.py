import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
INSTALL_PS1 = REPO_ROOT / "install.ps1"
UNINSTALL_PS1 = REPO_ROOT / "uninstall.ps1"


def run_ps(script, args, env=None):
    cmd = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)] + list(args)
    return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", env=env)


@unittest.skipUnless(os.name == "nt", "Windows PowerShell installer tests")
class InstallerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)

    def test_install_all_three_targets_and_uninstall_nopopup(self):
        (self.home / ".claude").mkdir()
        (self.home / ".codex").mkdir()
        (self.home / ".gemini" / "config").mkdir(parents=True)

        p = run_ps(INSTALL_PS1, ["-HomeDir", str(self.home), "-NoPopup"])
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)

        for rel in (
            ".claude/skills/sai-vat",
            ".codex/skills/sai-vat",
            ".gemini/config/skills/sai-vat",
        ):
            dest = self.home / rel
            self.assertTrue((dest / "SKILL.md").is_file(), rel)
            self.assertTrue((dest / "scripts" / "delegate.py").is_file(), rel)

        self.assertFalse((self.home / "Startup").exists())
        receipt = json.loads((self.home / ".sai-vat-install.json").read_text(encoding="utf-8-sig"))
        for key in ("claude", "codex", "agy"):
            self.assertIsNotNone(receipt[key], key)
        self.assertIsNone(receipt["popup"])

        u = run_ps(UNINSTALL_PS1, ["-HomeDir", str(self.home)])
        self.assertEqual(u.returncode, 0, u.stdout + u.stderr)
        self.assertFalse((self.home / ".sai-vat-install.json").exists())
        for rel in (
            ".claude/skills/sai-vat",
            ".codex/skills/sai-vat",
            ".gemini/config/skills/sai-vat",
        ):
            self.assertFalse((self.home / rel).exists(), rel)

    def test_yes_replaces_existing_skill_with_single_backup_and_restores(self):
        dest = self.home / ".gemini" / "config" / "skills" / "sai-vat"
        dest.mkdir(parents=True)
        (dest / "SKILL.md").write_text("old custom skill\n", encoding="utf-8")

        p1 = run_ps(INSTALL_PS1, ["-HomeDir", str(self.home), "-NoPopup", "-Yes"])
        self.assertEqual(p1.returncode, 0, p1.stdout + p1.stderr)
        backup = self.home / ".gemini" / "config" / "sai-vat.before-install"
        self.assertEqual((backup / "SKILL.md").read_text(encoding="utf-8"), "old custom skill\n")
        self.assertNotEqual((dest / "SKILL.md").read_text(encoding="utf-8"), "old custom skill\n")

        # Second -Yes install updates without clobbering the original backup
        p2 = run_ps(INSTALL_PS1, ["-HomeDir", str(self.home), "-NoPopup", "-Yes"])
        self.assertEqual(p2.returncode, 0, p2.stdout + p2.stderr)
        self.assertEqual((backup / "SKILL.md").read_text(encoding="utf-8"), "old custom skill\n")

        u = run_ps(UNINSTALL_PS1, ["-HomeDir", str(self.home)])
        self.assertEqual(u.returncode, 0, u.stdout + u.stderr)
        self.assertFalse(backup.exists())
        self.assertEqual((dest / "SKILL.md").read_text(encoding="utf-8"), "old custom skill\n")
        self.assertFalse((self.home / ".sai-vat-install.json").exists())

    def test_uninstall_keeps_modified_skill(self):
        (self.home / ".gemini" / "config").mkdir(parents=True)
        p = run_ps(INSTALL_PS1, ["-HomeDir", str(self.home), "-NoPopup"])
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)

        doc = self.home / ".gemini" / "config" / "skills" / "sai-vat" / "SKILL.md"
        doc.write_text("user edited\n", encoding="utf-8")

        u = run_ps(UNINSTALL_PS1, ["-HomeDir", str(self.home)])
        self.assertEqual(u.returncode, 0, u.stdout + u.stderr)
        self.assertEqual(doc.read_text(encoding="utf-8"), "user edited\n")
        self.assertTrue((self.home / ".sai-vat-install.json").exists())

    def test_missing_popup_requirements_warns_by_default_and_fails_with_popup_switch(self):
        (self.home / ".gemini" / "config").mkdir(parents=True)
        sys_root = os.environ.get("SystemRoot", r"C:\Windows")
        env = os.environ.copy()
        env["PATH"] = os.pathsep.join([
            os.path.join(sys_root, "System32"),
            os.path.join(sys_root, "System32", "WindowsPowerShell", "v1.0"),
        ])

        p_default = run_ps(INSTALL_PS1, ["-HomeDir", str(self.home), "-Yes"], env=env)
        self.assertEqual(p_default.returncode, 0, p_default.stdout + p_default.stderr)
        self.assertIn("Popup requires", p_default.stdout + p_default.stderr)
        self.assertTrue((self.home / ".gemini" / "config" / "skills" / "sai-vat" / "SKILL.md").is_file())
        self.assertFalse((self.home / "Startup").exists())

        p_explicit = run_ps(INSTALL_PS1, ["-HomeDir", str(self.home), "-Yes", "-Popup"], env=env)
        self.assertNotEqual(p_explicit.returncode, 0)
        self.assertIn("Popup requires", p_explicit.stdout + p_explicit.stderr)


if __name__ == "__main__":
    unittest.main()
