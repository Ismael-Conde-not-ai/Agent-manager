"""Phase 7 step 6: the deployment kit stays in step with the code (P9)."""

import re
import unittest
from pathlib import Path

from core.limits import NUMERIC_SETTINGS

ROOT = Path(__file__).resolve().parent.parent
CODE_DIRS = ("api", "core", "agents", "integrations", "knowledge", "memory")
SETTING = re.compile(r"""["']((?:AGENT|GEMINI)_[A-Z_]+)["']""")


def settings_read_by_the_code():
    names = set()
    for folder in CODE_DIRS:
        for path in (ROOT / folder).rglob("*.py"):
            names |= set(SETTING.findall(path.read_text(encoding="utf-8")))
    return names


def env_example():
    """name -> value for each line NAME=value, commented out or not."""
    entries = {}
    for line in (ROOT / ".env.example").read_text(encoding="utf-8").splitlines():
        match = re.fullmatch(r"#?\s*([A-Z][A-Z0-9_]+)=(.*)", line.strip())
        if match:
            entries[match.group(1)] = match.group(2).strip()
    return entries


class TestEnvExample(unittest.TestCase):

    def test_lists_every_setting_the_code_reads(self):
        missing = settings_read_by_the_code() - set(env_example())
        self.assertEqual(missing, set())

    def test_numeric_defaults_match_the_code(self):
        entries = env_example()
        for name, (default, _) in NUMERIC_SETTINGS.items():
            with self.subTest(name=name):
                self.assertEqual(float(entries[name]), float(default))

    def test_holds_no_secret_values(self):
        entries = env_example()
        self.assertEqual(entries["GEMINI_API_KEY"], "")
        self.assertEqual(entries["AGENT_API_KEY"], "")


class TestReadme(unittest.TestCase):

    def test_documents_the_runbook(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        for words in (
            "pip install -r requirements.txt",
            "uvicorn api.server:app",
            "/system/health",
            "/system/status",
            "/system/logs",
            "AGENT_SMOKE_REAL=1",
            "pip_audit",
            ".env.example",
            "data/",
        ):
            with self.subTest(words=words):
                self.assertIn(words, readme)


if __name__ == "__main__":
    unittest.main()
