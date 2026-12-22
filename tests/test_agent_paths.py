"""Тесты хука .claude/hooks/agent_paths.py: агенты job-daily пишут только в letters/ и digest/.
Запуск: python3 -m unittest tests.test_agent_paths"""
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
HOOK = ROOT / ".claude" / "hooks" / "agent_paths.py"


class TestAgentPaths(unittest.TestCase):
    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp(prefix="hook-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        for name in ("letters", "digest", "scripts"):
            (self.tmp / name).mkdir()

    def code(self, path, agent="letter-writer", **extra):
        data = {"tool_name": "Write", "tool_input": {"file_path": path}, "cwd": str(self.tmp), **extra}
        if agent:
            data["agent_type"] = agent
        res = subprocess.run([sys.executable, str(HOOK)], input=json.dumps(data), text=True, capture_output=True,
                             env={**os.environ, "CLAUDE_PROJECT_DIR": str(self.tmp)})
        self.assertEqual(bool(res.stderr), res.returncode == 2, res.stderr)
        return res.returncode

    def test_allowed(self):
        for path in ("letters/2026-12-14/hh-1.txt", str(self.tmp / "digest" / "2026-12-14-parts" / "part-01.json")):
            self.assertEqual(self.code(path), 0, path)

    def test_denied(self):
        os.symlink(self.tmp / "scripts", self.tmp / "letters" / "out")
        for path in ("scripts/web.py", "profile/rules.md", ".claude/settings.json", "letters/../scripts/web.py", "/tmp/x",
                     "letters/out/web.py", "letters-2/x.txt", "letters", ""):
            self.assertEqual(self.code(path), 2, path)
        self.assertEqual(self.code("scripts/web.py", agent="vacancy-scorer"), 2)

    def test_others_free(self):
        self.assertEqual(self.code("scripts/web.py", agent=""), 0)
        self.assertEqual(self.code("scripts/web.py", agent="general-purpose"), 0)

    def test_connected(self):
        cfg = json.loads((ROOT / ".claude" / "settings.json").read_text(encoding="utf-8"))
        hook = cfg["hooks"]["PreToolUse"][0]
        self.assertIn("agent_paths.py", hook["hooks"][0]["command"])
        self.assertTrue({"Write", "Edit"} <= set(hook["matcher"].split("|")))
        self.assertIn("Read(./state/secrets.json)", cfg["permissions"]["deny"])


if __name__ == "__main__":
    unittest.main()
