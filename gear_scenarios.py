"""Fictional night-shift scenarios for the gear return counter.

Two tabletop narratives mirror the task brief:

* ``seed_grid_scenario`` — one training device with two synthetic modules:
  the first physically reaches slot 3 (which has exactly one inspection
  tier), the second only reaches slot 4 later.  Student 乙's paid
  single-module reservation arrives first and consumes slot 3's tier; the
  independent single-slot demo may use the same tier but is allowed one grid
  of deferral, so it lands in slot 4 only after the late module's voucher and
  release actually open that slot.
* ``seed_night_base`` + the mutation continuations — a second device with two
  modules and next-shift reservations: the happy path completes real
  sign-offs, vouchers, per-slot releases and permit-checked deliveries, and
  rejects a duplicate report of the same physical item.  Two forked branches
  then prove (a) claim-only instead of real sign-off shrinks the releasable
  scope, and (b) with the voucher restored/valid, revoking only the same
  visitor's pickup qualification still blocks delivery.
"""

from __future__ import annotations

import shutil
import sqlite3
from pathlib import Path
from typing import Any, Callable

from gear_desk import (
    CONTRACT_PER_SLOT,
    CONTRACT_WHOLE_SET,
    GearDesk,
    GearError,
    jdumps,
)

ROOT = Path(__file__).resolve().parent
DAY = "2026-12-04"


def G(clock: str) -> str:
    return f"{DAY}T{clock}"


def expect_gear_error(marker: str, fn: Callable[[], Any]) -> str:
    try:
        fn()
    except GearError as exc:
        if marker not in str(exc):
            raise AssertionError(f"期望错误包含 {marker!r}，实际：{exc}") from exc
        return str(exc)
    raise AssertionError(f"期望失败 {marker}，但调用成功了")


def _catch(fn: Callable[[], Any]) -> tuple[Any, str | None]:
    try:
        return fn(), None
    except GearError as exc:
        return None, str(exc)


# ---------------------------------------------------------------------------
# Scenario A: slots 3 / 4, one inspection tier, two lawful bookings
# ---------------------------------------------------------------------------

def seed_grid_scenario(d: GearDesk) -> dict[str, Any]:
    """Build and run the slot-3/slot-4 tier contention narrative."""
    # People: the two original borrowers are distinct 领用人; 乙 is the
    # next-shift paid customer; the demo is an independent single-slot session.
    d.add_person("borr-g3", "周岭（第一只模组原领用人）", "borrower", at=G("08:00:00"))
    d.add_person("borr-g4", "吴桐（第二只模组原领用人）", "borrower", at=G("08:01:00"))
    d.add_person("stu-yi", "学员乙", "student",
                 permits=["booking:single_module_grid"], at=G("16:30:00"))
    d.add_person("demo-teacher", "单槽演示员", "demo_operator",
                 permits=["demo:single_slot"], at=G("16:35:00"))
    d.add_person("op-cab", "恢复柜夜班收件员", "cabinet",
                 permits=["cabinet:intake"], at=G("17:00:00"))
    d.add_person("desk-duty", "责任席值班员", "responsibility_desk",
                 permits=["voucher:compile"], at=G("17:05:00"))
    d.add_person("wh-night", "器材库夜班管理员", "warehouse",
                 permits=["warehouse:release", "pickup:decide"], at=G("17:10:00"))

    d.add_device("dev-grid", "双模组合合成测试台·甲（同一台设备）",
                 "training_rig", at=G("08:00:00"))
    d.add_device("cab-r1", "夜间恢复柜 R1", "recovery_cabinet", at=G("08:00:00"))

    d.add_module("mod-g3", "dev-grid", "SN-TM-GRID-03",
                "第一只合成测试模组", 1, at=G("08:05:00"))
    d.add_module("mod-g4", "dev-grid", "SN-TM-GRID-04",
                "第二只合成测试模组", 2, at=G("08:06:00"))

    # Control revisions: v1 is the daytime baseline; v2 is enabled at 18:00,
    # before the night sign-offs, and is what the vouchers freeze.
    d.add_control_revision(
        "rev-grid-v1", "dev-grid", 1, "GRID_BASE_CONTROL",
        "2026-11-20T00:00:00", {"tier_reuse": "allowed_with_recheck"},
        note="开班前旧管控：档位可复查复用",
    )
    d.add_control_revision(
        "rev-grid-v2", "dev-grid", 2, "NIGHT_PERSLOT_CONTRACT", G("18:00:00"),
        {"contract": CONTRACT_PER_SLOT, "tier_reuse": "forbidden_in_same_slot",
         "permission_reset": "sim_test"},
        note="夜间换班启用：分槽放行；同格检查档用过不得再用",
    )

    # Managed loan segments + original orders actually linking the rig (旧机).
    d.open_loan("loan-g3", "mod-g3", "borr-g3", G("08:10:00"), G("23:30:00"),
                origin_order_id="ord-loan-g3", issued_slot_no=11, at=G("08:10:00"))
    d.open_loan("loan-g4", "mod-g4", "borr-g4", G("09:00:00"), G("23:30:00"),
                origin_order_id="ord-loan-g4", issued_slot_no=12, at=G("09:00:00"))

    # Physical grid slots: cell 3 has exactly one inspection tier.
    d.register_slot("slot-03", 3, "rack-grid-a", at=G("08:00:00"))
    d.register_slot("slot-04", 4, "rack-grid-a", at=G("08:00:00"))
    d.add_gauge("jg-01", "现场检具 JG-01（第3格检查档配套）", "2026-12-31")
    d.add_gauge("jg-02", "现场检具 JG-02（第4格检查档配套）", "2026-12-31")
    d.add_tier("tier-s3-1", 3, "第3格唯一检查档", capacity=1, gauge_id="jg-01")
    d.add_tier("tier-s4-1", 4, "第4格检查档", capacity=1, gauge_id="jg-02")
    d.add_workbench("wb-grid", "训练馆现场工作台 W-GRID")

    # Both bookings are lawfully accepted before the night rush.
    d.submit_booking(
        "bk-yi", "paid_single_module", "stu-yi", device_id="dev-grid",
        module_scope_id="mod-g3", target_slot_no=3, scheduled_grid=3,
        window_start=G("19:30:00"), window_end=G("20:30:00"),
        paid=True, amount_cents=1200, paid_at=G("17:05:00"), at=G("17:02:00"),
        note="学员乙先到：可单用第一只模组的一格付费预约，逾期须重约",
    )
    d.submit_booking(
        "bk-demo", "independent_demo", "demo-teacher", device_id="dev-grid",
        target_slot_no=3, scheduled_grid=3,
        window_start=G("19:45:00"), window_end=G("20:45:00"),
        defer_grids=1, at=G("17:20:00"),
        note="独立单槽演示：可用第3格检查档，允许推迟一格",
    )

    out: dict[str, Any] = {}

    # --- First module physically arrives at slot 3 and is fully closed ------
    d.receive_return_report(
        "rep-g3", "mod-g3", received_at=G("19:10:00"), reported_by="cab-r1",
        arrived_slot_no=3, arrived_at=G("19:12:00"),
        payload={"arrival_order": "first", "note": "第一只第3格实到"},
    )
    d.open_takeover_order("ord-ret-g3", "rep-g3", "cab-r1", at=G("19:14:00"))
    d.claim_takeover("ord-ret-g3", "op-cab", at=G("19:16:00"))
    d.sign_takeover("ord-ret-g3", "周岭本人 + 责任席 desk-duty",
                    "sig-real-g3-9c21", at=G("19:20:00"))
    v3 = d.compile_voucher("vch-g3", "ord-ret-g3", compiled_by="desk-duty", at=G("19:22:00"))
    rel3 = d.release_module("mod-g3", actor="wh-night", at=G("19:25:00"))
    out["voucher_g3"] = dict(v3)
    out["release_g3"] = rel3["release"]
    out["slot3_opened_at"] = G("19:25:00")

    # --- Student 乙 arrives first, on time, and consumes slot-3's tier -----
    d.check_in_booking("bk-yi", at=G("19:40:00"))
    d.sell_workbench_period("wp-yi", "wb-grid", "bk-yi",
                            G("19:40:00"), G("19:50:00"), grid_no=3)
    insp_yi = d.run_inspection(
        "bk-yi", at=G("19:45:00"), gauge_id="jg-01", result_id="insp-yi",
        outcome="pass",
        metrics={"module": "mod-g3", "tier": "tier-s3-1",
                 "synthetic_test": "all-channels-ok", "readings": [1.02, 0.98, 1.01]},
    )
    out["yi_result"] = dict(insp_yi)

    # --- The demo targets the same tier right after 乙: it is consumed ------
    d.check_in_booking("bk-demo", at=G("19:48:00"))
    _, demo_first_error = _catch(lambda: d.run_inspection("bk-demo", at=G("19:50:00")))
    out["demo_first_attempt_error"] = demo_first_error

    # --- Second module only reaches slot 4 later, then completes the chain -
    d.receive_return_report(
        "rep-g4", "mod-g4", received_at=G("20:10:00"), reported_by="cab-r1",
        arrived_slot_no=4, arrived_at=G("20:12:00"),
        payload={"arrival_order": "second", "note": "第二只第4格才到"},
    )
    d.open_takeover_order("ord-ret-g4", "rep-g4", "cab-r1", at=G("20:14:00"))
    d.claim_takeover("ord-ret-g4", "op-cab", at=G("20:16:00"))
    d.sign_takeover("ord-ret-g4", "吴桐本人 + 责任席 desk-duty",
                    "sig-real-g4-4b77", at=G("20:20:00"))
    v4 = d.compile_voucher("vch-g4", "ord-ret-g4", compiled_by="desk-duty", at=G("20:22:00"))
    rel4 = d.release_module("mod-g4", actor="wh-night", at=G("20:25:00"))
    out["voucher_g4"] = dict(v4)
    out["release_g4"] = rel4["release"]
    out["slot4_opened_at"] = G("20:25:00")

    # --- The deferred demo now runs in slot 4, only after it actually opens -
    d.sell_workbench_period("wp-demo", "wb-grid", "bk-demo",
                            G("20:30:00"), G("20:40:00"), grid_no=4)
    insp_demo = d.run_inspection(
        "bk-demo", at=G("20:35:00"), gauge_id="jg-02", result_id="insp-demo",
        outcome="pass",
        metrics={"module": "mod-g4", "tier": "tier-s4-1", "deferred_one_grid": True,
                 "synthetic_demo": "single-slot-ok"},
    )
    out["demo_result"] = dict(insp_demo)
    out["demo_booking"] = dict(d._row("bookings", "bk-demo"))

    # --- A third attempt to reuse slot-3's tier must be refused -------------
    d.submit_booking(
        "bk-probe-tier", "independent_demo", "demo-teacher", device_id="dev-grid",
        target_slot_no=3, window_start=G("19:00:00"), window_end=G("22:00:00"),
        defer_grids=0, at=G("20:38:00"), note="探针：同格档位二次使用",
    )
    d.check_in_booking("bk-probe-tier", at=G("20:40:00"))
    _, probe_error = _catch(lambda: d.run_inspection(
        "bk-probe-tier", at=G("20:41:00"), result_id="insp-probe"))
    out["tier_reuse_probe_error"] = probe_error

    out["plan_per_slot"] = d.plan_release("dev-grid", CONTRACT_PER_SLOT)
    out["plan_whole_set"] = d.plan_release("dev-grid", CONTRACT_WHOLE_SET)
    out["contract_comparison"] = d.contract_comparison("dev-grid")
    out["slot_trace"] = d.slot_trace()
    return out


# ---------------------------------------------------------------------------
# Scenario B: second device, two modules + next-shift reservations
# ---------------------------------------------------------------------------

NIGHT_MODULES: dict[str, dict[str, str | int]] = {
    "mod-n1": {
        "seq": 1, "serial": "SN-TM-NIGHT-01", "label": "夜班台第一只模组",
        "borrower": "borr-chen", "loan": "loan-n1", "origin": "ord-loan-n1",
        "loan_start": G("09:00:00"), "issued_slot": 21,
        "slot_id": "slot-07", "slot_no": 7,
        "report": "rep-n1", "order": "ord-ret-n1", "voucher": "vch-n1",
        "report_at": G("21:05:00"), "arrived_at": G("21:06:00"),
        "order_at": G("21:08:00"), "claim_at": G("21:10:00"),
        "sign_at": G("21:15:00"), "voucher_at": G("21:16:00"),
        "release_at": G("21:20:00"), "signer": "陈岸（原实际领用人）+ 责任席",
        "signature": "sig-real-n1-aa11",
    },
    "mod-n2": {
        "seq": 2, "serial": "SN-TM-NIGHT-02", "label": "夜班台第二只模组",
        "borrower": "borr-lin", "loan": "loan-n2", "origin": "ord-loan-n2",
        "loan_start": G("10:00:00"), "issued_slot": 22,
        "slot_id": "slot-08", "slot_no": 8,
        "report": "rep-n2", "order": "ord-ret-n2", "voucher": "vch-n2",
        "report_at": G("21:20:00"), "arrived_at": G("21:21:00"),
        "order_at": G("21:23:00"), "claim_at": G("21:24:00"),
        "sign_at": G("21:25:00"), "voucher_at": G("21:26:00"),
        "release_at": G("21:30:00"), "signer": "林渡（原实际领用人）+ 责任席",
        "signature": "sig-real-n2-bb22",
    },
}


def seed_night_base(d: GearDesk) -> dict[str, Any]:
    """Register the second device, its two modules, loans and next reservations."""
    d.add_person("borr-chen", "陈岸（夜班第一只模组领用人）", "borrower", at=G("08:30:00"))
    d.add_person("borr-lin", "林渡（夜班第二只模组领用人）", "borrower", at=G("08:31:00"))
    d.add_person("visitor-qian", "来客钱序（下班预约人甲）", "visitor",
                 permits=["pickup:module"], at=G("17:30:00"))
    d.add_person("visitor-sun", "来客孙和（下班预约人乙）", "visitor",
                 permits=["pickup:module"], at=G("17:31:00"))
    d.add_person("visitor-zhao", "来客赵六（预约但无领取许可）", "visitor",
                 permits=[], at=G("17:32:00"))
    d.add_person("op-cab2", "恢复柜 R2 收件员", "cabinet",
                 permits=["cabinet:intake"], at=G("17:40:00"))
    d.add_person("desk-duty2", "责任席夜班员", "responsibility_desk",
                 permits=["voucher:compile"], at=G("17:41:00"))
    d.add_person("wh-night2", "器材库夜班管理员 B", "warehouse",
                 permits=["warehouse:release", "pickup:decide"], at=G("17:42:00"))

    d.add_device("dev-night", "夜班双模组试验台·乙（另一台设备）",
                 "training_rig", at=G("08:00:00"))
    d.add_device("cab-r2", "夜间恢复柜 R2", "recovery_cabinet", at=G("08:00:00"))

    d.add_control_revision(
        "rev-night-v1", "dev-night", 1, "NIGHT_BASE", "2026-11-01T00:00:00",
        {"note": "旧版夜班管控"},
    )
    d.add_control_revision(
        "rev-night-v2", "dev-night", 2, "NIGHT_EVIDENCE_AND_PERMIT", G("20:00:00"),
        {"require_real_sign": True, "per_slot_release": True,
         "permission_reset": "sim_test", "pickup_requires_permit": True},
        note="20:00 启用：真实签收+凭件+按许可交付",
    )

    for mid, t in NIGHT_MODULES.items():
        d.add_module(mid, "dev-night", str(t["serial"]), str(t["label"]),
                      int(t["seq"]), at=G("08:05:00"))
        d.open_loan(str(t["loan"]), mid, str(t["borrower"]),
                    str(t["loan_start"]), G("23:30:00"),
                    origin_order_id=str(t["origin"]),
                    issued_slot_no=int(t["issued_slot"]), at=str(t["loan_start"]))
        d.register_slot(str(t["slot_id"]), int(t["slot_no"]), "rack-night-b",
                        at=G("08:00:00"))

    d.submit_booking(
        "res-night-1", "next_shift_pickup", "visitor-qian", device_id="dev-night",
        module_scope_id="mod-n1", window_start=G("21:30:00"), window_end=G("23:00:00"),
        at=G("18:00:00"), note="下班预约：钱序领取第一只模组（持 pickup:module）",
    )
    d.submit_booking(
        "res-night-2", "next_shift_pickup", "visitor-sun", device_id="dev-night",
        module_scope_id="mod-n2", window_start=G("21:30:00"), window_end=G("23:00:00"),
        at=G("18:05:00"), note="下班预约：孙和领取第二只模组（持 pickup:module）",
    )
    d.submit_booking(
        "res-night-3", "next_shift_pickup", "visitor-zhao", device_id="dev-night",
        module_scope_id="mod-n1", window_start=G("21:30:00"), window_end=G("23:00:00"),
        at=G("18:10:00"), note="下班预约：赵六（未授予领取许可）",
    )
    return {"device": "dev-night", "cabinet": "cab-r2"}


def intake_module(d: GearDesk, module_id: str) -> dict[str, str]:
    """Report -> takeover order -> claim (领单 only)."""
    t = NIGHT_MODULES[module_id]
    d.receive_return_report(
        str(t["report"]), module_id, received_at=str(t["report_at"]),
        reported_by="cab-r2", arrived_slot_no=int(t["slot_no"]),
        arrived_at=str(t["arrived_at"]),
        payload={"serial": t["serial"]},
    )
    d.open_takeover_order(str(t["order"]), str(t["report"]), "cab-r2",
                          at=str(t["order_at"]))
    d.claim_takeover(str(t["order"]), "op-cab2", at=str(t["claim_at"]))
    return {"report": str(t["report"]), "order": str(t["order"]),
            "slot_no": int(t["slot_no"])}


def complete_module_return(d: GearDesk, module_id: str, *,
                           actor: str = "wh-night2") -> dict[str, Any]:
    """Real sign -> responsibility voucher -> warehouse release/reset."""
    t = NIGHT_MODULES[module_id]
    d.sign_takeover(str(t["order"]), str(t["signer"]), str(t["signature"]),
                    at=str(t["sign_at"]))
    v = d.compile_voucher(str(t["voucher"]), str(t["order"]),
                          compiled_by="desk-duty2", at=str(t["voucher_at"]))
    rel = d.release_module(module_id, actor=actor, at=str(t["release_at"]),
                           contract=CONTRACT_PER_SLOT)
    return {"voucher": dict(v), "release": rel["release"]}


def build_claimed_checkpoint(d: GearDesk) -> None:
    """Fork point: both modules reported and the takeover orders claimed only."""
    seed_night_base(d)
    intake_module(d, "mod-n1")
    intake_module(d, "mod-n2")


def build_ready_checkpoint(d: GearDesk) -> None:
    """Fork point: both modules fully signed, vouchered and released."""
    build_claimed_checkpoint(d)
    complete_module_return(d, "mod-n1")
    complete_module_return(d, "mod-n2")


def apply_claim_only_mutation(d: GearDesk) -> dict[str, Any]:
    """Replace real sign with claim-only for module n2 -> scope must shrink."""
    # n1 completes the real sign + voucher but is not released yet when the
    # scope is computed, so the plan shows exactly what the contract permits.
    t1 = NIGHT_MODULES["mod-n1"]
    d.sign_takeover(str(t1["order"]), str(t1["signer"]), str(t1["signature"]),
                    at=str(t1["sign_at"]))
    d.compile_voucher(str(t1["voucher"]), str(t1["order"]),
                      compiled_by="desk-duty2", at=str(t1["voucher_at"]))

    plan_slot = d.plan_release("dev-night", CONTRACT_PER_SLOT)
    plan_whole = d.plan_release("dev-night", CONTRACT_WHOLE_SET)
    d.release_module("mod-n1", actor="wh-night2", at=str(t1["release_at"]),
                     contract=CONTRACT_PER_SLOT)

    # n2 stays at 领单 (claimed, never signed): the half-order transfers nothing.
    voucher_err = expect_gear_error(
        "VOUCHER_NOT_SIGNED",
        lambda: d.compile_voucher("vch-n2", "ord-ret-n2",
                                   compiled_by="desk-duty2", at=G("21:26:00")))
    release_err = expect_gear_error(
        "RELEASE_BLOCKED_NO_VOUCHER",
        lambda: d.release_module("mod-n2", actor="wh-night2", at=G("21:31:00"),
                                 contract=CONTRACT_PER_SLOT))

    # The per-slot contract still releases n1 independently; n2's slot stays shut.
    released_n1 = d.conn.execute(
        "SELECT 1 FROM release_records WHERE module_id='mod-n1'").fetchone() is not None
    released_n2 = d.conn.execute(
        "SELECT 1 FROM release_records WHERE module_id='mod-n2'").fetchone() is not None
    slot_n2 = d.conn.execute(
        "SELECT state, opened_at FROM slots WHERE slot_no=8").fetchone()

    result = {
        "mutation": "real_sign_replaced_by_claim_only",
        "voucher_error": voucher_err,
        "release_error": release_err,
        "plan_per_slot": plan_slot,
        "plan_whole_set": plan_whole,
        "released": {"mod-n1": released_n1, "mod-n2": released_n2},
        "slot_n2_state": dict(slot_n2),
        "releasable_scope": plan_slot["releasable_module_ids"],
        "closed_scope": [it["module_id"] for it in plan_slot["items"]
                         if not it["eligible_now"]],
        "delivery_allowed": False,
        "summary": (
            "把第二只模组的真实签收换成仅领单后，责任席编不出凭件（VOUCHER_NOT_SIGNED），"
            "器材库可释放范围只剩已真实签收的 mod-n1（第7格）；mod-n2 第8格保持 docked/未开放，"
            "试验权限不重置。分槽合同下早齐的一只先放，半单不转归属。"
        ),
    }
    return result


def apply_permit_revoked_mutation(d: GearDesk) -> dict[str, Any]:
    """Vouchers restored/valid; revoke only 钱序's pickup qual -> no delivery."""
    d.revoke_pickup_qualification(
        "visitor-qian", "演练：责任凭件仍有效，仅撤销同一来客的领取资质",
        at=G("21:35:00"), actor="器材库")

    qian_err = expect_gear_error(
        "PICKUP_PERMIT_REVOKED",
        lambda: d.deliver_pickup("res-night-1", at=G("21:38:00"), actor="wh-night2"))
    sun = d.deliver_pickup("res-night-2", at=G("21:40:00"), actor="wh-night2")
    zhao_err = expect_gear_error(
        "PICKUP_PERMIT_MISSING",
        lambda: d.deliver_pickup("res-night-3", at=G("21:42:00"), actor="wh-night2"))

    vouchers = d.conn.execute(
        "SELECT id, module_id, state FROM custody_vouchers ORDER BY id").fetchall()
    open_slots = d.conn.execute(
        "SELECT slot_no, state, opened_at FROM slots ORDER BY slot_no").fetchall()
    pickups = [dict(r) for r in d.conn.execute(
        "SELECT id, booking_id, person_id, module_id FROM pickup_records ORDER BY delivered_at")]
    attempts = [dict(r) for r in d.conn.execute(
        "SELECT booking_id, person_id, allowed, reason_code FROM pickup_attempts ORDER BY seq")]

    result = {
        "mutation": "revoke_same_visitor_pickup_qualification",
        "qian_error": qian_err,
        "sun_pickup": sun["pickup"]["id"],
        "zhao_error": zhao_err,
        "vouchers": [dict(v) for v in vouchers],
        "slots": [dict(s) for s in open_slots],
        "pickups": pickups,
        "attempts": attempts,
        "delivery_allowed": False,
        "summary": (
            "还原后的两份责任凭件均有效、两槽均已开放；但仅撤销来客钱序的领取资质后，"
            "其下班领取被 PICKUP_PERMIT_REVOKED 拒绝且无交付记录；持有效许可的孙和正常交付，"
            "从无许可的赵六被 PICKUP_PERMIT_MISSING 拒绝。谁能领下一班器材由器材库按各自许可决定。"
        ),
    }
    return result


def run_claim_only_branch(db_path: str | Path) -> dict[str, Any]:
    with GearDesk(db_path).reset() as d:
        build_claimed_checkpoint(d)
        result = apply_claim_only_mutation(d)
        d.record_replay_run(
            "gear-claim-only", "snapshots/gear-night-claimed.db",
            result["mutation"], result["plan_per_slot"], False, result["summary"],
            branch_db=str(db_path))
        result["branch_db"] = str(db_path)
    return result


def run_permit_revoked_branch(db_path: str | Path) -> dict[str, Any]:
    with GearDesk(db_path).reset() as d:
        build_ready_checkpoint(d)
        result = apply_permit_revoked_mutation(d)
        scope = d.plan_release("dev-night", CONTRACT_PER_SLOT)
        d.record_replay_run(
            "gear-permit-revoked", "snapshots/gear-night-ready.db",
            result["mutation"], scope, False, result["summary"], branch_db=str(db_path))
        result["branch_db"] = str(db_path)
    return result


def _snapshot_from_checkpoint(snap_path: Path, builder: Callable[[GearDesk], None]) -> Path:
    if snap_path.exists():
        snap_path.unlink()
    with GearDesk(snap_path).init_schema() as sd:
        builder(sd)
    return snap_path


def _rel(path: Path) -> str:
    try:
        return str(path.relative_to(ROOT))
    except ValueError:
        return str(path)


def run_demo(db_path: str | Path = ROOT / "data" / "gear.db") -> int:
    db_path = Path(db_path)
    base_dir = db_path.parent
    snap_dir = base_dir / "snapshots"
    replay_dir = base_dir / "replay"
    snap_dir.mkdir(parents=True, exist_ok=True)
    replay_dir.mkdir(parents=True, exist_ok=True)

    print("== 夜间训练器材交回：责任凭件 + 器材库分槽释放演练 ==")
    print(f"数据库：{db_path}（营业合同：{CONTRACT_PER_SLOT} = 分槽放行）\n")

    with GearDesk(db_path).reset() as d:
        grid = seed_grid_scenario(d)
        yi = grid["yi_result"]
        demo = grid["demo_result"]
        print("[场景 A] 同一台设备两只模组：第3格先到、第4格迟到；第3格只有一个检查档")
        print(f"  19:25 第3格开放（mod-g3 凭件 {grid['voucher_g3']['id']} 冻结 "
              f"{grid['voucher_g3']['revision_id']}#v{grid['voucher_g3']['revision_version']}）")
        print(f"  19:45 学员乙的付费预约 bk-yi 进入第 {yi['slot_no']} 格、"
              f"用档 {yi['tier_id']}（模组 {yi['module_id']}），结果 {yi['outcome']}")
        print(f"  19:50 演示首次请求：{grid['demo_first_attempt_error']}")
        print(f"  20:25 迟归槽第4格实际开放（mod-g4 凭件 {grid['voucher_g4']['id']}）")
        print(f"  20:35 推迟一格的独立单槽演示 bk-demo 进入第 {demo['slot_no']} 格、"
              f"用档 {demo['tier_id']}（模组 {demo['module_id']}），结果 {demo['outcome']}")
        print(f"  同格档位二次使用探针：{grid['tier_reuse_probe_error']}")
        cmp = grid["contract_comparison"]
        ps = cmp["per_slot"]; ws = cmp["whole_set"]
        early3 = ps.get("mod-g3", {}).get("opened_at", "?")
        gate4 = ws.get("mod-g4", {}).get("gate_opened_at", "?")
        print(f"  合同对照：分槽下第3格 {early3} 即可服务；整套合同要等最后凭件齐 "
              f"{gate4} 才统一开放 —— 本次选定【分槽放行】，并保留迟归槽未开放证据\n")

        print("[场景 B] 另一台设备 dev-night：两件归还资料 + 两个下班预约")
        seed_night_base(d)
        i1 = intake_module(d, "mod-n1")
        i2 = intake_module(d, "mod-n2")
        c1 = complete_module_return(d, "mod-n1")
        c2 = complete_module_return(d, "mod-n2")
        print(f"  mod-n1：报告 {i1['report']} -> 领单 {i1['order']} -> 真实签收 21:15 "
              f"-> 凭件 {c1['voucher']['id']} -> 21:20 第7格释放/权限重置")
        print(f"  mod-n2：报告 {i2['report']} -> 领单 {i2['order']} -> 真实签收 21:25 "
              f"-> 凭件 {c2['voucher']['id']} -> 21:30 第8格释放/权限重置")

        qian = d.deliver_pickup("res-night-1", at=G("21:40:00"), actor="wh-night2")
        sun = d.deliver_pickup("res-night-2", at=G("21:45:00"), actor="wh-night2")
        print(f"  21:40 钱序（持 pickup:module）领取 mod-n1 -> {qian['pickup']['id']}")
        print(f"  21:45 孙和（持 pickup:module）领取 mod-n2 -> {sun['pickup']['id']}")
        zhao_err = expect_gear_error(
            "PICKUP_PERMIT_MISSING",
            lambda: d.deliver_pickup("res-night-3", at=G("21:50:00"), actor="wh-night2"))
        print(f"  赵六无许可：{zhao_err.split(':')[0]}（{zhao_err.split(': ', 1)[-1]}）")

        dup_err = expect_gear_error(
            "DUPLICATE_RETURN_CLOSED",
            lambda: d.receive_return_report(
                "rep-n1-dup", "mod-n1", received_at=G("21:55:00"),
                reported_by="cab-r2", payload={"repeat": True}))
        print(f"  21:55 第二次上报同一实物 mod-n1：{dup_err.split(':')[0]}；"
              "凭件/释放/交付记录均未增加\n")

        # --- Forks from the same kind of checkpoint, persisted as databases ---
        claimed_snap = _snapshot_from_checkpoint(
            snap_dir / "gear-night-claimed.db", build_claimed_checkpoint)
        ready_snap = _snapshot_from_checkpoint(
            snap_dir / "gear-night-ready.db", build_ready_checkpoint)

        co_branch = replay_dir / "gear-claim-only.db"
        if co_branch.exists():
            co_branch.unlink()
        shutil.copyfile(claimed_snap, co_branch)
        with GearDesk(co_branch) as bd:
            co = apply_claim_only_mutation(bd)
            bd.record_replay_run(
                "gear-claim-only", _rel(claimed_snap), co["mutation"],
                co["plan_per_slot"], False, co["summary"], branch_db=_rel(co_branch))
        d.record_replay_run(
            "gear-claim-only", _rel(claimed_snap), co["mutation"],
            co["plan_per_slot"], False, co["summary"], branch_db=_rel(co_branch))
        print("[重放 1] gear-claim-only：真签收换成仅领单")
        print(f"  凭件拦截：{co['voucher_error'].split(':')[0]}；"
              f"释放拦截：{co['release_error'].split(':')[0]}")
        print(f"  可释放范围={co['releasable_scope']}；仍关闭槽={co['closed_scope']}；"
              f"mod-n2 槽态={co['slot_n2_state']}\n")

        pr_branch = replay_dir / "gear-permit-revoked.db"
        if pr_branch.exists():
            pr_branch.unlink()
        shutil.copyfile(ready_snap, pr_branch)
        with GearDesk(pr_branch) as bd:
            pr = apply_permit_revoked_mutation(bd)
            scope_ready = bd.plan_release("dev-night", CONTRACT_PER_SLOT)
            bd.record_replay_run(
                "gear-permit-revoked", _rel(ready_snap), pr["mutation"],
                scope_ready, False, pr["summary"], branch_db=_rel(pr_branch))
        d.record_replay_run(
            "gear-permit-revoked", _rel(ready_snap), pr["mutation"],
            {"contract": CONTRACT_PER_SLOT,
             "vouchers_valid": len(pr["vouchers"]),
             "open_slots": [s["slot_no"] for s in pr["slots"] if s["state"] == "open"],
             "revoked_visitor": "visitor-qian",
             "deliveries": pr["pickups"]},
            False, pr["summary"], branch_db=_rel(pr_branch))
        print("[重放 2] gear-permit-revoked：凭件还原有效，仅撤同一来客领取资质")
        print(f"  钱序交付：{pr['qian_error'].split(':')[0]}；"
              f"孙和交付成功：{pr['sun_pickup']}；赵六：{pr['zhao_error'].split(':')[0]}")
        print(f"  分支库：{_rel(pr_branch)}\n")

        problems = d.verify()
        if problems:
            print("校验失败：")
            for p in problems:
                print(" -", p)
            return 1

        print("== 记录链抽查（mod-g4 迟归槽） ==")
        chain = d.chain("mod-g4")
        print(f"  槽位：{[(s['slot_no'], s['state'], s['opened_at']) for s in chain['slots']]}")
        print(f"  接管单：{[(o['id'], o['state'], o['sign_kind'], o['signed_at']) for o in chain['takeover_orders']]}")
        print(f"  凭件：{[(v['id'], v['revision_id'], v['revision_version']) for v in chain['vouchers']]}")
        print(f"  实际结果：{[(r['id'], r['booking_id'], r['slot_no'], r['ran_at'], r['outcome']) for r in chain['inspection_results']]}")

        print("\n== 可复查命令 ==")
        print("  ./gear status")
        print("  ./gear verify")
        print("  ./gear chain mod-g4")
        print("  ./gear replays")
        print("  python3 -m unittest discover -s tests -v")
    return 0
