"""An approved layer withdrawal removes its adjacent transition files."""
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from glock.bank import License, LoanedMaterial
from glock.exporter import export_route_a
from glock.synth import SR


class TransitionTest(unittest.TestCase):
    def test_withdrawn_layer_removes_adjacent_transitions(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            original = License("lesson-window", notes={60: [0, 1, 2], 64: [0, 1]})
            trimmed = original.without_layer(60, 1)

            def export(license, name):
                approved = {
                    (midi, layer): [0.04 * (layer + 1), -0.07] * 16
                    for midi, layers in license.notes.items()
                    for layer in layers
                }
                return export_route_a(
                    LoanedMaterial({}, license, approved, {}, SR), str(root / name)
                )

            before = export(original, "before")
            after = export(trimmed, "after")
            self.assertEqual(
                before["notes"]["60"]["layers"].keys(), {"0", "1", "2"}
            )
            self.assertEqual(len(before["notes"]["60"]["bridges"]), 2)
            self.assertEqual(after["notes"]["60"]["layers"].keys(), {"0", "2"})
            self.assertEqual(after["notes"]["60"]["bridges"], [])
            self.assertEqual(before["notes"]["64"], after["notes"]["64"])
            self.assertNotIn("samples/60/bridge_0_1.wav", after["hashes"])
            self.assertFalse((root / "after/samples/60/bridge_0_1.wav").exists())


if __name__ == "__main__":
    unittest.main()
