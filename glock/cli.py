"""命令行入口（演示/手工操作用；自动化验证走 tests/）。

子命令：
  build-bank   渲染工厂母库
  make-license 生成一份外借授权 JSON
  export       按授权导出路线 A / B（或两者）
  workbench    对两根琴条录音做调律判断并合成伴奏
  reader       普通 WAV 读器对比报告
  retune       对 B 路片段做限域移频
  delegation   演示一次代签委托：签署 → 撤层影响账 → 回查
"""
from __future__ import annotations

import argparse
import json
import os

from . import bank, exporter, reader, synth, workbench
from .dsp import read_wav, write_wav
from .tuning import Temperament


def _write_json(obj, path):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2, sort_keys=True)


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="glock")
    sub = p.add_subparsers(dest="cmd", required=True)

    b = sub.add_parser("build-bank")
    b.add_argument("root")
    b.add_argument("--variant", default="A")
    b.add_argument("--retained", default="", help="逗号分隔的保留音 MIDI")

    ml = sub.add_parser("make-license")
    ml.add_argument("path")
    ml.add_argument("--notes", required=True,
                    help="midi:层 列表，如 60:0,1,2;62:0,1,2,3")
    ml.add_argument("--tails", default="")
    ml.add_argument("--max-shift", type=float, default=50.0)

    e = sub.add_parser("export")
    e.add_argument("bank_root")
    e.add_argument("license_json")
    e.add_argument("out_dir")
    e.add_argument("--route", choices=["A", "B", "both"], default="both")

    w = sub.add_parser("workbench")
    w.add_argument("wav_a")
    w.add_argument("wav_b")
    w.add_argument("temperament_json")
    w.add_argument("chords_json", help='[{"root":60,"shape":"maj"}, ...]')
    w.add_argument("out_dir")

    r = sub.add_parser("reader")
    r.add_argument("wav_a")
    r.add_argument("wav_b")

    rt = sub.add_parser("retune")
    rt.add_argument("in_wav")
    rt.add_argument("out_wav")
    rt.add_argument("cents", type=float)
    rt.add_argument("--max-shift", type=float, default=50.0)

    dg = sub.add_parser("delegation", help="演示代签委托的签署/撤层/回查")
    dg.add_argument("bank_root")
    dg.add_argument("license_json")
    dg.add_argument("export_dir", help="已导出的路线 A 目录（用作实际交付）")
    dg.add_argument("--holder", default="training_hall")
    dg.add_argument("--delegate", default="lin")
    dg.add_argument("--representee", default="course_lead")
    dg.add_argument("--lesson", default="lesson_2")
    dg.add_argument("--note", type=int, default=60)
    dg.add_argument("--layer", type=int, default=0)
    dg.add_argument("--revoke-layer", type=int, default=None,
                    help="撤掉的力度层（默认演示撤回同层）")

    args = p.parse_args(argv)

    if args.cmd == "build-bank":
        retained = [int(x) for x in args.retained.split(",") if x]
        bank.build_factory_bank(args.root, variant_tag=args.variant,
                                retained_notes=retained)
        print("factory bank written:", args.root)
        return 0

    if args.cmd == "make-license":
        notes = {}
        for item in args.notes.split(";"):
            if not item:
                continue
            midi, layers = item.split(":")
            notes[int(midi)] = [int(x) for x in layers.split(",")]
        tails = {int(x) for x in args.tails.split(",") if x}
        lic = bank.License(name=os.path.basename(args.path), notes=notes,
                           tails=tails, max_cents_shift=args.max_shift)
        lic.save(args.path)
        print("license written:", args.path)
        return 0

    if args.cmd == "export":
        lic = bank.License.load(args.license_json)
        mat = bank.open_loaned_materials(args.bank_root, lic)
        if args.route == "A":
            exporter.export_route_a(mat, args.out_dir)
        elif args.route == "B":
            exporter.export_route_b(mat, args.out_dir)
        else:
            exporter.export_both(mat, args.out_dir)
        print("export written:", args.out_dir)
        return 0

    if args.cmd == "workbench":
        with open(args.temperament_json, encoding="utf-8") as f:
            temp_spec = json.load(f)
        with open(args.chords_json, encoding="utf-8") as f:
            chord_specs = json.load(f)
        os.makedirs(args.out_dir, exist_ok=True)
        report = workbench.run_workbench(args.wav_a, args.wav_b, temp_spec,
                                         chord_specs)
        _write_json(report, os.path.join(args.out_dir, "report.json"))
        from .analysis import analyze_bar
        from .tuning import load_temperament
        a = analyze_bar(args.wav_a, "bar_A")
        b = analyze_bar(args.wav_b, "bar_B")
        temp = load_temperament(temp_spec)
        for i, spec in enumerate(chord_specs):
            v = workbench.judge_chord(a, b, spec["root"], spec["shape"], temp)
            workbench.render_accompaniment(
                a, b, v, temp,
                os.path.join(args.out_dir, f"accomp_{i}.wav"))
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "reader":
        print(json.dumps(reader.reader_report(args.wav_a, args.wav_b),
                         ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "retune":
        sr, data = read_wav(args.in_wav)
        shifted = exporter.retune_segment(data, args.cents, args.max_shift)
        write_wav(args.out_wav, sr, shifted)
        print("retuned:", args.out_wav)
        return 0

    if args.cmd == "delegation":
        from . import delegation
        lic = bank.License.load(args.license_json)
        meta = bank.load_bank_meta(args.bank_root)
        cat = delegation.MaterialCatalog.from_meta(meta, lic)
        post = delegation.AuthorizationPost(lic, cat, args.holder)
        with open(os.path.join(args.export_dir, "manifest.json"),
                  encoding="utf-8") as f:
            manifest = json.load(f)
        post.ingest_export(manifest, export_dir=args.export_dir)
        post.register_delegation(delegation.Delegation(
            delegation_id="demo", principal=args.holder,
            delegate=args.delegate,
            representees=frozenset({args.representee}),
            lessons=frozenset({args.lesson})))
        post.set_duty(args.delegate, "guest_lecturer")
        entry = delegation.LessonAuthorEntry(post, args.delegate)
        entry.set_policy(args.lesson, allowed_changes={"retune", "rearrange"})
        arr = entry.submit(delegation_id="demo", lesson_id=args.lesson,
                           representee=args.representee, change="retune",
                           notes=[args.note],
                           layers={args.note: [args.layer]})
        rev = args.layer if args.revoke_layer is None else args.revoke_layer
        audit = post.withdraw_layer(args.note, rev)
        recheck = entry.recheck(arr, export_dir=args.export_dir)
        print(json.dumps({
            "arrangement": str(arr),
            "delivered_attestation": arr.delivered and
            arr.delivered.get("attestation"),
            "withdrawal_audit": audit,
            "recheck": recheck,
        }, ensure_ascii=False, indent=2, sort_keys=True))
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
