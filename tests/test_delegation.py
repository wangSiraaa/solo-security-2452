"""音色授权岗：代签范围、依赖账、撤层可核依据、提交逐次确认、回查口。"""
from __future__ import annotations

import json
import os
import tempfile
import unittest

from glock import bank, delegation, exporter
from glock.dsp import write_wav
from glock.synth import SR


# ---- 一个足够小、可快速渲染的母库 -------------------------------------

RELEASED = [60, 62, 64]
LICENSED = {60: [0, 1, 2], 62: [0, 1], 64: [0]}


def _tone(layer: int, i: int) -> float:
    return 0.05 * (layer + 1) * (1.0 if (i + layer) % 2 else -1.0)


def build_small_bank(root: str) -> dict:
    os.makedirs(os.path.join(root, "body"), exist_ok=True)
    os.makedirs(os.path.join(root, "tail"), exist_ok=True)
    meta = {
        "kind": "factory_bank", "sr": SR, "midi_lo": 55, "midi_hi": 84,
        "layers": [32, 64, 96, 127],
        "layer_ranges": [[1, 42], [34, 74], [66, 106], [98, 127]],
        "zones": {}, "released_notes": list(RELEASED), "released_tails": [],
        "notes": {},
    }
    for midi in RELEASED:
        meta["notes"][str(midi)] = {
            "name": f"M{midi}", "base_hz": 200.0 + midi, "cents": 0.0,
            "zone": "mid", "retained": False,
        }
        for layer in range(4):
            d = os.path.join(root, "body", str(midi))
            os.makedirs(d, exist_ok=True)
            write_wav(os.path.join(d, f"{layer}.wav"), SR,
                      [_tone(layer, i) for i in range(128)])
    with open(os.path.join(root, "meta.json"), "w", encoding="utf-8") as f:
        json.dump(meta, f)
    return meta


def make_license(**kw):
    notes = kw.pop("notes", LICENSED)
    return bank.License("training_hall_loan",
                        notes={k: list(v) for k, v in notes.items()}, **kw)


def make_delegation(**kw):
    base = dict(
        delegation_id="d1", principal=HOLDER, delegate=DELEGATE,
        representees=frozenset({REP}), lessons=frozenset({"lesson_2"}),
        velocity_range=(0, 127))
    base.update(kw)
    return delegation.Delegation(**base)


HOLDER = "training_hall"
DELEGATE = "lin"          # 临时代签老师
SUCCESSOR = "zhao"        # 换班后的接班人
REP = "course_lead"       # 被代表的编课人


class DelegationBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.root = cls.tmp.name
        cls.meta = build_small_bank(cls.root)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def make_post(self, license=None, delegation_obj=None, export=True):
        lic = license or make_license()
        mat = bank.open_loaned_materials(self.root, lic)
        post = delegation.AuthorizationPost(
            lic, delegation.MaterialCatalog.from_meta(self.meta, lic), HOLDER)
        out = os.path.join(self.root, "pkg_" + str(id(post)))
        manifest = exporter.export_route_a(mat, out)
        if export:
            post.ingest_export(manifest, export_dir=out)
        post.register_delegation(delegation_obj or make_delegation())
        post.set_duty(DELEGATE, "guest_lecturer")
        return post, manifest, out


class ScopeAndSourceTests(DelegationBase):
    def test_01_released_keys_blocked_by_this_loan_and_velocity_scope(self):
        # 同源已放行的 60/62/64，本次许可只含 60/62；64 虽已放行也不能用。
        lic = make_license(notes={60: [0, 1], 62: [0]})
        post, _, _ = self.make_post(license=lic, export=False)
        ok, reason, _ = post.layer_admissibility("d1", 64, 0)
        self.assertFalse(ok)
        self.assertEqual(reason, delegation.REASON_MATERIAL)
        # 委托力度范围把层 0（中心 32）排除，只留层 1。
        narrow = make_delegation(velocity_range=(50, 127))
        post2, _, _ = self.make_post(license=lic, delegation_obj=narrow,
                                     export=False)
        ok0, r0, _ = post2.layer_admissibility("d1", 60, 0)
        ok1, _, _ = post2.layer_admissibility("d1", 60, 1)
        self.assertFalse(ok0)
        self.assertEqual(r0, delegation.REASON_PENDING)
        self.assertTrue(ok1)
        # 64 从未放行/许可，衍生片段来路亦不可信
        scope = post2.delegation_scope("d1")
        self.assertEqual(set(scope["layers"]), {60})

    def test_02_bridge_fragment_derivation_recorded(self):
        post, manifest, _ = self.make_post(export=True)
        # 60 有层 0,1,2 => 两条过渡；来路指向两个层片段
        bridges = post.fragments_for(60, kind="bridge")
        self.assertEqual(len(bridges), 2)
        for br in bridges:
            self.assertTrue(br.derived_from)
            for dep in br.derived_from:
                self.assertEqual(post._fragments[dep].kind, "layer")


class NonTransferTests(DelegationBase):
    def test_03_successor_cannot_inherit_without_new_delegation(self):
        post, _, _ = self.make_post()
        post.set_duty(SUCCESSOR, "substitute")     # 接班人到岗，但未被委托
        with self.assertRaises(delegation.AuthorizationError) as ctx:
            post.issue(delegation_id="d1", teacher_id=SUCCESSOR,
                       lesson_id="lesson_2", representee=REP,
                       change="retune", fragment_ids=["layer:60:0"])
        self.assertEqual(ctx.exception.reason, delegation.REASON_PENDING)
        # 已离岗的原代签人同样不能再签
        post.set_duty(DELEGATE, "guest_lecturer", on_duty=False)
        with self.assertRaises(delegation.AuthorizationError):
            post.issue(delegation_id="d1", teacher_id=DELEGATE,
                       lesson_id="lesson_2", representee=REP,
                       change="retune", fragment_ids=["layer:60:0"])


class CoRunTests(DelegationBase):
    def test_04_complete_one_co_run(self):
        post, _, _ = self.make_post()
        entry = delegation.LessonAuthorEntry(post, DELEGATE)
        entry.set_policy("lesson_2", allowed_changes={"retune", "rearrange"})
        arr = entry.submit(delegation_id="d1", lesson_id="lesson_2",
                           representee=REP, change="retune",
                           notes=[60], layers={60: [0, 1]})
        self.assertEqual(arr.status, delegation.STATUS_USABLE)
        self.assertTrue(arr.delivered["attestation"])
        got = entry.usable_arrangements("lesson_2")
        self.assertEqual(len(got), 1)

    def test_05_locked_content_blocks_and_is_not_not_allowed(self):
        post, _, _ = self.make_post()
        entry = delegation.LessonAuthorEntry(post, DELEGATE)
        entry.set_policy("lesson_2", allowed_changes={"retune"},
                         locked_fragments={"layer:60:1"})
        arr = entry.submit(delegation_id="d1", lesson_id="lesson_2",
                           representee=REP, change="retune",
                           notes=[60], layers={60: [0, 1]})
        self.assertEqual(arr.status, delegation.STATUS_NOT_ALLOWED)
        self.assertEqual(arr.reason, delegation.REASON_LOCKED)


class LayerSwapIdentityTests(DelegationBase):
    def test_06_layer_swap_changes_real_output(self):
        # 其余人不变，仅委托换了一层（层 0 -> 层 1）。
        lic = make_license(notes={60: [0, 1]})
        post_a, _, _ = self.make_post(license=lic, export=False)
        post_a.ingest_export(exporter.export_route_a(
            bank.open_loaned_materials(self.root, lic),
            os.path.join(self.root, "swap_a")))
        arr_a = delegation.LessonAuthorEntry(post_a, DELEGATE).submit(
            delegation_id="d1", lesson_id="lesson_2", representee=REP,
            change="retune", notes=[60], layers={60: [0]})

        post_b, _, _ = self.make_post(
            license=lic, delegation_obj=make_delegation(
                layer_scope=frozenset({(60, 1)})), export=False)
        post_b.ingest_export(exporter.export_route_a(
            bank.open_loaned_materials(self.root, lic),
            os.path.join(self.root, "swap_b")))
        arr_b = delegation.LessonAuthorEntry(post_b, DELEGATE).submit(
            delegation_id="d1", lesson_id="lesson_2", representee=REP,
            change="retune", notes=[60], layers={60: [1]})
        # 两次都真实通过；但允许的层不同 => 实际签署的来路哈希必不同
        self.assertEqual(arr_a.status, delegation.STATUS_USABLE)
        self.assertEqual(arr_b.status, delegation.STATUS_USABLE)
        self.assertNotEqual(arr_a.delivered["attestation"],
                            arr_b.delivered["attestation"])
        self.assertNotEqual(arr_a.delivered, arr_b.delivered)
        # 换层后的委托不再允许层 0
        ok0, reason, _ = post_b.layer_admissibility("d1", 60, 0)
        self.assertFalse(ok0)
        self.assertEqual(reason, delegation.REASON_PENDING)

    def test_07_same_source_new_qualification_changes_output(self):
        post, _, _ = self.make_post()
        entry = delegation.LessonAuthorEntry(post, DELEGATE)
        a1 = entry.submit(delegation_id="d1", lesson_id="lesson_2",
                          representee=REP, change="retune",
                          notes=[60], layers={60: [0]})
        # 同样来路与委托，只把值班资格换掉
        post.set_duty(DELEGATE, "certified_tuner")
        entry2 = delegation.LessonAuthorEntry(post, DELEGATE)
        a2 = entry2.submit(delegation_id="d1", lesson_id="lesson_2",
                           representee=REP, change="retune",
                           notes=[60], layers={60: [0]})
        self.assertNotEqual(a1.delivered["attestation"],
                            a2.delivered["attestation"])


class WithdrawalAndRecheckTests(DelegationBase):
    def test_08_withdrawal_keeps_confirmed_legal_and_suspends_others(self):
        post, _, out = self.make_post()
        # 先确认一签署，留下撤层前已确认的合法记录
        sig1 = post.issue(delegation_id="d1", teacher_id=DELEGATE,
                          lesson_id="lesson_2", representee=REP,
                          change="retune", fragment_ids=["layer:60:1"])
        post.confirm(sig1.signature_id)
        # 第二份只签署未确认（模拟第二节课刚发出承诺、联系人失联）
        sig2 = post.issue(delegation_id="d1", teacher_id=DELEGATE,
                          lesson_id="lesson_2", representee=REP,
                          change="rearrange",
                          fragment_ids=["layer:60:1", "layer:60:2"])
        audit = post.withdraw_layer(60, 1)
        self.assertIn(sig1.signature_id, audit["confirmed_before_checkpoint"])
        self.assertIn(sig2.signature_id, audit["not_confirmed"])
        self.assertTrue(all("bridge:60" in f or "layer:60:1" in f
                            for f in audit["affected_fragments"]))
        # 撤层前确认的章节仍合法；未确认的提交时被挂起
        r1 = post.recheck(sig1.signature_id)
        self.assertTrue(r1["legal"])
        self.assertIn("60/1", r1["uses_withdrawn_layers"])
        post.confirm(sig2.signature_id)
        self.assertEqual(post.signature(sig2.signature_id).status,
                         delegation.STATUS_SUSPENDED)
        self.assertEqual(post.signature(sig2.signature_id).reason,
                         delegation.REASON_MATERIAL)

    def test_09_revoked_delegation_suspends_at_confirm(self):
        post, _, _ = self.make_post()
        entry = delegation.LessonAuthorEntry(post, DELEGATE)
        # 先签发（confirm_now=False），随后撤回委托
        arr = entry.submit(delegation_id="d1", lesson_id="lesson_2",
                           representee=REP, change="retune",
                           notes=[60], layers={60: [0]}, confirm_now=False)
        self.assertEqual(arr.status, delegation.STATUS_ISSUED)
        post.revoke_delegation("d1")
        arr2 = entry.confirm(arr)
        self.assertEqual(arr2.status, delegation.STATUS_SUSPENDED)
        self.assertEqual(arr2.reason, delegation.REASON_PENDING)

    def test_10_recheck_detects_tampered_delivered_file(self):
        post, manifest, out = self.make_post()
        sig = post.issue(delegation_id="d1", teacher_id=DELEGATE,
                         lesson_id="lesson_2", representee=REP,
                         change="retune", fragment_ids=["layer:60:0"])
        post.confirm(sig.signature_id)
        ok = post.recheck(sig.signature_id, export_dir=out)
        self.assertTrue(ok["attestation_ok"])
        self.assertEqual(ok["file_mismatches"], [])
        # 篡改实发课件后回查口应报出
        write_wav(os.path.join(out, "samples", "60", "0.wav"), SR,
                  [0.123] * 64)
        bad = post.recheck(sig.signature_id, export_dir=out)
        self.assertTrue(any(m["error"] == "hash_changed"
                            for m in bad["file_mismatches"]))

    def test_11_audit_log_serializable(self):
        post, _, _ = self.make_post()
        post.issue(delegation_id="d1", teacher_id=DELEGATE,
                   lesson_id="lesson_2", representee=REP,
                   change="retune", fragment_ids=["layer:60:0"])
        json.dumps(post.audit_log())    # 不抛异常即可交差


if __name__ == "__main__":
    unittest.main()
