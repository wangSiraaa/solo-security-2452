"""保住旧导出：新授权子系统不改动既有导出字节（与早版工作树基线一致）。"""
from pathlib import Path
import json
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from glock import bank, exporter
from glock.dsp import write_wav
from glock.synth import SR

GOLDEN = Path(__file__).resolve().parent / "export_golden.json"


def _build_one_key_bank(root: Path) -> None:
    """复刻早版工作树里的一键两层母库（确定性、自足）。"""
    (root / "body" / "60").mkdir(parents=True, exist_ok=True)
    (root / "tail").mkdir(parents=True, exist_ok=True)
    meta = {
        "kind": "factory_bank", "sr": SR, "midi_lo": 55, "midi_hi": 84,
        "layers": [32, 64, 96, 127],
        "layer_ranges": [[1, 42], [34, 74], [66, 106], [98, 127]],
        "zones": {}, "released_notes": [60], "released_tails": [],
        "notes": {"60": {"name": "C4", "base_hz": 261.63, "cents": 0.0,
                         "zone": "low", "retained": False}},
    }
    for layer in (0, 1):
        write_wav(str(root / "body" / "60" / f"{layer}.wav"), SR,
                  [0.1 * (layer + 1) * ((-1) ** i) for i in range(128)])
    (root / "meta.json").write_text(json.dumps(meta), encoding="utf-8")


class OldExportRegressionTest(unittest.TestCase):
    def test_old_export_matches_early_worktree_golden(self):
        golden = json.loads(GOLDEN.read_text(encoding="utf-8"))
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            _build_one_key_bank(root)
            lic = bank.License.from_dict(golden["license"])
            material = bank.open_loaned_materials(str(root), lic)
            manifest = exporter.export_route_a(material, str(root / "out"))
        self.assertEqual(manifest["hashes"], golden["hashes"])


if __name__ == "__main__":
    unittest.main()
