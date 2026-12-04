"""Tests for the night training-equipment return / warehouse release system.

Covers the two tabletop narratives from the task brief and every hard rule:
real sign-off vs claim-only, expired loan periods, frozen control revisions,
per-slot contract and late-slot opening proof, single-tier uniqueness,
overdue rebooking, duplicate physical reports, and permit-gated delivery.
"""

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import gear_scenarios as gs  # noqa: E402
from gear_desk import (  # noqa: E402
    CONTRACT_PER_SLOT,
    CONTRACT_WHOLE_SET,
    GearDesk,
    GearError,
)


class GearScenarioTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Path(self.tmp.name) / "gear.db"
        self.desk = GearDesk(self.db).reset()

    def tearDown(self) -> None:
        self.desk.close()
        self.tmp.cleanup()

    # ---- Scenario A: slots 3/4 and the single inspection tier -------------

    def test_grid_booking_allocation_and_late_slot_opening(self) -> None:
        out = gs.seed_grid_scenario(self.desk)

        # Student 乙 (first to arrive, on time) enters slot 3 and consumes
        # the unique tier there with the first module.
        yi = out["yi_result"]
        self.assertEqual(yi["booking_id"], "bk-yi")
        self.assertEqual(yi["slot_no"], 3)
        self.assertEqual(yi["tier_id"], "tier-s3-1")
        self.assertEqual(yi["module_id"], "mod-g3")
        self.assertEqual(yi["ran_at"], gs.G("19:45:00"))
        self.assertEqual(yi["outcome"], "pass")

        # The demo's first attempt at 19:50 is refused because slot 4 is shut.
        self.assertIn("SLOT_NOT_OPEN", out["demo_first_attempt_error"])
        self.assertIn("第 4 格", out["demo_first_attempt_error"])

        # After the second module's real chain completes at 20:25 the deferred
        # demo runs in slot 4 with the second module.
        demo = out["demo_result"]
        self.assertEqual(demo["booking_id"], "bk-demo")
        self.assertEqual(demo["slot_no"], 4)
        self.assertEqual(demo["tier_id"], "tier-s4-1")
        self.assertEqual(demo["module_id"], "mod-g4")
        self.assertEqual(demo["ran_at"], gs.G("20:35:00"))
        self.assertGreaterEqual(demo["ran_at"], out["slot4_opened_at"])
        self.assertEqual(out["demo_booking"]["state"], "fulfilled")
        self.assertEqual(out["demo_booking"]["assigned_slot_no"], 4)
        self.assertEqual(out["demo_booking"]["defer_used"], 1)

        # The same slot-3 tier can never be used twice in the same grid.
        self.assertIn("TIER_ALREADY_USED_IN_SLOT", out["tier_reuse_probe_error"])
        tier3 = self.desk.conn.execute(
            "SELECT consumed_by_booking_id, consumed_at FROM inspection_tiers WHERE id='tier-s3-1'"
        ).fetchone()
        self.assertEqual(tier3["consumed_by_booking_id"], "bk-yi")
        n_results_t3 = self.desk.conn.execute(
            "SELECT COUNT(*) c FROM inspection_results WHERE tier_id='tier-s3-1'"
        ).fetchone()["c"]
        self.assertEqual(n_results_t3, 1)

        # Physical slot opening times are recorded and traceable.
        trace = {(r["slot_no"]): r for r in out["slot_trace"]}
        self.assertEqual(trace[3]["slot_state"], "open")
        self.assertEqual(trace[3]["opened_at"], gs.G("19:25:00"))
        self.assertEqual(trace[4]["slot_state"], "open")
        self.assertEqual(trace[4]["opened_at"], gs.G("20:25:00"))
        self.assertEqual(trace[4]["result_booking"], "bk-demo")

        # Vouchers froze the revision effective at sign time (v2, 18:00).
        for vid in ("vch-g3", "vch-g4"):
            v = self.desk.conn.execute(
                "SELECT revision_id, revision_version FROM custody_vouchers WHERE id=?",
                (vid,),
            ).fetchone()
            self.assertEqual((v["revision_id"], v["revision_version"]),
                             ("rev-grid-v2", 2))

        # Contract choice is recorded and the comparison is record-based.
        cmp = out["contract_comparison"]
        self.assertEqual(cmp["per_slot"]["mod-g3"]["opened_at"], gs.G("19:25:00"))
        self.assertEqual(cmp["whole_set"]["mod-g4"]["gate_opened_at"], gs.G("20:22:00"))
        self.assertEqual(self.desk.get_contract(), CONTRACT_PER_SLOT)

        self.assertEqual(self.desk.verify(), [])

        # Restart persistence: a fresh connection sees every fact.
        with GearDesk(self.db) as reopened:
            self.assertEqual(reopened.verify(), [])
            chain4 = reopened.chain("mod-g4")
            self.assertEqual(chain4["slots"][0]["opened_at"], gs.G("20:25:00"))
            self.assertEqual(chain4["inspection_results"][0]["booking_id"], "bk-demo")

    def test_overdue_paid_reservation_must_rebook_and_keeps_tier_free(self) -> None:
        d = self.desk
        d.add_person("stu-late", "迟到学员", "student",
                     permits=["booking:single_module_grid"], at=gs.G("16:00:00"))
        d.add_device("dev-late", "逾期测试台", "training_rig", at=gs.G("08:00:00"))
        d.add_module("mod-late", "dev-late", "SN-LATE-01", "模组", 1, at=gs.G("08:01:00"))
        d.register_slot("slot-9", 9, "rack", at=gs.G("08:00:00"))
        d.add_tier("tier-s9", 9, "检查档", gauge_id=None)
        d.submit_booking(
            "bk-late", "paid_single_module", "stu-late", device_id="dev-late",
            module_scope_id="mod-late", target_slot_no=9,
            window_start=gs.G("18:00:00"), window_end=gs.G("19:00:00"),
            paid=True, amount_cents=1000, paid_at=gs.G("17:00:00"),
            at=gs.G("17:00:00"))

        with self.assertRaises(GearError) as ctx:
            d.check_in_booking("bk-late", at=gs.G("19:30:00"))
        self.assertIn("BOOKING_OVERDUE_REBOOK", str(ctx.exception))
        state = d.conn.execute(
            "SELECT state, last_error_code FROM bookings WHERE id='bk-late'").fetchone()
        self.assertEqual(state["state"], "lapsed_overdue")
        self.assertEqual(state["last_error_code"], "BOOKING_OVERDUE_REBOOK")
        # The tier was never consumed by the lapsed reservation.
        tier = d.conn.execute(
            "SELECT consumed_at FROM inspection_tiers WHERE id='tier-s9'").fetchone()
        self.assertIsNone(tier["consumed_at"])

    def test_expired_loan_cannot_be_retroactively_signed_into_a_voucher(self) -> None:
        d = self.desk
        d.add_person("borr-exp", "过期借用人", "borrower", at=gs.G("08:00:00"))
        d.add_device("dev-exp", "过期借期测试台", "training_rig", at=gs.G("08:00:00"))
        d.add_device("cab-exp", "恢复柜 X", "recovery_cabinet", at=gs.G("08:00:00"))
        d.add_module("mod-exp", "dev-exp", "SN-EXP-01", "模组", 1, at=gs.G("08:01:00"))
        d.add_control_revision("rev-exp-v1", "dev-exp", 1, "BASE", gs.G("08:00:00"), {})
        # Loan due at 20:00; the real sign only happens at 20:30.
        d.open_loan("loan-exp", "mod-exp", "borr-exp", gs.G("09:00:00"),
                    gs.G("20:00:00"), origin_order_id="ord-loan-exp",
                    at=gs.G("09:00:00"))
        d.register_slot("slot-10", 10, "rack", at=gs.G("08:00:00"))
        d.receive_return_report("rep-exp", "mod-exp", received_at=gs.G("20:20:00"),
                                arrived_slot_no=10, arrived_at=gs.G("20:21:00"))
        d.open_takeover_order("ord-ret-exp", "rep-exp", "cab-exp", at=gs.G("20:22:00"))
        d.claim_takeover("ord-ret-exp", "op", at=gs.G("20:24:00"))
        d.sign_takeover("ord-ret-exp", "borr-exp", "sig-exp", at=gs.G("20:30:00"))

        with self.assertRaises(GearError) as ctx:
            d.compile_voucher("vch-exp", "ord-ret-exp", at=gs.G("20:31:00"))
        self.assertIn("LOAN_PERIOD_EXPIRED", str(ctx.exception))
        # A later supplementary sign/compile still cannot retroactively validate.
        with self.assertRaises(GearError):
            d.compile_voucher("vch-exp-2", "ord-ret-exp", at=gs.G("21:00:00"))
        self.assertIsNone(d.conn.execute(
            "SELECT 1 FROM custody_vouchers WHERE order_id='ord-ret-exp'").fetchone())
        with self.assertRaises(GearError) as ctx2:
            d.release_module("mod-exp", at=gs.G("21:05:00"))
        self.assertIn("RELEASE_BLOCKED_NO_VOUCHER", str(ctx2.exception))
        self.assertEqual(d.verify(), [])

    def test_voucher_freezes_revision_effective_at_sign_only(self) -> None:
        d = self.desk
        d.add_person("p", "人", "borrower", at=gs.G("08:00:00"))
        d.add_device("dev-r", "修订测试台", "training_rig", at=gs.G("08:00:00"))
        d.add_device("cab-r", "柜", "recovery_cabinet", at=gs.G("08:00:00"))
        d.add_module("mod-r", "dev-r", "SN-R-1", "模组", 1, at=gs.G("08:01:00"))
        d.add_control_revision("rev-r-1", "dev-r", 1, "V1", gs.G("18:00:00"), {})
        d.open_loan("loan-r", "mod-r", "p", gs.G("08:00:00"), gs.G("23:00:00"),
                    origin_order_id="ord-loan-r", at=gs.G("08:00:00"))
        d.register_slot("slot-11", 11, "rack", at=gs.G("08:00:00"))
        d.receive_return_report("rep-r", "mod-r", received_at=gs.G("19:00:00"),
                                arrived_slot_no=11)
        d.open_takeover_order("ord-r", "rep-r", "cab-r", at=gs.G("19:01:00"))
        d.claim_takeover("ord-r", "op", at=gs.G("19:02:00"))
        d.sign_takeover("ord-r", "p", "sig", at=gs.G("19:05:00"))
        v = d.compile_voucher("vch-r", "ord-r", at=gs.G("19:06:00"))
        self.assertEqual(v["revision_id"], "rev-r-1")
        # A newer revision published after sign must not rewrite the voucher.
        d.add_control_revision("rev-r-2", "dev-r", 2, "V2", gs.G("19:30:00"), {})
        again = d.compile_voucher("vch-r", "ord-r", at=gs.G("19:40:00"))
        self.assertEqual(again["revision_id"], "rev-r-1")
        self.assertEqual(d.verify(), [])

    # ---- Scenario B: second device, full happy path -----------------------

    def test_night_happy_path_release_pickup_chain_and_duplicate_report(self) -> None:
        d = self.desk
        gs.seed_night_base(d)
        gs.intake_module(d, "mod-n1")
        gs.intake_module(d, "mod-n2")
        c1 = gs.complete_module_return(d, "mod-n1")
        c2 = gs.complete_module_return(d, "mod-n2")
        self.assertEqual(c1["voucher"]["revision_version"], 2)
        self.assertEqual(c2["voucher"]["revision_version"], 2)

        qian = d.deliver_pickup("res-night-1", at=gs.G("21:40:00"))
        sun = d.deliver_pickup("res-night-2", at=gs.G("21:45:00"))
        self.assertEqual(qian["pickup"]["person_id"], "visitor-qian")
        self.assertEqual(sun["pickup"]["person_id"], "visitor-sun")

        # A reservation without any pickup permit is refused at delivery.
        with self.assertRaises(GearError) as ctx:
            d.deliver_pickup("res-night-3", at=gs.G("21:50:00"))
        self.assertIn("PICKUP_PERMIT_MISSING", str(ctx.exception))

        # Trace the original order actually linked to the voucher/delivery.
        chain = d.chain("mod-n1")
        self.assertEqual(chain["origin_order"]["id"], "ord-loan-n1")
        self.assertEqual(chain["origin_order"]["old_device_id"], "dev-night")
        self.assertEqual(chain["takeover_orders"][0]["old_device_id"], "dev-night")
        self.assertEqual(chain["vouchers"][0]["old_device_id"], "dev-night")
        self.assertEqual(chain["pickup_records"][0]["person_id"], "visitor-qian")

        # Second report of the same physical item after surrender is rejected
        # and must not reopen permission or add records.
        counts_before = {
            "custody_vouchers": d.conn.execute("SELECT COUNT(*) c FROM custody_vouchers").fetchone()["c"],
            "release_records": d.conn.execute("SELECT COUNT(*) c FROM release_records").fetchone()["c"],
            "return_records": d.conn.execute("SELECT COUNT(*) c FROM return_records").fetchone()["c"],
            "pickup_records": d.conn.execute("SELECT COUNT(*) c FROM pickup_records").fetchone()["c"],
        }
        with self.assertRaises(GearError) as ctx2:
            d.receive_return_report("rep-n1-dup", "mod-n1",
                                    received_at=gs.G("21:55:00"))
        self.assertIn("DUPLICATE_RETURN_CLOSED", str(ctx2.exception))
        for table, n in counts_before.items():
            actual = d.conn.execute(f"SELECT COUNT(*) c FROM {table}").fetchone()["c"]
            self.assertEqual(actual, n, table)
        state_n1 = d.conn.execute(
            "SELECT test_permission_state FROM modules WHERE id='mod-n1'").fetchone()[0]
        self.assertEqual(state_n1, "next_shift_held")

        # Re-uploading the exact same report id is idempotent.
        same = d.receive_return_report("rep-n1", "mod-n1", received_at=gs.G("21:05:00"))
        self.assertEqual(same["id"], "rep-n1")

        self.assertEqual(d.verify(), [])

    def test_claim_only_mutation_shrinks_releasable_scope(self) -> None:
        branch = Path(self.tmp.name) / "claim-only.db"
        result = gs.run_claim_only_branch(branch)
        self.assertEqual(result["releasable_scope"], ["mod-n1"])
        self.assertEqual(result["closed_scope"], ["mod-n2"])
        self.assertTrue(result["released"]["mod-n1"])
        self.assertFalse(result["released"]["mod-n2"])
        self.assertEqual(result["slot_n2_state"]["state"], "docked")
        self.assertIsNone(result["slot_n2_state"]["opened_at"])
        self.assertIn("VOUCHER_NOT_SIGNED", result["voucher_error"])
        self.assertIn("RELEASE_BLOCKED_NO_VOUCHER", result["release_error"])
        # Under the whole-set contract the half-completed device opens nothing.
        self.assertEqual(result["plan_whole_set"]["releasable_module_ids"], [])

        with GearDesk(branch) as bd:
            self.assertEqual(bd.verify(), [])
            self.assertIsNotNone(bd.conn.execute(
                "SELECT 1 FROM custody_vouchers WHERE id='vch-n1'").fetchone())
            self.assertIsNone(bd.conn.execute(
                "SELECT 1 FROM custody_vouchers WHERE id='vch-n2'").fetchone())
            self.assertIsNotNone(bd.conn.execute(
                "SELECT 1 FROM release_records WHERE module_id='mod-n1'").fetchone())
            self.assertIsNone(bd.conn.execute(
                "SELECT 1 FROM release_records WHERE module_id='mod-n2'").fetchone())
            order_n2 = bd.conn.execute(
                "SELECT state, sign_kind FROM takeover_orders WHERE id='ord-ret-n2'").fetchone()
            self.assertEqual((order_n2["state"], order_n2["sign_kind"]), ("claimed", None))

    def test_permit_revocation_blocks_delivery_even_with_valid_voucher(self) -> None:
        branch = Path(self.tmp.name) / "permit-revoked.db"
        result = gs.run_permit_revoked_branch(branch)
        self.assertIn("PICKUP_PERMIT_REVOKED", result["qian_error"])
        self.assertEqual(result["sun_pickup"], "pick-res-night-2")
        self.assertIn("PICKUP_PERMIT_MISSING", result["zhao_error"])
        self.assertEqual(len(result["vouchers"]), 2)
        self.assertTrue(all(v["state"] == "valid" for v in result["vouchers"]))
        self.assertEqual(
            sorted(s["slot_no"] for s in result["slots"] if s["state"] == "open"), [7, 8])
        delivered = {p["booking_id"] for p in result["pickups"]}
        self.assertEqual(delivered, {"res-night-2"})
        denied = {(a["booking_id"], a["allowed"], a["reason_code"])
                  for a in result["attempts"] if a["allowed"] == 0}
        self.assertIn(("res-night-1", 0, "PICKUP_PERMIT_REVOKED"), denied)
        self.assertIn(("res-night-3", 0, "PICKUP_PERMIT_MISSING"), denied)

        with GearDesk(branch) as bd:
            self.assertEqual(bd.verify(), [])
            qian_pickup = bd.conn.execute(
                "SELECT 1 FROM pickup_records WHERE booking_id='res-night-1'").fetchone()
            self.assertIsNone(qian_pickup)
            qian_person = bd.conn.execute(
                "SELECT pickup_revoked_at FROM people WHERE id='visitor-qian'").fetchone()
            self.assertIsNotNone(qian_person["pickup_revoked_at"])
            # The revoked visitor's module is still physically released/reset.
            n1 = bd.conn.execute(
                "SELECT test_permission_state FROM modules WHERE id='mod-n1'").fetchone()[0]
            self.assertEqual(n1, "warehouse_reset")

    def test_whole_set_contract_blocks_early_release_when_sibling_incomplete(self) -> None:
        d = self.desk
        gs.seed_night_base(d)
        gs.intake_module(d, "mod-n1")
        gs.intake_module(d, "mod-n2")
        # n1 has a real voucher only; n2 is still claim-only.
        t1 = gs.NIGHT_MODULES["mod-n1"]
        d.sign_takeover(str(t1["order"]), str(t1["signer"]), str(t1["signature"]),
                        at=str(t1["sign_at"]))
        d.compile_voucher(str(t1["voucher"]), str(t1["order"]), at=str(t1["voucher_at"]))

        d.set_contract(CONTRACT_WHOLE_SET)
        with self.assertRaises(GearError) as ctx:
            d.release_module("mod-n1", at=gs.G("21:20:00"))
        self.assertIn("WHOLE_SET_NOT_COMPLETE", str(ctx.exception))
        self.assertIsNone(d.conn.execute(
            "SELECT 1 FROM release_records WHERE module_id='mod-n1'").fetchone())
        # Switching back to the chosen per-slot contract releases n1 alone.
        d.set_contract(CONTRACT_PER_SLOT)
        rel = d.release_module("mod-n1", at=gs.G("21:20:00"))
        self.assertFalse(rel["already_released"])
        self.assertEqual(d.conn.execute(
            "SELECT state FROM slots WHERE slot_no=7").fetchone()["state"], "open")

    # ---- End-to-end demo + CLI --------------------------------------------

    def test_run_demo_writes_and_persists_all_artifacts(self) -> None:
        demo_db = Path(self.tmp.name) / "nested" / "gear.db"
        rc = gs.run_demo(demo_db)
        self.assertEqual(rc, 0)
        for rel in ("snapshots/gear-night-claimed.db",
                    "snapshots/gear-night-ready.db",
                    "replay/gear-claim-only.db",
                    "replay/gear-permit-revoked.db"):
            self.assertTrue((demo_db.parent / rel).exists(), rel)
        with GearDesk(demo_db) as d:
            self.assertEqual(d.verify(), [])
            runs = {r["id"]: r for r in d.replay_runs()}
            self.assertEqual(set(runs), {"gear-claim-only", "gear-permit-revoked"})
            self.assertEqual(runs["gear-claim-only"]["delivery_allowed"], 0)
            self.assertEqual(runs["gear-permit-revoked"]["delivery_allowed"], 0)

    def test_cli_verify_and_status_on_demo_db(self) -> None:
        import gear_desk
        demo_db = Path(self.tmp.name) / "cli" / "gear.db"
        self.assertEqual(gear_desk.main(["demo", "--db", str(demo_db)]), 0)
        self.assertEqual(gear_desk.main(["verify", "--db", str(demo_db)]), 0)
        # A rule violation through the CLI exits with code 2 and a code.
        rc = gear_desk.main(["order-sign", "ord-does-not-exist",
                             "--signer", "x", "--db", str(demo_db)])
        self.assertEqual(rc, 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
