"""Check that a valid narrow loan reads only its approved body layers."""
from pathlib import Path
import json
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from glock.bank import License, open_loaned_materials
from glock.dsp import write_wav
from glock.synth import SR


class GrantTest(unittest.TestCase):
    def test_valid_loan_has_only_the_requested_body(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "meta.json").write_text(
                json.dumps({"released_notes": [60, 64], "released_tails": []}),
                encoding="utf-8",
            )
            for midi, layer in [(60, 1), (64, 2)]:
                path = root / "body" / str(midi) / f"{layer}.wav"
                path.parent.mkdir(parents=True, exist_ok=True)
                write_wav(str(path), SR, [0.25, -0.25, 0.25, -0.25] * 8)
            material = open_loaned_materials(
                str(root), License("approved-practice", notes={60: [1]})
            )
            self.assertEqual(set(material.bodies), {(60, 1)})
            self.assertEqual(len(material.bodies[(60, 1)]), 32)
            self.assertEqual(material.tails, {})


if __name__ == "__main__":
    unittest.main()
