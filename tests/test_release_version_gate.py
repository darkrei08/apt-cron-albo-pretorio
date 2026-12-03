import json
import unittest
from pathlib import Path


class ReleaseVersionGateTest(unittest.TestCase):
    ROOT = Path(__file__).resolve().parents[1]

    def test_version_matches_release_gate(self):
        version = (self.ROOT / "VERSION").read_text(encoding="utf-8").strip()
        gate = json.loads(
            (self.ROOT / "docs/validation/release-gate.json").read_text(
                encoding="utf-8"
            )
        )

        self.assertRegex(version, r"^\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?$")
        self.assertEqual(gate["version"], version)

    def test_release_gate_remains_hold_until_all_parts_pass(self):
        gate = json.loads(
            (self.ROOT / "docs/validation/release-gate.json").read_text(
                encoding="utf-8"
            )
        )

        parts = gate["parts"]
        self.assertEqual(sorted(parts), ["1", "2", "3", "4", "5"])
        if any(status != "PASS" for status in parts.values()):
            self.assertEqual(gate["status"], "HOLD")
            self.assertFalse(gate["go"])


if __name__ == "__main__":
    unittest.main()
