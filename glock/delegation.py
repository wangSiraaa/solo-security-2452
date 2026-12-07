"""音色授权岗：代签范围与依赖账（sign-on-behalf scope & dependency ledger）。

叙事对应：

* 培训馆的钟琴课由本馆（原出借许可持有人）保管授权；合办老师作为“代签人”，
  只能在约定的力度范围内，代表若干编课人（representee）编排/签署教学改编件。
* 代签权绑定“当班教职身份”：某老师换班离岗后，临时代签权 **不能** 顺手转给
  任意接班人——必须由本馆重新出委托（``pending_redelegation``）。
* 授权岗不仅看授权清单，还要看 **实际交付材料** 与其 **衍生片段来路**：
  同一座母库里已放行的键、层，也可能因为力度范围、本次许可或撤层而不进入
  这次借用（见 ``MaterialCatalog`` 与 ``_layer_block``）。
* 依赖账（dependency ledger）记录每份已签件用到的片段、片段的来源哈希与
  派生关系；撤掉一层时，能给出可核依据：哪些已签章节仍合法（撤层前已确认，
  予以保留追认）、哪些被挂起。

本模块只依赖标准库，且不改动既有导出路径；导出清单里的 ``hashes`` 可直接
``ingest_export`` 进入依赖账。
"""
from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass, field, replace

from . import synth
from .bank import N_LAYERS, License

# 挂起/不适用原因（供编课人入口与下一端按课号区分）
REASON_PENDING = "pending_redelegation"      # 委托失效/越界/用尽：须重新委托
REASON_LESSON = "lesson_not_changeable"      # 本课不允许这种改动
REASON_LOCKED = "locked_content"             # 与已上交锁定内容冲突
REASON_MATERIAL = "material_withdrawn"       # 材料未放行/不在本次借用/已撤层

# 编排状态
STATUS_ISSUED = "issued"        # 已签署、尚未在提交时确认（过渡态）
STATUS_USABLE = "usable"        # 确认通过，可用
STATUS_SUSPENDED = "suspended"  # 被挂起
STATUS_NOT_ALLOWED = "not_allowed"


# ---------------- 基础工具 ---------------------------

def _canon(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


class AuthorizationError(PermissionError):
    """授权岗拒绝签署/确认。``reason`` 用于编课人入口映射状态。"""

    def __init__(self, reason: str, detail: str = ""):
        super().__init__(f"{reason}: {detail}" if detail else reason)
        self.reason = reason
        self.detail = detail


# ---------------- 材料目录（看实际交付的边界） --------------------------

@dataclass
class MaterialCatalog:
    """同一来源母库中，真正可以进入本次借用的键/层边界。

    ``released_notes`` 是工厂侧放行表；``license`` 是本次借用申请。二者任一
    不满足，或委托的力度范围把该层排除在外，该层就不能用于这次借用。
    """
    released_notes: frozenset[int]
    released_tails: frozenset[int]
    license: License
    bank_lo: int
    bank_hi: int

    @classmethod
    def from_meta(cls, meta: dict, license: License) -> "MaterialCatalog":
        return cls(
            released_notes=frozenset(meta.get("released_notes", [])),
            released_tails=frozenset(meta.get("released_tails", [])),
            license=license,
            bank_lo=int(meta.get("midi_lo", 0)),
            bank_hi=int(meta.get("midi_hi", 127)),
        )

    def released(self, note: int) -> bool:
        return note in self.released_notes

    def in_bank_range(self, note: int) -> bool:
        return self.bank_lo <= note <= self.bank_hi

    def layer_licensed(self, note: int, layer: int) -> bool:
        return self.license.layer_authorized(note, layer)

    def layer_available(self, note: int, layer: int) -> bool:
        """工厂放行 + 本次许可（不含委托力度范围）。"""
        return (self.in_bank_range(note) and self.released(note)
                and self.layer_licensed(note, layer))


# ---------------- 委托 --------------------------

@dataclass(frozen=True)
class Delegation:
    """本馆（principal）出给代签人（delegate）的一次委托。

    * ``representees``：可被代表/代签的编课人集合。
    * ``lessons``：本次委托覆盖的课号。
    * ``velocity_range``：约定的力度范围；层中心须落在其中。
    * ``layer_scope``：可选的显式 (键, 层) 白名单，优先于力度范围。
    * ``one_time``：约束严实的一次代签权，签一次即用尽。
    """
    delegation_id: str
    principal: str            # 原出借许可持有人（本馆）
    delegate: str             # 临时代签老师
    representees: frozenset[str]
    lessons: frozenset[str]
    velocity_range: tuple[int, int] = (0, 127)
    note_scope: frozenset[int] | None = None
    layer_scope: frozenset[tuple[int, int]] | None = None
    one_time: bool = False
    revoked: bool = False

    def allows_lesson(self, lesson_id: str) -> bool:
        return lesson_id in self.lessons

    def allows_representee(self, teacher_id: str) -> bool:
        return teacher_id in self.representees

    def allows_note(self, note: int) -> bool:
        return self.note_scope is None or note in self.note_scope

    def allows_layer(self, note: int, layer: int) -> bool:
        if not self.allows_note(note):
            return False
        if self.layer_scope is not None:
            return (note, layer) in self.layer_scope
        lo, hi = self.velocity_range
        return lo <= synth.LAYER_CENTERS[layer] <= hi

    def with_layer_swap(self, note: int, old_layer: int,
                        new_layer: int) -> "Delegation":
        """获准委托换掉某一层（其余授权项不变）。"""
        scope = set(self.layer_scope or [])
        scope.discard((note, old_layer))
        scope.add((note, new_layer))
        return replace(self, layer_scope=frozenset(scope))

    def revoke(self) -> "Delegation":
        return replace(self, revoked=True)


# ---------------- 片段与依赖 --------------------------

@dataclass(frozen=True)
class Fragment:
    """一次实际交付里的片段（材料层或过渡片段），带来源哈希与派生来路。"""
    fragment_id: str
    kind: str                              # "layer" | "bridge"
    note: int
    layer_refs: tuple[tuple[int, int], ...]  # 依赖的 (键, 层)
    source_hash: str
    derived_from: tuple[str, ...] = ()


@dataclass
class DutyRecord:
    teacher_id: str
    on_duty: bool
    qualification: str


@dataclass
class SignedAdaptation:
    """一次实际改编签署：绑定代签人、被代表者、当班资格、课号与片段来路。"""
    signature_id: str
    lesson_id: str
    representee: str
    delegate: str
    qualification: str
    delegation_id: str
    change: str
    fragment_ids: tuple[str, ...]
    fragment_hashes: dict[str, str]
    payload: dict
    attestation: str
    delivered: dict[str, str]
    status: str = STATUS_ISSUED
    reason: str | None = None
    detail: str | None = None
    confirmed_at: int | None = None


@dataclass
class Arrangement:
    """下一端按课号取到的编排：可用 / 挂起 / 本课不允许改。"""
    lesson_id: str
    representee: str
    delegate: str
    change: str
    status: str
    signature_id: str | None = None
    reason: str | None = None
    detail: str | None = None
    delivered: dict[str, str] | None = None

    def __str__(self) -> str:  # pragma: no cover - 便于人工查看
        tag = self.status if self.reason is None else f"{self.status}/{self.reason}"
        return (f"{self.lesson_id} rep={self.representee} "
                f"change={self.change} -> {tag}")


# ---------------- 授权岗 --------------------------

class AuthorizationPost:
    """音色授权岗：代签范围解析 + 依赖账 + 提交时逐次确认。"""

    def __init__(self, license: License, catalog: MaterialCatalog,
                 permit_holder: str):
        self.license = license
        self.catalog = catalog
        self.permit_holder = permit_holder
        self._delegations: dict[str, Delegation] = {}
        self._duty: dict[str, DutyRecord] = {}
        self._fragments: dict[str, Fragment] = {}
        self._fragment_rel: dict[str, str] = {}
        self._signatures: dict[str, SignedAdaptation] = {}
        self._consumed: set[str] = set()       # 一次性委托已用尽
        self._withdrawn: set[tuple[int, int]] = set()
        self._layer_dependents: dict[tuple[int, int], set[str]] = {}
        self._export_dir: str | None = None
        self._epoch = 0

    # ---- 委托与当班身份 ----

    def register_delegation(self, delegation: Delegation) -> None:
        if delegation.principal != self.permit_holder:
            # 原出借许可决定谁有资格出委托；非持有人出的委托不登记
            raise AuthorizationError(
                REASON_PENDING, f"委托发起人 {delegation.principal!r} 非本馆"
                f"（{self.permit_holder!r}）")
        self._delegations[delegation.delegation_id] = delegation

    def get_delegation(self, delegation_id: str) -> Delegation:
        try:
            return self._delegations[delegation_id]
        except KeyError:
            raise AuthorizationError(REASON_PENDING,
                                     f"未知委托 {delegation_id!r}") from None

    def revoke_delegation(self, delegation_id: str) -> Delegation:
        d = self.get_delegation(delegation_id)
        self._delegations[delegation_id] = d.revoke()
        self._epoch += 1
        return self._delegations[delegation_id]

    def set_duty(self, teacher_id: str, qualification: str,
                 on_duty: bool = True) -> DutyRecord:
        self._duty[teacher_id] = DutyRecord(teacher_id, on_duty, qualification)
        self._epoch += 1
        return self._duty[teacher_id]

    def duty(self, teacher_id: str) -> DutyRecord | None:
        return self._duty.get(teacher_id)

    def on_duty(self, teacher_id: str) -> bool:
        rec = self._duty.get(teacher_id)
        return bool(rec and rec.on_duty)

    def delegation_scope(self, delegation_id: str) -> dict:
        """委托可代表的编课人与可出件的键/层（只看边界，不读音频）。"""
        d = self.get_delegation(delegation_id)
        layers = {}
        for note in sorted(self.license.notes):
            if not d.allows_note(note):
                continue
            usable = [li for li in sorted(self.license.notes[note])
                      if self._layer_block(d, note, li)[0] is None]
            if usable:
                layers[note] = usable
        return {
            "delegation_id": delegation_id,
            "delegate": d.delegate,
            "representees": sorted(d.representees),
            "lessons": sorted(d.lessons),
            "revoked": d.revoked,
            "layers": layers,
        }

    def layer_admissibility(self, delegation_id: str, note: int,
                            layer: int) -> tuple[bool, str | None, str | None]:
        """该键层能否用于这次借用：返回 (ok, reason, detail)。"""
        reason, detail = self._layer_block(
            self.get_delegation(delegation_id), note, layer)
        return reason is None, reason, detail

    def _layer_block(self, d: Delegation, note: int,
                     layer: int) -> tuple[str | None, str | None]:
        if (note, layer) in self._withdrawn:
            return REASON_MATERIAL, f"{note}/{layer} 已撤层"
        if not self.catalog.in_bank_range(note):
            return REASON_MATERIAL, f"{note} 不在母库音域"
        if not self.catalog.released(note):
            return REASON_MATERIAL, f"{note} 为留厂/未放行音"
        if not self.catalog.layer_licensed(note, layer):
            return REASON_MATERIAL, f"{note}/{layer} 不在本次出借许可"
        if not d.allows_layer(note, layer):
            return REASON_PENDING, f"{note}/{layer} 超出委托力度/范围"
        return None, None

    # ---- 依赖账：吃进实际交付清单 ----

    def ingest_export(self, manifest: dict,
                      export_dir: str | None = None) -> list[str]:
        """把路线 A 导出清单读入依赖账（层片段 + 过渡片段及其来路）。"""
        if export_dir is not None:
            self._export_dir = export_dir
        hashes = manifest.get("hashes", {})
        ingested: list[str] = []
        for midi_s, entry in manifest.get("notes", {}).items():
            midi = int(midi_s)
            layer_frags: dict[int, str] = {}
            for layer_s, info in entry.get("layers", {}).items():
                layer = int(layer_s)
                fid = f"layer:{midi}:{layer}"
                rel = info["file"]
                frag = Fragment(
                    fragment_id=fid, kind="layer", note=midi,
                    layer_refs=((midi, layer),),
                    source_hash=hashes[rel],
                )
                self._fragments[fid] = frag
                self._fragment_rel[fid] = rel
                self._layer_dependents.setdefault((midi, layer),
                                                  set()).add(fid)
                layer_frags[layer] = fid
                ingested.append(fid)
            for br in entry.get("bridges", []):
                l0, l1 = br["between"]
                fid = f"bridge:{midi}:{l0}-{l1}"
                rel = br["file"]
                deps = tuple(self._fragments[f"layer:{midi}:{x}"].fragment_id
                             for x in (l0, l1)
                             if f"layer:{midi}:{x}" in self._fragments)
                frag = Fragment(
                    fragment_id=fid, kind="bridge", note=midi,
                    layer_refs=((midi, l0), (midi, l1)),
                    source_hash=hashes[rel], derived_from=deps,
                )
                self._fragments[fid] = frag
                self._fragment_rel[fid] = rel
                for x in (l0, l1):
                    self._layer_dependents.setdefault((midi, x),
                                                      set()).add(fid)
                ingested.append(fid)
        return ingested

    def fragments_for(self, note: int | None = None,
                      kind: str | None = None) -> list[Fragment]:
        out = [f for f in self._fragments.values()
               if (note is None or f.note == note)
               and (kind is None or f.kind == kind)]
        return sorted(out, key=lambda f: f.fragment_id)

    def _fragment_block(self, d: Delegation,
                        frag: Fragment) -> tuple[str | None, str | None]:
        for (note, layer) in frag.layer_refs:
            reason, detail = self._layer_block(d, note, layer)
            if reason is not None:
                return reason, detail
        for dep in frag.derived_from:
            if dep not in self._fragments:
                return REASON_MATERIAL, f"衍生片段缺少来路 {dep}"
        return None, None

    # ---- 签署 ----

    def _validate_issue(self, d: Delegation, teacher_id: str, lesson_id: str,
                        representee: str,
                        fragment_ids: tuple[str, ...]) -> None:
        if d.principal != self.permit_holder:
            raise AuthorizationError(REASON_PENDING, "委托发起人非本馆")
        if d.revoked:
            raise AuthorizationError(REASON_PENDING, "委托已撤回")
        if teacher_id != d.delegate:
            # 临时代签权不能顺手转给任意接班人
            raise AuthorizationError(
                REASON_PENDING,
                f"代签人应为 {d.delegate!r}，不能转给 {teacher_id!r}")
        if not self.on_duty(teacher_id):
            raise AuthorizationError(REASON_PENDING,
                                     f"{teacher_id!r} 当前不在当班教职")
        if not d.allows_lesson(lesson_id):
            raise AuthorizationError(REASON_PENDING,
                                     f"委托未覆盖课号 {lesson_id!r}")
        if not d.allows_representee(representee):
            raise AuthorizationError(REASON_PENDING,
                                     f"委托不可代表 {representee!r}")
        if d.one_time and d.delegation_id in self._consumed:
            raise AuthorizationError(REASON_PENDING, "一次性代签权已用尽")
        if not fragment_ids:
            raise AuthorizationError(REASON_MATERIAL, "没有可用片段")
        for fid in fragment_ids:
            if fid not in self._fragments:
                raise AuthorizationError(REASON_MATERIAL, f"未知片段 {fid}")
            reason, detail = self._fragment_block(d, self._fragments[fid])
            if reason is not None:
                raise AuthorizationError(reason, detail or fid)

    def _attestation_payload(self, *, delegate: str, representee: str,
                             qualification: str, delegation_id: str,
                             lesson_id: str, change: str,
                             fragment_hashes: dict[str, str]) -> dict:
        # 当班资格与片段来路一并签进证词：同样来路换值班资格，实发课件必不同。
        return {
            "delegate": delegate,
            "representee": representee,
            "qualification": qualification,
            "delegation": delegation_id,
            "lesson": lesson_id,
            "change": change,
            "fragments": [[fid, fragment_hashes[fid]]
                          for fid in sorted(fragment_hashes)],
        }

    def issue(self, *, delegation_id: str, teacher_id: str, lesson_id: str,
              representee: str, change: str,
              fragment_ids) -> SignedAdaptation:
        d = self.get_delegation(delegation_id)
        fragment_ids = tuple(sorted(fragment_ids))
        self._validate_issue(d, teacher_id, lesson_id, representee, fragment_ids)
        rec = self._duty[teacher_id]
        fragment_hashes = {fid: self._fragments[fid].source_hash
                           for fid in fragment_ids}
        payload = self._attestation_payload(
            delegate=teacher_id, representee=representee,
            qualification=rec.qualification, delegation_id=delegation_id,
            lesson_id=lesson_id, change=change,
            fragment_hashes=fragment_hashes)
        attestation = _sha256_text(_canon(payload))
        delivered = dict(fragment_hashes)
        delivered["attestation"] = attestation
        sig = SignedAdaptation(
            signature_id=attestation[:16],
            lesson_id=lesson_id, representee=representee, delegate=teacher_id,
            qualification=rec.qualification, delegation_id=delegation_id,
            change=change, fragment_ids=fragment_ids,
            fragment_hashes=fragment_hashes, payload=payload,
            attestation=attestation, delivered=delivered)
        self._signatures[sig.signature_id] = sig
        if d.one_time:
            self._consumed.add(delegation_id)   # 消费一次代签权
        return sig

    def signature(self, signature_id: str) -> SignedAdaptation:
        try:
            return self._signatures[signature_id]
        except KeyError:
            raise AuthorizationError(REASON_PENDING,
                                     f"未知签署 {signature_id!r}") from None

    def signatures_for_lesson(self, lesson_id: str) -> list[SignedAdaptation]:
        return sorted((s for s in self._signatures.values()
                       if s.lesson_id == lesson_id),
                      key=lambda s: s.signature_id)

    # ---- 提交时逐次确认（本方案选择的一路）--------

    def confirm(self, signature_id: str) -> SignedAdaptation:
        sig = self.signature(signature_id)
        if sig.status == STATUS_USABLE:
            return sig
        d = self.get_delegation(sig.delegation_id)
        if d.revoked or not self.on_duty(sig.delegate):
            sig.status = STATUS_SUSPENDED
            sig.reason = REASON_PENDING
            sig.detail = "提交确认时委托已撤回或代签人已离岗"
            return sig
        if sig.delegate != d.delegate:
            sig.status = STATUS_SUSPENDED
            sig.reason = REASON_PENDING
            sig.detail = "代签人身份与委托不符"
            return sig
        for fid in sig.fragment_ids:
            reason, detail = self._fragment_block(d, self._fragments[fid])
            if reason is not None:
                sig.status = STATUS_SUSPENDED
                sig.reason = reason
                sig.detail = detail
                return sig
        sig.status = STATUS_USABLE
        sig.reason = None
        sig.detail = None
        sig.confirmed_at = self._epoch
        return sig

    # ---- 撤层：留下可核依据 ----

    def withdraw_layer(self, note: int, layer: int) -> dict:
        """撤掉一层授权（视作刚撤回的权限），生成可核影响账。"""
        self._withdrawn.add((note, layer))
        self._epoch += 1
        return self.audit_layer(note, layer)

    def audit_layer(self, note: int, layer: int) -> dict:
        key = (note, layer)
        affected_frags = sorted(
            fid for (n, li), fids in self._layer_dependents.items()
            if (n, li) == key for fid in fids)
        affected_sigs = sorted(
            s.signature_id for s in self._signatures.values()
            if any(fid in affected_frags for fid in s.fragment_ids))
        confirmed_before = sorted(
            sid for sid in affected_sigs
            if self._signatures[sid].status == STATUS_USABLE)
        suspended = sorted(
            sid for sid in affected_sigs
            if self._signatures[sid].status != STATUS_USABLE)
        return {
            "revoked_layer": [note, layer],
            "epoch": self._epoch,
            "affected_fragments": affected_frags,
            "affected_signatures": affected_sigs,
            "confirmed_before_checkpoint": confirmed_before,  # 撤层前已确认，追认保留
            "not_confirmed": suspended,
            "decision": "confirmed-before-checkpoint remain legal; "
                        "unconfirmed must wait for re-delegation",
        }

    # ---- 回查口：盯住实发课件 ----

    def recheck(self, signature_id: str,
                export_dir: str | None = None) -> dict:
        """回查实发课件：重算证词、核对磁盘上的片段哈希与当前可用性。"""
        sig = self.signature(signature_id)
        recomputed = _sha256_text(_canon(sig.payload))
        attestation_ok = recomputed == sig.attestation
        # 文件回查：实际交付的字节必须与签署时记录的来源哈希一致
        file_mismatches = []
        for fid in sig.fragment_ids:
            rel = self._fragment_rel.get(fid)
            if not rel:
                continue
            if export_dir is not None:
                path = os.path.join(export_dir, rel)
                if not os.path.exists(path):
                    file_mismatches.append({"fragment": fid, "file": rel,
                                            "error": "missing"})
                elif _sha256_file(path) != sig.fragment_hashes[fid]:
                    file_mismatches.append({"fragment": fid, "file": rel,
                                            "error": "hash_changed"})
        uses_withdrawn = sorted(
            f"{note}/{layer}" for (note, layer) in
            {ref for fid in sig.fragment_ids
             for ref in self._fragments[fid].layer_refs}
            if (note, layer) in self._withdrawn)
        return {
            "signature_id": sig.signature_id,
            "lesson_id": sig.lesson_id,
            "delegate": sig.delegate,
            "representee": sig.representee,
            "qualification": sig.qualification,
            "status": sig.status,
            "legal": sig.status == STATUS_USABLE,
            "attestation_ok": attestation_ok,
            "file_mismatches": file_mismatches,
            "uses_withdrawn_layers": uses_withdrawn,
            "delivered": dict(sig.delivered),
        }

    def audit_log(self) -> dict:
        """整本依赖账快照（可序列化，作交差依据）。"""
        return {
            "permit_holder": self.permit_holder,
            "epoch": self._epoch,
            "delegations": {
                did: {"delegate": d.delegate,
                      "representees": sorted(d.representees),
                      "lessons": sorted(d.lessons),
                      "velocity_range": list(d.velocity_range),
                      "one_time": d.one_time,
                      "revoked": d.revoked}
                for did, d in sorted(self._delegations.items())},
            "duty": {tid: {"on_duty": r.on_duty,
                           "qualification": r.qualification}
                     for tid, r in sorted(self._duty.items())},
            "withdrawn": sorted(f"{n}/{l}" for (n, l) in self._withdrawn),
            "fragments": {fid: {"kind": f.kind,
                                "source_hash": f.source_hash,
                                "derived_from": list(f.derived_from)}
                          for fid, f in sorted(self._fragments.items())},
            "signatures": {
                sid: {"lesson": s.lesson_id, "representee": s.representee,
                      "delegate": s.delegate,
                      "qualification": s.qualification,
                      "delegation": s.delegation_id,
                      "status": s.status, "reason": s.reason,
                      "fragments": list(s.fragment_ids)}
                for sid, s in sorted(self._signatures.items())},
        }


# ---------------- 编课人入口 --------------------------

@dataclass(frozen=True)
class LessonPolicy:
    lesson_id: str
    allowed_changes: frozenset[str]
    allowed_notes: frozenset[int] | None = None
    allowed_layers: frozenset[int] | None = None
    locked_fragments: frozenset[str] = frozenset()


class LessonAuthorEntry:
    """编课人入口：掌当班身份、各课允许变更、已上交锁定内容，消费授权签署。"""

    def __init__(self, post: AuthorizationPost, teacher_id: str):
        self.post = post
        self.teacher_id = teacher_id
        self._policies: dict[str, LessonPolicy] = {}
        self._arrangements: dict[str, list[Arrangement]] = {}
        self._by_signature: dict[str, Arrangement] = {}

    def set_policy(self, lesson_id: str, allowed_changes, allowed_notes=None,
                   allowed_layers=None, locked_fragments=()) -> LessonPolicy:
        policy = LessonPolicy(
            lesson_id=lesson_id,
            allowed_changes=frozenset(allowed_changes),
            allowed_notes=None if allowed_notes is None else frozenset(allowed_notes),
            allowed_layers=None if allowed_layers is None else frozenset(allowed_layers),
            locked_fragments=frozenset(locked_fragments),
        )
        self._policies[lesson_id] = policy
        return policy

    def on_duty_identity(self) -> DutyRecord | None:
        return self.post.duty(self.teacher_id)

    def _candidate_fragments(self, notes, layers, use_bridges) -> tuple[str, ...]:
        chosen: list[str] = []
        for note in notes:
            note_layers = layers.get(note) if layers else None
            if note_layers is None:
                note_layers = list(range(N_LAYERS))
            for layer in note_layers:
                fid = f"layer:{note}:{layer}"
                if fid in self.post._fragments:
                    chosen.append(fid)
            if use_bridges:
                for frag in self.post.fragments_for(note, kind="bridge"):
                    bridge_layers = {ref[1] for ref in frag.layer_refs}
                    if bridge_layers <= set(note_layers):
                        chosen.append(frag.fragment_id)
        return tuple(sorted(set(chosen)))

    def _policy_reason(self, lesson_id: str, change: str, notes,
                       layers, fragment_ids) -> tuple[str | None, str | None]:
        policy = self._policies.get(lesson_id)
        if policy is None:
            return None, None
        if change not in policy.allowed_changes:
            return REASON_LESSON, f"本课不允许变更 {change!r}"
        if policy.allowed_notes is not None:
            bad = [n for n in notes if n not in policy.allowed_notes]
            if bad:
                return REASON_LESSON, f"键 {bad} 不在本课允许范围"
        if policy.allowed_layers is not None and layers:
            for note, ls in layers.items():
                bad = [x for x in ls if x not in policy.allowed_layers]
                if bad:
                    return REASON_LESSON, f"{note} 层 {bad} 不在本课允许范围"
        # 与已上交锁定内容冲突：不得改到已锁片段
        locked = policy.locked_fragments & set(fragment_ids)
        if locked:
            return REASON_LOCKED, f"与已上交锁定内容冲突: {sorted(locked)}"
        return None, None

    def _record(self, arr: Arrangement) -> Arrangement:
        self._arrangements.setdefault(arr.lesson_id, []).append(arr)
        if arr.signature_id:
            self._by_signature[arr.signature_id] = arr
        return arr

    def _not_allowed(self, lesson_id, representee, change, reason, detail):
        status = STATUS_NOT_ALLOWED if reason in (REASON_LESSON, REASON_LOCKED) \
            else STATUS_SUSPENDED
        return Arrangement(lesson_id=lesson_id, representee=representee,
                           delegate=self.teacher_id, change=change,
                           status=status, reason=reason, detail=detail)

    def submit(self, *, delegation_id: str, lesson_id: str, representee: str,
               change: str, notes, layers=None, use_bridges: bool = False,
               confirm_now: bool = True) -> Arrangement:
        """消费授权，完成一次实际改编签署；默认提交时即逐次确认。"""
        notes = tuple(notes)
        notes_list = list(notes)
        fragment_ids = self._candidate_fragments(notes, layers, use_bridges)
        reason, detail = self._policy_reason(lesson_id, change, notes_list,
                                             layers, fragment_ids)
        if reason is not None:
            return self._record(self._not_allowed(
                lesson_id, representee, change, reason, detail))
        try:
            sig = self.post.issue(
                delegation_id=delegation_id, teacher_id=self.teacher_id,
                lesson_id=lesson_id, representee=representee, change=change,
                fragment_ids=fragment_ids)
        except AuthorizationError as exc:
            return self._record(self._not_allowed(
                lesson_id, representee, change, exc.reason,
                exc.detail or str(exc)))
        if confirm_now:
            sig = self.post.confirm(sig.signature_id)
        arr = Arrangement(
            lesson_id=lesson_id, representee=representee,
            delegate=self.teacher_id, change=change,
            status=sig.status,
            signature_id=sig.signature_id, reason=sig.reason,
            detail=sig.detail, delivered=dict(sig.delivered))
        return self._record(arr)

    def confirm(self, arrangement: Arrangement) -> Arrangement:
        if arrangement.signature_id is None:
            return arrangement
        sig = self.post.confirm(arrangement.signature_id)
        arrangement.status = sig.status
        arrangement.reason = sig.reason
        arrangement.detail = sig.detail
        arrangement.delivered = dict(sig.delivered)
        return arrangement

    def arrangements(self, lesson_id: str) -> list[Arrangement]:
        """下一端按课号取得可用或被挂起的编排。"""
        return list(self._arrangements.get(lesson_id, []))

    def usable_arrangements(self, lesson_id: str) -> list[Arrangement]:
        return [a for a in self.arrangements(lesson_id)
                if a.status == STATUS_USABLE]

    def recheck(self, arrangement: Arrangement,
                export_dir: str | None = None) -> dict:
        if arrangement.signature_id is None:
            return {"status": arrangement.status, "reason": arrangement.reason,
                    "legal": False}
        return self.post.recheck(arrangement.signature_id,
                                 export_dir=export_dir)
