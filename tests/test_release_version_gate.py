import json
import unittest
from pathlib import Path


class ReleaseVersionGateTest(unittest.TestCase):
    ROOT = Path(__file__).resolve().parents[1]

    def read(self, relative):
        return (self.ROOT / relative).read_text(encoding="utf-8")

    def test_version_and_gate_are_aligned(self):
        self.assertEqual(self.read("VERSION").strip(), "1.0.0")
        gate = json.loads(self.read("docs/validation/release-gate.json"))
        self.assertEqual(gate["version"], "1.0.0")
        self.assertEqual(gate["status"], "HOLD")
        self.assertFalse(gate["go"])
        for part in ("1", "2"):
            self.assertEqual(gate["parts"][part], "PASS")
        for part in ("3", "4", "5"):
            self.assertEqual(gate["parts"][part], "BLOCKED")
        self.assertIn("current live validation", " ".join(gate["notes"]))
        self.assertIn("observed manual production run", " ".join(gate["notes"]))
        self.assertIn("rollback rehearsal", " ".join(gate["notes"]))

    def test_ci_cd_release_steps_match_known_state(self):
        text = self.read("docs/ci-cd.md")
        self.assertIn("Version: `1.0.0`", text)
        self.assertNotIn("Keep PR #36 open and mergeable", text)
        self.assertIn("PR #36 is closed", text)


if __name__ == "__main__":
    unittest.main()
