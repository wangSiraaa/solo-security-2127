#!/usr/bin/env python3
"""Night-shift training-equipment return counter (训练器材夜间交回柜台).

Standard library only + SQLite.  The system models three responsibilities that
the tabletop scenario keeps separate:

* 恢复柜 / 责任席 (``GearDesk`` intake + vouchers): a returned module only
  transfers custody when the takeover order has a *real* sign-off (not merely
  a claimed order).  The voucher freezes the original order's actual old/new
  machine links, the managed loan segment that is current at sign time, and
  the control revision already effective at sign time.  Expired loan segments
  can never be validated by a later supplementary signature.
* 器材库 (warehouse release): physical slots (实物槽号), on-site gauges
  (现场检具), sold workbench periods (工作台已售时段) and the actual recipient
  drive physical release, simulation-test permission reset and return records.
  The chosen business contract is **per-slot release** (``per_slot``): each
  module is released independently once its own voucher is complete, so the
  early slot can serve the next shift while the late slot is provably still
  closed.  A whole-set policy is implemented as well for the contract
  comparison.
* 领取资质 (pickup permits): the warehouse decides who may collect next-shift
  equipment from each person's own permits.  A valid voucher never overrides a
  revoked or missing pickup qualification.

Every rejected rule is written to ``audit_events``; every committed fact is in
SQLite and survives restart.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent
DEFAULT_DB = Path(os.environ.get("GEAR_DB", ROOT / "data" / "gear.db"))
SCHEMA_VERSION = 1

#: The business contract selected for this night's operation: release each
#: physical slot as soon as that module's responsibility voucher is complete.
CONTRACT_PER_SLOT = "per_slot"
CONTRACT_WHOLE_SET = "whole_set"
ACTIVE_CONTRACT = CONTRACT_PER_SLOT

# Required pickup permit for next-shift equipment handover.
PERMIT_PICKUP_MODULE = "pickup:module"
PERMIT_BOOK_SINGLE_GRID = "booking:single_module_grid"
PERMIT_DEMO_SINGLE_SLOT = "demo:single_slot"


class GearError(Exception):
    """A rule violation whose code/message is safe to show at the counter."""

    def __init__(self, code: str, message: str = "") -> None:
        self.code = code
        super().__init__(f"{code}: {message or code}")


def ts(at: str | None = None) -> str:
    if at:
        return at
    if os.environ.get("GEAR_NOW"):
        return os.environ["GEAR_NOW"]
    return datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0).isoformat()


def jdumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def jloads(value: str | None, default: Any = None) -> Any:
    if not value:
        return default
    return json.loads(value)


def fingerprint(payload: dict[str, Any], prefix: str = "fp") -> str:
    digest = hashlib.sha256(jdumps(payload).encode("utf-8")).hexdigest()[:16]
    return f"{prefix}-{digest}"


SCHEMA = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS people (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    role TEXT NOT NULL,                 -- borrower/student/demo_operator/visitor/cabinet/responsibility_desk/warehouse
    permits_json TEXT NOT NULL DEFAULT '[]',
    pickup_revoked_at TEXT,
    pickup_revoke_reason TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS devices (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    role TEXT NOT NULL,                 -- training_rig / recovery_cabinet / warehouse_rack
    created_at TEXT NOT NULL
);

-- A training device (台) carries two synthetic test modules (模组).
CREATE TABLE IF NOT EXISTS modules (
    id TEXT PRIMARY KEY,
    device_id TEXT NOT NULL REFERENCES devices(id),   -- 原单实际关联的旧机（训练台）
    serial TEXT NOT NULL UNIQUE,                      -- 实物唯一标识
    label TEXT NOT NULL,
    seq INTEGER NOT NULL,                             -- 第一只 / 第二只
    test_permission_state TEXT NOT NULL DEFAULT 'not_managed',
        -- not_managed / loaned_borrower / warehouse_reset / next_shift_held
    created_at TEXT NOT NULL
);

-- Segments of managed borrowing (受管借期); a module can have several.
CREATE TABLE IF NOT EXISTS loan_periods (
    id TEXT PRIMARY KEY,
    module_id TEXT NOT NULL REFERENCES modules(id),
    borrower_id TEXT NOT NULL REFERENCES people(id),
    segment_no INTEGER NOT NULL DEFAULT 1,
    started_at TEXT NOT NULL,
    due_at TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'active',            -- active/closed/expired
    created_at TEXT NOT NULL
);

-- 原交领回单：训练馆开出的原始单据，实际关联旧机（训练台）、模组与借期。
CREATE TABLE IF NOT EXISTS origin_orders (
    id TEXT PRIMARY KEY,
    module_id TEXT NOT NULL REFERENCES modules(id),
    borrower_id TEXT NOT NULL REFERENCES people(id),
    loan_period_id TEXT NOT NULL REFERENCES loan_periods(id),
    old_device_id TEXT NOT NULL REFERENCES devices(id),
    issued_slot_no INTEGER,
    state TEXT NOT NULL DEFAULT 'loaned',            -- loaned/returned
    issued_at TEXT NOT NULL
);

-- 管控修订；凭件只冻结签收时刻已经生效的那一版。
CREATE TABLE IF NOT EXISTS control_revisions (
    id TEXT PRIMARY KEY,
    device_id TEXT REFERENCES devices(id),           -- NULL = 全馆通用
    version INTEGER NOT NULL,
    code TEXT NOT NULL,
    effective_at TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    payload_json TEXT NOT NULL DEFAULT '{}',
    note TEXT,
    UNIQUE (device_id, version)
);

-- 恢复柜收到的归还资料上报；同一实物的第二次完成后上报被拒绝。
CREATE TABLE IF NOT EXISTS return_reports (
    id TEXT PRIMARY KEY,
    module_id TEXT NOT NULL REFERENCES modules(id),
    physical_uid TEXT NOT NULL,
    reported_by TEXT,
    payload_json TEXT,
    received_at TEXT NOT NULL
);

-- 接管单（交回接管）。issued=已开单；claimed=只领到接管单；signed=真实签收完成。
CREATE TABLE IF NOT EXISTS takeover_orders (
    id TEXT PRIMARY KEY,
    report_id TEXT NOT NULL REFERENCES return_reports(id),
    origin_order_id TEXT NOT NULL REFERENCES origin_orders(id),
    module_id TEXT NOT NULL REFERENCES modules(id),
    old_device_id TEXT NOT NULL REFERENCES devices(id),  -- 必须与原单实际关联一致
    new_device_id TEXT NOT NULL REFERENCES devices(id),  -- 接收的恢复柜（新机/受管端点）
    state TEXT NOT NULL DEFAULT 'issued',
        -- issued/claimed/signed
    claim_actor TEXT,
    claimed_at TEXT,
    signer TEXT,
    signature TEXT,
    sign_kind TEXT,                    -- real（真实签认）；仅领单时为 NULL
    signed_at TEXT,
    basis_hash TEXT,
    created_at TEXT NOT NULL
);

-- 责任席编成的责任凭件：每只模组目前属于哪一段受管借期。
CREATE TABLE IF NOT EXISTS custody_vouchers (
    id TEXT PRIMARY KEY,
    order_id TEXT NOT NULL UNIQUE REFERENCES takeover_orders(id),
    origin_order_id TEXT NOT NULL,
    module_id TEXT NOT NULL,
    borrower_id TEXT NOT NULL,
    loan_period_id TEXT NOT NULL,
    old_device_id TEXT NOT NULL,
    new_device_id TEXT NOT NULL,
    revision_id TEXT NOT NULL REFERENCES control_revisions(id),
    revision_version INTEGER NOT NULL,
    signed_at TEXT NOT NULL,
    evidence_json TEXT NOT NULL,
    fingerprint TEXT NOT NULL UNIQUE,
    state TEXT NOT NULL DEFAULT 'valid',             -- valid/revoked
    compiled_by TEXT NOT NULL,
    compiled_at TEXT NOT NULL
);

-- 器材库实物槽号（柜格）。
CREATE TABLE IF NOT EXISTS slots (
    id TEXT PRIMARY KEY,
    slot_no INTEGER NOT NULL UNIQUE,
    rack_id TEXT NOT NULL,
    module_id TEXT REFERENCES modules(id),
    state TEXT NOT NULL DEFAULT 'empty',            -- empty/docked/open
    arrived_at TEXT,
    opened_at TEXT,
    updated_at TEXT NOT NULL
);

-- 现场检具。
CREATE TABLE IF NOT EXISTS gauges (
    id TEXT PRIMARY KEY,
    label TEXT NOT NULL,
    calibration_until TEXT,
    state TEXT NOT NULL DEFAULT 'ok'
);

-- 槽内检查档；同一格的同一档容量为 1，用过即不得在同一格再用。
CREATE TABLE IF NOT EXISTS inspection_tiers (
    id TEXT PRIMARY KEY,
    slot_no INTEGER NOT NULL REFERENCES slots(slot_no),
    name TEXT NOT NULL,
    capacity INTEGER NOT NULL DEFAULT 1,
    gauge_id TEXT REFERENCES gauges(id),
    consumed_by_booking_id TEXT,
    consumed_at TEXT,
    UNIQUE (slot_no, name)
);

CREATE TABLE IF NOT EXISTS workbenches (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL
);

-- 工作台已经售出的时段；分配检查时间时不得重叠。
CREATE TABLE IF NOT EXISTS workbench_periods (
    id TEXT PRIMARY KEY,
    bench_id TEXT NOT NULL REFERENCES workbenches(id),
    booking_id TEXT,
    grid_no INTEGER,
    start_at TEXT NOT NULL,
    end_at TEXT NOT NULL,
    UNIQUE (bench_id, start_at, end_at)
);

-- 预约：一格付费预约 / 独立单槽演示 / 下班领取。
CREATE TABLE IF NOT EXISTS bookings (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
        -- paid_single_module / independent_demo / next_shift_pickup
    person_id TEXT NOT NULL REFERENCES people(id),
    device_id TEXT REFERENCES devices(id),
    module_scope_id TEXT REFERENCES modules(id),
    target_slot_no INTEGER,
    scheduled_grid INTEGER,
    window_start TEXT,
    window_end TEXT,
    paid INTEGER NOT NULL DEFAULT 0,
    amount_cents INTEGER NOT NULL DEFAULT 0,
    paid_at TEXT,
    defer_grids INTEGER NOT NULL DEFAULT 0,
    defer_used INTEGER NOT NULL DEFAULT 0,
    state TEXT NOT NULL DEFAULT 'accepted',
        -- accepted/checked_in/fulfilled/lapsed_overdue/deferred_waiting
    checked_in_at TEXT,
    assigned_slot_no INTEGER,
    assigned_tier_id TEXT,
    last_error_code TEXT,
    created_at TEXT NOT NULL,
    note TEXT
);

-- 检查/演示的实际结果；一个检查档至多一条结果（档位用过即占）。
CREATE TABLE IF NOT EXISTS inspection_results (
    id TEXT PRIMARY KEY,
    booking_id TEXT NOT NULL REFERENCES bookings(id),
    slot_no INTEGER NOT NULL,
    tier_id TEXT NOT NULL UNIQUE REFERENCES inspection_tiers(id),
    module_id TEXT NOT NULL REFERENCES modules(id),
    gauge_id TEXT REFERENCES gauges(id),
    ran_at TEXT NOT NULL,
    outcome TEXT NOT NULL,                          -- pass/fail
    metrics_json TEXT,
    UNIQUE (booking_id, tier_id)
);

-- 器材库释放记录：实物释放 + 模拟试验权限重置，每只模组恰好一条。
CREATE TABLE IF NOT EXISTS release_records (
    id TEXT PRIMARY KEY,
    module_id TEXT NOT NULL UNIQUE REFERENCES modules(id),
    voucher_id TEXT NOT NULL REFERENCES custody_vouchers(id),
    slot_no INTEGER NOT NULL,
    contract TEXT NOT NULL,
    permission_before TEXT NOT NULL,
    permission_after TEXT NOT NULL,
    reset_revision_id TEXT,
    released_by TEXT NOT NULL,
    released_at TEXT NOT NULL
);

-- 交回记录（器材库台账）。
CREATE TABLE IF NOT EXISTS return_records (
    id TEXT PRIMARY KEY,
    report_id TEXT,
    order_id TEXT,
    voucher_id TEXT,
    module_id TEXT NOT NULL,
    slot_no INTEGER,
    borrower_id TEXT,
    received_at TEXT,
    signed_at TEXT,
    released_at TEXT,
    created_at TEXT NOT NULL
);

-- 领取尝试（含被拒），使“资质撤销也不得交付”可查。
CREATE TABLE IF NOT EXISTS pickup_attempts (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    booking_id TEXT NOT NULL,
    person_id TEXT NOT NULL,
    module_id TEXT,
    at TEXT NOT NULL,
    allowed INTEGER NOT NULL,
    reason_code TEXT,
    detail_json TEXT
);

-- 实际交付/领取记录，实际领用人落到具体 person。
CREATE TABLE IF NOT EXISTS pickup_records (
    id TEXT PRIMARY KEY,
    booking_id TEXT NOT NULL UNIQUE REFERENCES bookings(id),
    module_id TEXT NOT NULL REFERENCES modules(id),
    voucher_id TEXT,
    person_id TEXT NOT NULL REFERENCES people(id),
    permit_snapshot_json TEXT NOT NULL,
    delivered_at TEXT NOT NULL,
    note TEXT
);

CREATE TABLE IF NOT EXISTS audit_events (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    at TEXT NOT NULL,
    actor TEXT NOT NULL,
    action TEXT NOT NULL,
    result TEXT NOT NULL,
    error_code TEXT,
    detail_json TEXT
);

CREATE TABLE IF NOT EXISTS gear_replay_runs (
    id TEXT PRIMARY KEY,
    base_checkpoint TEXT NOT NULL,
    branch_db TEXT,
    mutation TEXT NOT NULL,
    contract TEXT NOT NULL,
    releasable_scope_json TEXT NOT NULL,
    delivery_allowed INTEGER NOT NULL,
    summary TEXT NOT NULL,
    at TEXT NOT NULL
);
"""


class GearDesk:
    """SQLite-backed counter for the night return / warehouse release flow."""

    def __init__(self, db_path: str | Path = DEFAULT_DB):
        self.path = Path(db_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.path))
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys=ON")

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> "GearDesk":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    def init_schema(self) -> "GearDesk":
        self.conn.executescript(SCHEMA)
        self.conn.execute(
            "INSERT OR IGNORE INTO meta(key, value) VALUES ('schema_version', ?)",
            (str(SCHEMA_VERSION),),
        )
        self.conn.execute(
            "INSERT OR IGNORE INTO meta(key, value) VALUES ('business_contract', ?)",
            (ACTIVE_CONTRACT,),
        )
        self.conn.commit()
        return self

    def reset(self) -> "GearDesk":
        self.close()
        if self.path.exists():
            self.path.unlink()
        for suffix in ("-wal", "-shm"):
            p = Path(str(self.path) + suffix)
            if p.exists():
                p.unlink()
        return GearDesk(self.path).init_schema()

    # ---------------- helpers ----------------

    def audit(
        self,
        actor: str,
        action: str,
        result: str = "ok",
        *,
        error_code: str | None = None,
        detail: dict[str, Any] | None = None,
        at: str | None = None,
    ) -> None:
        self.conn.execute(
            """INSERT INTO audit_events(at, actor, action, result, error_code, detail_json)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (ts(at), actor, action, result, error_code, jdumps(detail or {})),
        )
        self.conn.commit()

    def _row(self, table: str, row_id: str) -> sqlite3.Row:
        row = self.conn.execute(f"SELECT * FROM {table} WHERE id=?", (row_id,)).fetchone()
        if row is None:
            raise GearError("NOT_FOUND", f"{table} 中不存在 {row_id}")
        return row

    @staticmethod
    def _d(row: sqlite3.Row | None) -> dict[str, Any] | None:
        return dict(row) if row is not None else None

    def get_contract(self) -> str:
        row = self.conn.execute(
            "SELECT value FROM meta WHERE key='business_contract'"
        ).fetchone()
        return row["value"] if row else ACTIVE_CONTRACT

    def set_contract(self, contract: str) -> None:
        if contract not in (CONTRACT_PER_SLOT, CONTRACT_WHOLE_SET):
            raise GearError("BAD_CONTRACT", contract)
        self.conn.execute(
            "INSERT INTO meta(key,value) VALUES('business_contract',?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (contract,),
        )
        self.conn.commit()

    # ---------------- registry ----------------

    def add_person(
        self,
        person_id: str,
        name: str,
        role: str,
        permits: list[str] | tuple[str, ...] = (),
        *,
        at: str | None = None,
    ) -> None:
        self.conn.execute(
            """INSERT INTO people(id, name, role, permits_json, created_at)
               VALUES (?, ?, ?, ?, ?)""",
            (person_id, name, role, jdumps(list(permits)), ts(at)),
        )
        self.conn.commit()
        self.audit("seed", "person.register",
                   detail={"person_id": person_id, "role": role, "permits": list(permits)},
                   at=at)

    def revoke_pickup_qualification(
        self, person_id: str, reason: str, *, at: str | None = None, actor: str = "器材库"
    ) -> None:
        """Revoke only this visitor's pickup qualification; vouchers stay valid."""
        self._row("people", person_id)
        self.conn.execute(
            "UPDATE people SET pickup_revoked_at=?, pickup_revoke_reason=? WHERE id=?",
            (ts(at), reason, person_id),
        )
        self.conn.commit()
        self.audit(actor, "person.pickup_revoke",
                   detail={"person_id": person_id, "reason": reason}, at=at)

    def add_device(self, device_id: str, name: str, role: str, *, at: str | None = None) -> None:
        self.conn.execute(
            "INSERT INTO devices(id, name, role, created_at) VALUES (?,?,?,?)",
            (device_id, name, role, ts(at)),
        )
        self.conn.commit()

    def add_module(
        self,
        module_id: str,
        device_id: str,
        serial: str,
        label: str,
        seq: int,
        *,
        at: str | None = None,
    ) -> None:
        self._row("devices", device_id)
        try:
            self.conn.execute(
                """INSERT INTO modules(id, device_id, serial, label, seq,
                                       test_permission_state, created_at)
                   VALUES (?,?,?,?,?, 'loaned_borrower', ?)""",
                (module_id, device_id, serial, label, seq, ts(at)),
            )
        except sqlite3.IntegrityError as exc:
            raise GearError("MODULE_SERIAL_DUPLICATE", f"实物序列号 {serial} 已登记") from exc
        self.conn.commit()

    def add_control_revision(
        self,
        revision_id: str,
        device_id: str | None,
        version: int,
        code: str,
        effective_at: str,
        payload: dict[str, Any] | None = None,
        *,
        note: str | None = None,
        enabled: bool = True,
    ) -> None:
        if device_id is not None:
            self._row("devices", device_id)
        self.conn.execute(
            """INSERT INTO control_revisions(id, device_id, version, code, effective_at,
                                            enabled, payload_json, note)
               VALUES (?,?,?,?,?,?,?,?)""",
            (revision_id, device_id, version, code, effective_at,
             1 if enabled else 0, jdumps(payload or {}), note),
        )
        self.conn.commit()

    def open_loan(
        self,
        loan_id: str,
        module_id: str,
        borrower_id: str,
        started_at: str,
        due_at: str,
        *,
        origin_order_id: str,
        issued_slot_no: int | None = None,
        segment_no: int = 1,
        at: str | None = None,
    ) -> str:
        """Open a managed loan segment and its original 交领回单."""
        module = self._row("modules", module_id)
        self._row("people", borrower_id)
        self.conn.execute(
            """INSERT INTO loan_periods(id, module_id, borrower_id, segment_no,
                                        started_at, due_at, state, created_at)
               VALUES (?,?,?,?,?,?, 'active', ?)""",
            (loan_id, module_id, borrower_id, segment_no, started_at, due_at, ts(at)),
        )
        self.conn.execute(
            """INSERT INTO origin_orders(id, module_id, borrower_id, loan_period_id,
                                         old_device_id, issued_slot_no, state, issued_at)
               VALUES (?,?,?,?,?,?, 'loaned', ?)""",
            (origin_order_id, module_id, borrower_id, loan_id,
             module["device_id"], issued_slot_no, ts(at or started_at)),
        )
        self.conn.commit()
        return origin_order_id

    def register_slot(self, slot_id: str, slot_no: int, rack_id: str, *, at: str | None = None) -> None:
        try:
            self.conn.execute(
                "INSERT INTO slots(id, slot_no, rack_id, state, updated_at) VALUES (?,?,?, 'empty', ?)",
                (slot_id, slot_no, rack_id, ts(at)),
            )
        except sqlite3.IntegrityError as exc:
            raise GearError("SLOT_NO_DUPLICATE", f"槽号 {slot_no} 已存在") from exc
        self.conn.commit()

    def add_gauge(self, gauge_id: str, label: str, calibration_until: str | None = None) -> None:
        self.conn.execute(
            "INSERT INTO gauges(id, label, calibration_until, state) VALUES (?,?,?, 'ok')",
            (gauge_id, label, calibration_until),
        )
        self.conn.commit()

    def add_tier(
        self,
        tier_id: str,
        slot_no: int,
        name: str,
        *,
        capacity: int = 1,
        gauge_id: str | None = None,
    ) -> None:
        slot = self.conn.execute("SELECT id FROM slots WHERE slot_no=?", (slot_no,)).fetchone()
        if slot is None:
            raise GearError("SLOT_NOT_FOUND", f"槽号 {slot_no} 未登记")
        if gauge_id is not None:
            self._row("gauges", gauge_id)
        self.conn.execute(
            """INSERT INTO inspection_tiers(id, slot_no, name, capacity, gauge_id)
               VALUES (?,?,?,?,?)""",
            (tier_id, slot_no, name, capacity, gauge_id),
        )
        self.conn.commit()

    def add_workbench(self, bench_id: str, name: str) -> None:
        self.conn.execute("INSERT INTO workbenches(id, name) VALUES (?,?)", (bench_id, name))
        self.conn.commit()

    def sell_workbench_period(
        self,
        period_id: str,
        bench_id: str,
        booking_id: str | None,
        start_at: str,
        end_at: str,
        *,
        grid_no: int | None = None,
    ) -> None:
        self._row("workbenches", bench_id)
        overlap = self.conn.execute(
            """SELECT id FROM workbench_periods
               WHERE bench_id=? AND start_at < ? AND end_at > ?""",
            (bench_id, end_at, start_at),
        ).fetchone()
        if overlap is not None:
            raise GearError(
                "WORKBENCH_PERIOD_CONFLICT",
                f"工作台 {bench_id} 在 {start_at}..{end_at} 已售出（{overlap['id']}）",
            )
        self.conn.execute(
            """INSERT INTO workbench_periods(id, bench_id, booking_id, grid_no,
                                             start_at, end_at)
               VALUES (?,?,?,?,?,?)""",
            (period_id, bench_id, booking_id, grid_no, start_at, end_at),
        )
        self.conn.commit()

    # ---------------- intake: report -> takeover order -> claim -> sign ----------------

    def receive_return_report(
        self,
        report_id: str,
        module_id: str,
        *,
        received_at: str | None = None,
        reported_by: str | None = None,
        physical_uid: str | None = None,
        arrived_slot_no: int | None = None,
        arrived_at: str | None = None,
        payload: dict[str, Any] | None = None,
    ) -> sqlite3.Row:
        module = self._row("modules", module_id)
        if physical_uid and physical_uid != module["serial"]:
            raise GearError(
                "PHYSICAL_MISMATCH",
                f"上报实物号 {physical_uid} 与模组登记序列号 {module['serial']} 不一致",
            )
        existing = self.conn.execute(
            "SELECT * FROM return_reports WHERE id=?", (report_id,)
        ).fetchone()
        if existing is not None:
            # Replaying the same report upload is idempotent.
            return existing

        released = self.conn.execute(
            "SELECT id, released_at FROM release_records WHERE module_id=?", (module_id,)
        ).fetchone()
        if released is not None:
            self.audit(
                reported_by or "recovery_cabinet", "return.report", "rejected",
                error_code="DUPLICATE_RETURN_CLOSED",
                detail={"report_id": report_id, "module_id": module_id,
                        "release_id": released["id"], "released_at": released["released_at"]},
                at=received_at,
            )
            self.conn.commit()
            raise GearError(
                "DUPLICATE_RETURN_CLOSED",
                f"同一实物 {module['serial']} 已完成交回释放（{released['id']}）；"
                "第二次上报不能重开已交权",
            )

        prior = self.conn.execute(
            "SELECT id FROM return_reports WHERE module_id=?", (module_id,)
        ).fetchone()
        if prior is not None:
            raise GearError(
                "RETURN_REPORT_ALREADY_RECEIVED",
                f"模组 {module_id} 已有归还上报 {prior['id']}；请沿用原单流程",
            )

        at = ts(received_at)
        self.conn.execute(
            """INSERT INTO return_reports(id, module_id, physical_uid, reported_by,
                                          payload_json, received_at)
               VALUES (?,?,?,?,?,?)""",
            (report_id, module_id, module["serial"], reported_by,
             jdumps(payload or {}), at),
        )
        if arrived_slot_no is not None:
            slot = self.conn.execute(
                "SELECT * FROM slots WHERE slot_no=?", (arrived_slot_no,)
            ).fetchone()
            if slot is None:
                raise GearError("SLOT_NOT_FOUND", f"上报槽号 {arrived_slot_no} 未登记")
            if slot["module_id"] is not None and slot["module_id"] != module_id:
                raise GearError(
                    "SLOT_OCCUPIED",
                    f"槽 {arrived_slot_no} 已实物停放 {slot['module_id']}",
                )
            self.conn.execute(
                "UPDATE slots SET module_id=?, state='docked', arrived_at=?, updated_at=? "
                "WHERE slot_no=?",
                (module_id, ts(arrived_at or at), at, arrived_slot_no),
            )
        self.conn.commit()
        self.audit(reported_by or "recovery_cabinet", "return.report", "ok",
                   detail={"report_id": report_id, "module_id": module_id,
                           "arrived_slot_no": arrived_slot_no}, at=at)
        return self._row("return_reports", report_id)

    def open_takeover_order(
        self,
        order_id: str,
        report_id: str,
        cabinet_device_id: str,
        *,
        origin_order_id: str | None = None,
        at: str | None = None,
    ) -> sqlite3.Row:
        report = self._row("return_reports", report_id)
        cabinet = self._row("devices", cabinet_device_id)
        if cabinet["role"] != "recovery_cabinet":
            raise GearError("NOT_RECOVERY_CABINET", f"{cabinet_device_id} 不是恢复柜受管端点")
        if origin_order_id is None:
            origin = self.conn.execute(
                "SELECT * FROM origin_orders WHERE module_id=? ORDER BY issued_at DESC LIMIT 1",
                (report["module_id"],),
            ).fetchone()
            if origin is None:
                raise GearError("ORIGIN_ORDER_MISSING", f"模组 {report['module_id']} 没有原交领回单")
        else:
            origin = self._row("origin_orders", origin_order_id)
        if origin["module_id"] != report["module_id"]:
            raise GearError("ORIGIN_MODULE_MISMATCH", "原单模组与归还上报模组不一致")

        basis = fingerprint(
            {"report": report["id"], "physical_uid": report["physical_uid"],
             "origin": origin["id"], "old_device": origin["old_device_id"],
             "cabinet": cabinet_device_id},
            prefix="basis",
        )
        self.conn.execute(
            """INSERT INTO takeover_orders(id, report_id, origin_order_id, module_id,
                                           old_device_id, new_device_id, state,
                                           basis_hash, created_at)
               VALUES (?,?,?,?,?,?, 'issued', ?, ?)""",
            (order_id, report_id, origin["id"], report["module_id"],
             origin["old_device_id"], cabinet_device_id, basis, ts(at)),
        )
        self.conn.commit()
        self.audit("responsibility_desk", "takeover.issue",
                   detail={"order_id": order_id, "origin_order_id": origin["id"],
                           "old_device_id": origin["old_device_id"],
                           "new_device_id": cabinet_device_id}, at=at)
        return self._row("takeover_orders", order_id)

    def claim_takeover(self, order_id: str, actor: str, *, at: str | None = None) -> sqlite3.Row:
        order = self._row("takeover_orders", order_id)
        if order["state"] != "issued":
            raise GearError(
                "ORDER_STATE_CONFLICT",
                f"接管单 {order_id} 当前状态 {order['state']}，不能重复领单",
            )
        self.conn.execute(
            "UPDATE takeover_orders SET state='claimed', claim_actor=?, claimed_at=? WHERE id=?",
            (actor, ts(at), order_id),
        )
        self.conn.commit()
        self.audit(actor, "takeover.claim",
                   detail={"order_id": order_id}, at=at)
        return self._row("takeover_orders", order_id)

    def sign_takeover(
        self,
        order_id: str,
        signer: str,
        signature: str,
        *,
        at: str | None = None,
        real: bool = True,
    ) -> sqlite3.Row:
        """Complete the real sign-off (签收).  Claim-only orders never reach here."""
        order = self._row("takeover_orders", order_id)
        if order["state"] == "signed":
            raise GearError("ORDER_ALREADY_SIGNED", f"接管单 {order_id} 已签收")
        if order["state"] != "claimed":
            raise GearError(
                "CLAIM_REQUIRED",
                f"接管单 {order_id} 尚未领单（state={order['state']}），不能直接签收",
            )
        if real and (not signer or not signature):
            raise GearError("SIGNATURE_REQUIRED", "真实签认必须有签认人与签名凭据")
        self.conn.execute(
            """UPDATE takeover_orders SET state='signed', signer=?, signature=?,
                                           sign_kind=?, signed_at=? WHERE id=?""",
            (signer, signature, "real" if real else "claim_only", ts(at), order_id),
        )
        self.conn.commit()
        self.audit(signer, "takeover.sign",
                   detail={"order_id": order_id, "sign_kind": "real" if real else "claim_only"},
                   at=at)
        return self._row("takeover_orders", order_id)

    # ---------------- responsibility voucher ----------------

    def _effective_revision(self, device_id: str, signed_at: str) -> sqlite3.Row:
        rev = self.conn.execute(
            """SELECT * FROM control_revisions
               WHERE enabled=1 AND effective_at <= ?
                 AND (device_id=? OR device_id IS NULL)
               ORDER BY effective_at DESC, version DESC LIMIT 1""",
            (signed_at, device_id),
        ).fetchone()
        if rev is None:
            raise GearError("NO_CONTROL_REVISION", f"签收时刻 {signed_at} 没有已启用的管控修订")
        return rev

    def compile_voucher(
        self,
        voucher_id: str,
        order_id: str,
        *,
        compiled_by: str = "责任席",
        at: str | None = None,
    ) -> sqlite3.Row:
        """Compile the per-module responsibility voucher (责任凭件).

        Hard gates: real sign-off; original order's actual old/new machines;
        the loan segment covering the sign time (not expired); the revision
        effective at sign time is frozen into the voucher.
        """
        order = self._row("takeover_orders", order_id)
        existing = self.conn.execute(
            "SELECT * FROM custody_vouchers WHERE order_id=?", (order_id,)
        ).fetchone()
        if existing is not None:
            return existing

        if order["state"] != "signed" or order["sign_kind"] != "real" or not order["signature"]:
            code = "VOUCHER_NOT_SIGNED"
            self.audit(compiled_by, "voucher.compile", "rejected", error_code=code,
                       detail={"order_id": order_id, "state": order["state"],
                               "sign_kind": order["sign_kind"]}, at=at)
            self.conn.commit()
            raise GearError(
                code,
                f"接管单 {order_id} 只有 {order['state']} 状态"
                "（仅领到接管单不等于真实签收）；未签完的半单不转归属，不能编凭件",
            )

        origin = self._row("origin_orders", order["origin_order_id"])
        if order["module_id"] != origin["module_id"]:
            raise GearError("VOUCHER_LINK_MISMATCH", "接管单模组与原单实际关联模组不一致")
        if order["old_device_id"] != origin["old_device_id"]:
            raise GearError(
                "VOUCHER_OLD_MACHINE_MISMATCH",
                f"接管单旧机 {order['old_device_id']} 与原单实际关联旧机 "
                f"{origin['old_device_id']} 不一致；凭件只认真实原单关联",
            )
        cabinet = self._row("devices", order["new_device_id"])
        if cabinet["role"] != "recovery_cabinet":
            raise GearError("VOUCHER_NEW_MACHINE_INVALID", "凭件新机必须是恢复柜受管端点")

        period = self._row("loan_periods", origin["loan_period_id"])
        signed_at = order["signed_at"]
        if not (period["started_at"] <= signed_at <= period["due_at"]):
            code = "LOAN_PERIOD_EXPIRED"
            self.audit(compiled_by, "voucher.compile", "rejected", error_code=code,
                       detail={"order_id": order_id, "signed_at": signed_at,
                               "period": dict(period)}, at=at)
            self.conn.commit()
            raise GearError(
                code,
                f"签收时刻 {signed_at} 不在受管借期 {period['started_at']}.."
                f"{period['due_at']} 内；借期已过期，不能靠以后补签回溯生效",
            )

        rev = self._effective_revision(origin["old_device_id"], signed_at)
        evidence = {
            "order_id": order["id"],
            "report_id": order["report_id"],
            "origin_order_id": origin["id"],
            "module_id": order["module_id"],
            "physical_uid": self._row("modules", order["module_id"])["serial"],
            "borrower_id": origin["borrower_id"],
            "loan_period_id": period["id"],
            "loan_segment": f"#{period['segment_no']} "
                            f"{period['started_at']}..{period['due_at']}",
            "old_device_id": order["old_device_id"],
            "new_device_id": order["new_device_id"],
            "signer": order["signer"],
            "signature": order["signature"],
            "signed_at": signed_at,
            "revision_id": rev["id"],
            "revision_version": rev["version"],
            "revision_effective_at": rev["effective_at"],
            "revision_code": rev["code"],
        }
        fp = fingerprint(evidence, prefix="vch")
        self.conn.execute(
            """INSERT INTO custody_vouchers(id, order_id, origin_order_id, module_id,
                                           borrower_id, loan_period_id, old_device_id,
                                           new_device_id, revision_id, revision_version,
                                           signed_at, evidence_json, fingerprint,
                                           state, compiled_by, compiled_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?, 'valid', ?, ?)""",
            (voucher_id, order_id, origin["id"], order["module_id"],
             origin["borrower_id"], period["id"], order["old_device_id"],
             order["new_device_id"], rev["id"], rev["version"], signed_at,
             jdumps(evidence), fp, compiled_by, ts(at)),
        )
        self.conn.execute(
            "UPDATE origin_orders SET state='returned' WHERE id=?", (origin["id"],)
        )
        self.conn.commit()
        self.audit(compiled_by, "voucher.compile",
                   detail={"voucher_id": voucher_id, "module_id": order["module_id"],
                           "loan_period_id": period["id"], "revision_id": rev["id"],
                           "revision_version": rev["version"], "fingerprint": fp},
                   at=at)
        return self._row("custody_vouchers", voucher_id)

    def _validate_voucher(self, voucher: sqlite3.Row) -> dict[str, Any]:
        """Re-verify a frozen voucher before the warehouse acts on it."""
        ev = jloads(voucher["evidence_json"], {})
        recomputed = fingerprint(ev, prefix="vch")
        if recomputed != voucher["fingerprint"]:
            raise GearError("VOUCHER_FINGERPRINT_MISMATCH",
                            f"凭件 {voucher['id']} 内容指纹不一致，记录可能被改动")
        order = self._row("takeover_orders", voucher["order_id"])
        if order["state"] != "signed" or order["sign_kind"] != "real":
            raise GearError("VOUCHER_NOT_SIGNED", f"凭件 {voucher['id']} 对应签收已不成立")
        period = self._row("loan_periods", voucher["loan_period_id"])
        if not (period["started_at"] <= voucher["signed_at"] <= period["due_at"]):
            raise GearError("LOAN_PERIOD_EXPIRED",
                            f"凭件 {voucher['id']} 的借期在签收时已过期")
        rev = self._row("control_revisions", voucher["revision_id"])
        if rev["effective_at"] > voucher["signed_at"]:
            raise GearError("REVISION_NOT_EFFECTIVE_AT_SIGN",
                            f"凭件冻结的修订 {rev['id']} 在签收时尚未生效")
        return ev

    # ---------------- warehouse release policy ----------------

    def plan_release(self, device_id: str, contract: str | None = None) -> dict[str, Any]:
        """Compute the releasable scope under the chosen business contract."""
        contract = contract or self.get_contract()
        if contract not in (CONTRACT_PER_SLOT, CONTRACT_WHOLE_SET):
            raise GearError("BAD_CONTRACT", contract)
        mods = list(self.conn.execute(
            "SELECT * FROM modules WHERE device_id=? ORDER BY seq", (device_id,)
        ))
        items: list[dict[str, Any]] = []
        for m in mods:
            voucher = self.conn.execute(
                "SELECT * FROM custody_vouchers WHERE module_id=? AND state='valid' "
                "ORDER BY compiled_at DESC LIMIT 1",
                (m["id"],),
            ).fetchone()
            slot = self.conn.execute(
                "SELECT * FROM slots WHERE module_id=? ORDER BY slot_no LIMIT 1", (m["id"],)
            ).fetchone()
            released = self.conn.execute(
                "SELECT id, released_at FROM release_records WHERE module_id=?", (m["id"],)
            ).fetchone()
            reasons: list[str] = []
            eligible = True
            if voucher is None:
                eligible = False
                reasons.append("NO_VALID_VOUCHER")
            else:
                try:
                    self._validate_voucher(voucher)
                except GearError as exc:
                    eligible = False
                    reasons.append(exc.code)
            if slot is None:
                eligible = False
                reasons.append("NOT_DOCKED")
            elif slot["state"] not in ("docked", "open"):
                eligible = False
                reasons.append(f"SLOT_{slot['state'].upper()}")
            items.append({
                "module_id": m["id"],
                "serial": m["serial"],
                "seq": m["seq"],
                "voucher_id": voucher["id"] if voucher else None,
                "slot_no": slot["slot_no"] if slot else None,
                "slot_state": slot["state"] if slot else None,
                "eligible_evidence": eligible,
                "reasons": reasons,
                "already_released": released is not None,
                "released_at": released["released_at"] if released else None,
                "eligible_now": False,
            })

        if contract == CONTRACT_WHOLE_SET:
            # 整套确认再开放：任一只证据不齐，整套都不能放出。
            all_ready = bool(items) and all(it["eligible_evidence"] for it in items)
            for it in items:
                it["eligible_now"] = bool(all_ready and it["eligible_evidence"])
                it["contract_gate"] = CONTRACT_WHOLE_SET
        else:
            # 分槽放行：每只模组凭自己的凭件独立开放；迟归槽保持关闭可证。
            for it in items:
                it["eligible_now"] = bool(it["eligible_evidence"])
                it["contract_gate"] = CONTRACT_PER_SLOT

        return {
            "device_id": device_id,
            "contract": contract,
            "items": items,
            "releasable_module_ids": [
                it["module_id"] for it in items
                if it["eligible_now"] and not it["already_released"]
            ],
            "open_slot_module_ids": [
                it["module_id"] for it in items if it["slot_state"] == "open"
            ],
            "closed_slot_module_ids": [
                it["module_id"] for it in items
                if it["slot_state"] != "open" and not it["already_released"]
            ],
        }

    def release_module(
        self,
        module_id: str,
        *,
        actor: str = "器材库",
        at: str | None = None,
        contract: str | None = None,
        release_id: str | None = None,
    ) -> dict[str, Any]:
        """Physical release + simulation-test permission reset for one module."""
        existing = self.conn.execute(
            "SELECT * FROM release_records WHERE module_id=?", (module_id,)
        ).fetchone()
        if existing is not None:
            return {"already_released": True, "release": dict(existing)}

        module = self._row("modules", module_id)
        contract = contract or self.get_contract()
        plan = self.plan_release(module["device_id"], contract=contract)
        item = next((i for i in plan["items"] if i["module_id"] == module_id), None)
        if item is None:
            raise GearError("MODULE_NOT_ON_DEVICE", module_id)
        if not item["eligible_evidence"]:
            raise GearError(
                "RELEASE_BLOCKED_NO_VOUCHER",
                f"模组 {module_id} 证据不齐（{','.join(item['reasons'])}）；"
                "责任凭件未成立前器材库不得实物释放或重置试验权限",
            )
        if contract == CONTRACT_WHOLE_SET and not item["eligible_now"]:
            missing = [i["module_id"] for i in plan["items"]
                       if not i["eligible_evidence"]]
            raise GearError(
                "WHOLE_SET_NOT_COMPLETE",
                f"营业合同为整套确认：同设备尚有模组 {missing} 证据不齐，"
                "只归还一只时下一班不能借出整套",
            )

        voucher = self.conn.execute(
            "SELECT * FROM custody_vouchers WHERE module_id=? AND state='valid' "
            "ORDER BY compiled_at DESC LIMIT 1",
            (module_id,),
        ).fetchone()
        ev = self._validate_voucher(voucher)
        slot = self.conn.execute(
            "SELECT * FROM slots WHERE module_id=? ORDER BY slot_no LIMIT 1", (module_id,)
        ).fetchone()
        if slot is None:
            raise GearError("SLOT_NOT_DOCKED", f"模组 {module_id} 未登记实物槽位")

        at_ts = ts(at)
        before = module["test_permission_state"]
        rid = release_id or f"rel-{module_id}"
        self.conn.execute(
            """INSERT INTO release_records(id, module_id, voucher_id, slot_no, contract,
                                          permission_before, permission_after,
                                          reset_revision_id, released_by, released_at)
               VALUES (?,?,?,?,?,?, 'warehouse_reset', ?, ?, ?)""",
            (rid, module_id, voucher["id"], slot["slot_no"], contract, before,
             voucher["revision_id"], actor, at_ts),
        )
        self.conn.execute(
            "UPDATE modules SET test_permission_state='warehouse_reset' WHERE id=?",
            (module_id,),
        )
        self.conn.execute(
            "UPDATE slots SET state='open', opened_at=?, updated_at=? WHERE id=?",
            (at_ts, at_ts, slot["id"]),
        )
        order = self._row("takeover_orders", voucher["order_id"])
        report = self._row("return_reports", order["report_id"])
        self.conn.execute(
            """INSERT INTO return_records(id, report_id, order_id, voucher_id, module_id,
                                         slot_no, borrower_id, received_at, signed_at,
                                         released_at, created_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
            (f"retrec-{module_id}", report["id"], order["id"], voucher["id"], module_id,
             slot["slot_no"], voucher["borrower_id"], report["received_at"],
             order["signed_at"], at_ts, at_ts),
        )
        self.conn.commit()
        self.audit(actor, "warehouse.release",
                   detail={"module_id": module_id, "slot_no": slot["slot_no"],
                           "contract": contract, "voucher_id": voucher["id"],
                           "permission": f"{before}->warehouse_reset",
                           "opened_at": at_ts},
                   at=at_ts)
        return {"already_released": False,
                "release": dict(self._row("release_records", rid)),
                "slot_opened_at": at_ts}

    def contract_comparison(self, device_id: str) -> dict[str, Any]:
        """Record-based comparison of the two business contracts."""
        out: dict[str, Any] = {"device_id": device_id, "per_slot": {}, "whole_set": {}}
        mods = list(self.conn.execute(
            "SELECT id, seq FROM modules WHERE device_id=? ORDER BY seq", (device_id,)))
        ready_times: dict[str, str] = {}
        for m in mods:
            v = self.conn.execute(
                "SELECT compiled_at FROM custody_vouchers WHERE module_id=? AND state='valid'",
                (m["id"],),
            ).fetchone()
            r = self.conn.execute(
                "SELECT released_at FROM release_records WHERE module_id=?", (m["id"],)
            ).fetchone()
            slot = self.conn.execute(
                "SELECT slot_no, opened_at FROM slots WHERE module_id=? ORDER BY slot_no LIMIT 1",
                (m["id"],),
            ).fetchone()
            if r:
                out["per_slot"][m["id"]] = {
                    "slot_no": slot["slot_no"] if slot else None,
                    "opened_at": slot["opened_at"] if slot else r["released_at"],
                    "released_at": r["released_at"],
                }
            if v:
                ready_times[m["id"]] = v["compiled_at"]
        if ready_times:
            gate = max(ready_times.values())
            for m_id in ready_times:
                out["whole_set"][m_id] = {"gate_opened_at": gate}
        return out

    # ---------------- bookings, tiers and actual inspection results ----------------

    def submit_booking(
        self,
        booking_id: str,
        kind: str,
        person_id: str,
        *,
        device_id: str | None = None,
        module_scope_id: str | None = None,
        target_slot_no: int | None = None,
        scheduled_grid: int | None = None,
        window_start: str | None = None,
        window_end: str | None = None,
        paid: bool = False,
        amount_cents: int = 0,
        paid_at: str | None = None,
        defer_grids: int = 0,
        note: str | None = None,
        at: str | None = None,
    ) -> sqlite3.Row:
        if kind not in ("paid_single_module", "independent_demo", "next_shift_pickup"):
            raise GearError("BAD_BOOKING_KIND", kind)
        self._row("people", person_id)
        if device_id is not None:
            self._row("devices", device_id)
        if module_scope_id is not None:
            self._row("modules", module_scope_id)
        if kind == "paid_single_module" and not paid:
            raise GearError("BOOKING_PAYMENT_REQUIRED", "一格付费预约必须先确认付费")
        if kind == "paid_single_module" and module_scope_id is None:
            raise GearError("BOOKING_MODULE_SCOPE_REQUIRED",
                            "可单用第一只模组的付费预约必须指定模组范围")
        self.conn.execute(
            """INSERT INTO bookings(id, kind, person_id, device_id, module_scope_id,
                                   target_slot_no, scheduled_grid, window_start,
                                   window_end, paid, amount_cents, paid_at, defer_grids,
                                   state, created_at, note)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?, 'accepted', ?, ?)""",
            (booking_id, kind, person_id, device_id, module_scope_id, target_slot_no,
             scheduled_grid, window_start, window_end, 1 if paid else 0, amount_cents,
             paid_at, defer_grids, ts(at), note),
        )
        self.conn.commit()
        self.audit(person_id, "booking.submit",
                   detail={"booking_id": booking_id, "kind": kind,
                           "target_slot_no": target_slot_no, "paid": paid,
                           "defer_grids": defer_grids}, at=at)
        return self._row("bookings", booking_id)

    def check_in_booking(self, booking_id: str, *, at: str | None = None) -> sqlite3.Row:
        b = self._row("bookings", booking_id)
        at_ts = ts(at)
        if b["state"] == "fulfilled":
            raise GearError("BOOKING_ALREADY_FULFILLED", f"预约 {booking_id} 已完成")
        if b["window_end"] and at_ts > b["window_end"]:
            self.conn.execute(
                "UPDATE bookings SET state='lapsed_overdue', last_error_code=? WHERE id=?",
                ("BOOKING_OVERDUE_REBOOK", booking_id),
            )
            self.conn.commit()
            self.audit(b["person_id"], "booking.checkin", "rejected",
                       error_code="BOOKING_OVERDUE_REBOOK",
                       detail={"booking_id": booking_id, "at": at_ts,
                               "window_end": b["window_end"]}, at=at_ts)
            raise GearError(
                "BOOKING_OVERDUE_REBOOK",
                f"预约 {booking_id} 已逾预约窗口（截止 {b['window_end']}，到达 {at_ts}）；"
                "逾期须重新预约，本次不占用检查档",
            )
        if b["window_start"] and at_ts < b["window_start"]:
            raise GearError("BOOKING_NOT_OPEN",
                            f"预约 {booking_id} 窗口 {b['window_start']} 才开始")
        self.conn.execute(
            "UPDATE bookings SET state='checked_in', checked_in_at=? WHERE id=?",
            (at_ts, booking_id),
        )
        self.conn.commit()
        self.audit(b["person_id"], "booking.checkin",
                   detail={"booking_id": booking_id, "at": at_ts}, at=at_ts)
        return self._row("bookings", booking_id)

    def _allocate_tier(self, b: sqlite3.Row, at_ts: str) -> dict[str, Any]:
        """Find a usable (slot, tier) honoring same-slot tier uniqueness and deferral."""
        if b["target_slot_no"] is None:
            raise GearError("BOOKING_NO_TARGET_SLOT", f"预约 {b['id']} 没有目标格")
        attempts: list[dict[str, Any]] = []
        for step in range(0, int(b["defer_grids"]) + 1):
            slot_no = int(b["target_slot_no"]) + step
            slot = self.conn.execute(
                "SELECT * FROM slots WHERE slot_no=?", (slot_no,)
            ).fetchone()
            if slot is None:
                attempts.append({"slot_no": slot_no, "reason": "SLOT_NOT_REGISTERED"})
                continue
            tier = self.conn.execute(
                "SELECT * FROM inspection_tiers WHERE slot_no=? ORDER BY id LIMIT 1",
                (slot_no,),
            ).fetchone()
            if tier is None:
                attempts.append({"slot_no": slot_no, "reason": "NO_INSPECTION_TIER"})
                continue
            if tier["consumed_at"] is not None:
                attempts.append({"slot_no": slot_no, "tier_id": tier["id"],
                                 "reason": "TIER_ALREADY_USED_IN_SLOT",
                                 "consumed_by": tier["consumed_by_booking_id"]})
                continue
            if slot["state"] != "open" or not slot["opened_at"] or slot["opened_at"] > at_ts:
                attempts.append({"slot_no": slot_no, "tier_id": tier["id"],
                                 "reason": "SLOT_NOT_OPEN",
                                 "slot_state": slot["state"], "opened_at": slot["opened_at"]})
                continue
            if not slot["module_id"]:
                attempts.append({"slot_no": slot_no, "reason": "SLOT_EMPTY_NO_MODULE"})
                continue
            module = self._row("modules", slot["module_id"])
            if module["test_permission_state"] != "warehouse_reset":
                attempts.append({"slot_no": slot_no, "reason": "PERMISSION_NOT_RESET",
                                  "state": module["test_permission_state"]})
                continue
            gauge_id = tier["gauge_id"]
            if gauge_id:
                gauge = self._row("gauges", gauge_id)
                if gauge["calibration_until"] and gauge["calibration_until"] < at_ts[:10]:
                    raise GearError("GAUGE_CALIBRATION_EXPIRED",
                                    f"现场检具 {gauge_id} 校准已于 {gauge['calibration_until']} 到期")
            return {"step": step, "slot": slot, "tier": tier, "module": module,
                    "gauge_id": gauge_id, "attempts": attempts}
        # Decide the dominant error.
        codes = {a["reason"] for a in attempts}
        if "TIER_ALREADY_USED_IN_SLOT" in codes and b["defer_grids"] == 0:
            raise GearError(
                "TIER_ALREADY_USED_IN_SLOT",
                f"第 {b['target_slot_no']} 格检查档已被更早的预约用过；"
                "档位一旦用过不能在同一格再用",
            )
        if "SLOT_NOT_OPEN" in codes:
            closed = [a for a in attempts if a["reason"] == "SLOT_NOT_OPEN"]
            a = closed[-1]
            raise GearError(
                "SLOT_NOT_OPEN",
                f"推迟到第 {a['slot_no']} 格时该迟归槽仍未实际开放"
                f"（state={a.get('slot_state')}, opened_at={a.get('opened_at')}）；"
                "迟归模组的权限在凭件+释放完成前不得使用",
            )
        raise GearError("NO_USABLE_TIER", f"预约 {b['id']} 找不到可用检查档：{attempts}")

    def run_inspection(
        self,
        booking_id: str,
        *,
        at: str | None = None,
        gauge_id: str | None = None,
        result_id: str | None = None,
        outcome: str = "pass",
        metrics: dict[str, Any] | None = None,
    ) -> sqlite3.Row:
        b = self._row("bookings", booking_id)
        at_ts = ts(at)
        existing = self.conn.execute(
            "SELECT * FROM inspection_results WHERE booking_id=?", (booking_id,)
        ).fetchone()
        if existing is not None:
            return existing
        if b["state"] not in ("checked_in", "deferred_waiting"):
            raise GearError(
                "BOOKING_NOT_CHECKED_IN",
                f"预约 {booking_id} 状态 {b['state']}，请先签到（逾期预约须重约）",
            )
        try:
            alloc = self._allocate_tier(b, at_ts)
        except GearError as exc:
            self.conn.execute(
                "UPDATE bookings SET state='deferred_waiting', last_error_code=? WHERE id=?",
                (exc.code, booking_id),
            )
            self.conn.commit()
            self.audit(b["person_id"], "inspection.allocate", "deferred",
                       error_code=exc.code,
                       detail={"booking_id": booking_id, "at": at_ts, "error": str(exc)},
                       at=at_ts)
            raise

        slot, tier, module = alloc["slot"], alloc["tier"], alloc["module"]
        use_gauge = gauge_id or alloc["gauge_id"]
        rid = result_id or f"insp-{booking_id}"
        self.conn.execute(
            """INSERT INTO inspection_results(id, booking_id, slot_no, tier_id, module_id,
                                             gauge_id, ran_at, outcome, metrics_json)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            (rid, booking_id, slot["slot_no"], tier["id"], module["id"], use_gauge,
             at_ts, outcome, jdumps(metrics or {})),
        )
        self.conn.execute(
            "UPDATE inspection_tiers SET consumed_by_booking_id=?, consumed_at=? WHERE id=?",
            (booking_id, at_ts, tier["id"]),
        )
        self.conn.execute(
            """UPDATE bookings SET state='fulfilled', assigned_slot_no=?,
                                  assigned_tier_id=?, defer_used=?,
                                  last_error_code=NULL WHERE id=?""",
            (slot["slot_no"], tier["id"], alloc["step"], booking_id),
        )
        self.conn.commit()
        self.audit(b["person_id"], "inspection.run", "ok",
                   detail={"result_id": rid, "booking_id": booking_id,
                           "slot_no": slot["slot_no"], "tier_id": tier["id"],
                           "module_id": module["id"], "defer_step": alloc["step"],
                           "outcome": outcome},
                   at=at_ts)
        return self._row("inspection_results", rid)

    # ---------------- next-shift pickup (warehouse permit decision) ----------------

    def _log_pickup_attempt(
        self, booking_id: str, person_id: str, module_id: str | None,
        at_ts: str, allowed: bool, code: str | None, detail: dict[str, Any],
    ) -> None:
        self.conn.execute(
            """INSERT INTO pickup_attempts(booking_id, person_id, module_id, at,
                                           allowed, reason_code, detail_json)
               VALUES (?,?,?,?,?,?,?)""",
            (booking_id, person_id, module_id, at_ts, 1 if allowed else 0,
             code, jdumps(detail)),
        )
        self.conn.commit()

    def deliver_pickup(
        self,
        booking_id: str,
        *,
        at: str | None = None,
        actor: str = "器材库",
        note: str | None = None,
        pickup_id: str | None = None,
    ) -> dict[str, Any]:
        """Hand the next-shift module to the actual recipient, per their permit."""
        b = self._row("bookings", booking_id)
        at_ts = ts(at)
        person = self._row("people", b["person_id"])
        module_id = b["module_scope_id"]
        permits = jloads(person["permits_json"], []) or []

        prior = self.conn.execute(
            "SELECT * FROM pickup_records WHERE booking_id=?", (booking_id,)
        ).fetchone()
        if prior is not None:
            return {"already_delivered": True, "pickup": dict(prior)}

        def deny(code: str, message: str, detail: dict[str, Any]) -> GearError:
            self._log_pickup_attempt(booking_id, person["id"], module_id, at_ts,
                                     False, code, detail)
            self.audit(actor, "pickup.deliver", "rejected", error_code=code,
                       detail={"booking_id": booking_id, "person_id": person["id"],
                               **detail}, at=at_ts)
            self.conn.commit()
            return GearError(code, message)

        if b["kind"] != "next_shift_pickup":
            raise deny("BOOKING_NOT_PICKUP", f"预约 {booking_id} 不是下班领取单",
                       {"kind": b["kind"]})
        if person["pickup_revoked_at"] is not None and person["pickup_revoked_at"] <= at_ts:
            raise deny(
                "PICKUP_PERMIT_REVOKED",
                f"来客 {person['id']} 的领取资质已于 {person['pickup_revoked_at']} 撤销"
                f"（{person['pickup_revoke_reason']}）；责任凭件虽有效也不得交付",
                {"revoked_at": person["pickup_revoked_at"],
                 "reason": person["pickup_revoke_reason"]},
            )
        if PERMIT_PICKUP_MODULE not in permits:
            raise deny(
                "PICKUP_PERMIT_MISSING",
                f"实际领用人 {person['id']}（{person['name']}）没有 {PERMIT_PICKUP_MODULE} 许可；"
                "谁能领下一班器材由器材库按各自许可决定",
                {"permits": permits},
            )
        if b["state"] == "fulfilled":
            raise deny("PICKUP_ALREADY_DONE", f"预约 {booking_id} 已交付", {})

        if module_id is None:
            raise deny("PICKUP_NO_MODULE_SCOPE", f"领取预约 {booking_id} 未指定模组", {})
        release = self.conn.execute(
            "SELECT * FROM release_records WHERE module_id=?", (module_id,)
        ).fetchone()
        module = self._row("modules", module_id)
        if release is None or module["test_permission_state"] != "warehouse_reset":
            raise deny(
                "MODULE_NOT_RELEASABLE",
                f"模组 {module_id} 尚未完成凭件释放与试验权限重置"
                f"（state={module['test_permission_state']}）",
                {"permission_state": module["test_permission_state"]},
            )
        voucher = self._row("custody_vouchers", release["voucher_id"])
        self._validate_voucher(voucher)

        pid = pickup_id or f"pick-{booking_id}"
        snapshot = {"permits": permits, "pickup_revoked_at": person["pickup_revoked_at"],
                    "voucher_id": voucher["id"], "fingerprint": voucher["fingerprint"]}
        self.conn.execute(
            """INSERT INTO pickup_records(id, booking_id, module_id, voucher_id, person_id,
                                         permit_snapshot_json, delivered_at, note)
               VALUES (?,?,?,?,?,?,?,?)""",
            (pid, booking_id, module_id, voucher["id"], person["id"],
             jdumps(snapshot), at_ts, note),
        )
        self.conn.execute(
            "UPDATE bookings SET state='fulfilled' WHERE id=?", (booking_id,)
        )
        self.conn.execute(
            "UPDATE modules SET test_permission_state='next_shift_held' WHERE id=?",
            (module_id,),
        )
        self._log_pickup_attempt(booking_id, person["id"], module_id, at_ts, True, None,
                                 {"permit": PERMIT_PICKUP_MODULE})
        self.audit(actor, "pickup.deliver",
                   detail={"pickup_id": pid, "booking_id": booking_id,
                           "module_id": module_id, "person_id": person["id"],
                           "voucher_id": voucher["id"]}, at=at_ts)
        self.conn.commit()
        return {"already_delivered": False,
                "pickup": dict(self._row("pickup_records", pid))}

    # ---------------- traceability / verification ----------------

    def chain(self, module_id: str) -> dict[str, Any]:
        """Full record chain for one physical module (查实物槽、交领回单、演示结果)."""
        module = self._d(self.conn.execute(
            "SELECT * FROM modules WHERE id=?", (module_id,)).fetchone())
        if module is None:
            raise GearError("NOT_FOUND", f"modules 中不存在 {module_id}")
        origin = self._d(self.conn.execute(
            "SELECT * FROM origin_orders WHERE module_id=? ORDER BY issued_at",
            (module_id,)).fetchone())
        reports = [dict(r) for r in self.conn.execute(
            "SELECT * FROM return_reports WHERE module_id=? ORDER BY received_at",
            (module_id,))]
        orders = [dict(r) for r in self.conn.execute(
            "SELECT * FROM takeover_orders WHERE module_id=? ORDER BY created_at",
            (module_id,))]
        vouchers = [dict(r) for r in self.conn.execute(
            "SELECT * FROM custody_vouchers WHERE module_id=? ORDER BY compiled_at",
            (module_id,))]
        slots = [dict(r) for r in self.conn.execute(
            "SELECT * FROM slots WHERE module_id=? ORDER BY slot_no", (module_id,))]
        releases = [dict(r) for r in self.conn.execute(
            "SELECT * FROM release_records WHERE module_id=?", (module_id,))]
        returns = [dict(r) for r in self.conn.execute(
            "SELECT * FROM return_records WHERE module_id=?", (module_id,))]
        inspections = [dict(r) for r in self.conn.execute(
            "SELECT * FROM inspection_results WHERE module_id=? ORDER BY ran_at",
            (module_id,))]
        pickups = [dict(r) for r in self.conn.execute(
            "SELECT * FROM pickup_records WHERE module_id=?", (module_id,))]
        bookings = [dict(r) for r in self.conn.execute(
            "SELECT * FROM bookings WHERE module_scope_id=? ORDER BY created_at",
            (module_id,))]
        return {
            "module": module, "origin_order": origin, "reports": reports,
            "takeover_orders": orders, "vouchers": vouchers, "slots": slots,
            "releases": releases, "return_records": returns,
            "inspection_results": inspections, "pickup_records": pickups,
            "scope_bookings": bookings,
        }

    def slot_trace(self) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            """SELECT s.slot_no, s.rack_id, s.state AS slot_state, s.arrived_at,
                      s.opened_at, m.id AS module_id, m.serial, m.label AS module_label,
                      t.id AS tier_id, t.name AS tier_name,
                      t.consumed_by_booking_id, t.consumed_at,
                      ir.id AS result_id, ir.booking_id AS result_booking,
                      ir.ran_at AS result_at, ir.outcome
               FROM slots s
               LEFT JOIN modules m ON m.id=s.module_id
               LEFT JOIN inspection_tiers t ON t.slot_no=s.slot_no
               LEFT JOIN inspection_results ir ON ir.tier_id=t.id
               ORDER BY s.slot_no, t.id"""
        ).fetchall()
        return [dict(r) for r in rows]

    def record_replay_run(
        self,
        run_id: str,
        checkpoint: str,
        mutation: str,
        scope: dict[str, Any],
        delivery_allowed: bool,
        summary: str,
        *,
        branch_db: str | None = None,
    ) -> None:
        self.conn.execute(
            """INSERT OR REPLACE INTO gear_replay_runs(id, base_checkpoint, branch_db,
                                                       mutation, contract,
                                                       releasable_scope_json,
                                                       delivery_allowed, summary, at)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            (run_id, checkpoint, branch_db, mutation, scope.get("contract", self.get_contract()),
             jdumps(scope), 1 if delivery_allowed else 0, summary, ts()),
        )
        self.conn.commit()

    def replay_runs(self) -> list[sqlite3.Row]:
        return list(self.conn.execute("SELECT * FROM gear_replay_runs ORDER BY at"))

    def verify(self) -> list[str]:
        problems: list[str] = []

        # Voucher fingerprints and frozen-time invariants.
        for v in self.conn.execute("SELECT * FROM custody_vouchers"):
            ev = jloads(v["evidence_json"], {})
            if fingerprint(ev, prefix="vch") != v["fingerprint"]:
                problems.append(f"voucher {v['id']} fingerprint mismatch")
            order = self.conn.execute(
                "SELECT state, sign_kind FROM takeover_orders WHERE id=?", (v["order_id"],)
            ).fetchone()
            if not order or order["state"] != "signed" or order["sign_kind"] != "real":
                problems.append(f"voucher {v['id']} not backed by a real signed order")
            rev = self.conn.execute(
                "SELECT effective_at FROM control_revisions WHERE id=?", (v["revision_id"],)
            ).fetchone()
            if rev and rev["effective_at"] > v["signed_at"]:
                problems.append(f"voucher {v['id']} froze a revision not effective at sign")

        # Every signed order has a voucher (the happy/valid path) unless it was
        # rejected for an expired period; expired signs must not have vouchers.
        for o in self.conn.execute(
            "SELECT o.id, o.state, o.signed_at, p.due_at FROM takeover_orders o "
            "JOIN origin_orders oo ON oo.id=o.origin_order_id "
            "JOIN loan_periods p ON p.id=oo.loan_period_id WHERE o.state='signed'"
        ):
            v = self.conn.execute(
                "SELECT id FROM custody_vouchers WHERE order_id=?", (o["id"],)
            ).fetchone()
            expired = o["signed_at"] > o["due_at"]
            if expired and v is not None:
                problems.append(f"expired order {o['id']} wrongly got voucher {v['id']}")
            if not expired and v is None:
                problems.append(f"signed in-period order {o['id']} has no voucher")

        # At most one release per module; release implies open slot + reset state.
        for r in self.conn.execute("SELECT module_id, COUNT(*) c FROM release_records GROUP BY module_id"):
            if r["c"] != 1:
                problems.append(f"module {r['module_id']} has {r['c']} release records")
        for r in self.conn.execute("""SELECT rr.module_id, rr.slot_no, rr.permission_after,
                                             s.state AS slot_state, m.test_permission_state
                                      FROM release_records rr
                                      JOIN slots s ON s.slot_no=rr.slot_no
                                      JOIN modules m ON m.id=rr.module_id"""):
            if r["slot_state"] != "open":
                problems.append(f"released module {r['module_id']} slot {r['slot_no']} not open")
            if r["permission_after"] != "warehouse_reset":
                problems.append(f"release {r['module_id']} did not reset permission")

        # Tier uniqueness: one consumed tier has exactly one result and booking.
        for t in self.conn.execute("SELECT * FROM inspection_tiers WHERE consumed_at IS NOT NULL"):
            n = self.conn.execute(
                "SELECT COUNT(*) c FROM inspection_results WHERE tier_id=?", (t["id"],)
            ).fetchone()["c"]
            if n != 1:
                problems.append(f"tier {t['id']} consumed but has {n} results")
            if t["consumed_by_booking_id"] is None:
                problems.append(f"tier {t['id']} consumed without booking")
        for ir in self.conn.execute("SELECT tier_id, COUNT(*) c FROM inspection_results GROUP BY tier_id"):
            if ir["c"] > 1:
                problems.append(f"tier {ir['tier_id']} has {ir['c']} inspection results")

        # Pickup integrity: delivered bookings have exactly one record and the
        # person was not revoked at delivery.
        for p in self.conn.execute("SELECT * FROM pickup_records"):
            person = self.conn.execute(
                "SELECT pickup_revoked_at FROM people WHERE id=?", (p["person_id"],)
            ).fetchone()
            if person["pickup_revoked_at"] and person["pickup_revoked_at"] <= p["delivered_at"]:
                problems.append(f"pickup {p['id']} delivered to revoked person {p['person_id']}")
            b = self.conn.execute("SELECT state FROM bookings WHERE id=?", (p["booking_id"],)).fetchone()
            if b["state"] != "fulfilled":
                problems.append(f"pickup {p['id']} booking {p['booking_id']} not fulfilled")

        # Workbench periods must not overlap on a bench.
        rows = self.conn.execute(
            "SELECT bench_id, start_at, end_at FROM workbench_periods ORDER BY bench_id, start_at"
        ).fetchall()
        last: dict[str, str] = {}
        for r in rows:
            if r["bench_id"] in last and last[r["bench_id"]] > r["start_at"]:
                problems.append(f"workbench {r['bench_id']} overlapping sold periods at {r['start_at']}")
            last[r["bench_id"]] = r["end_at"]

        return problems


# ---------------- CLI ----------------

def _print_table(title: str, rows: list[sqlite3.Row] | list[dict[str, Any]],
                 columns: list[str]) -> None:
    print(f"\n== {title} ==")
    if not rows:
        print("  (空)")
        return
    print("  " + " | ".join(columns))
    for r in rows:
        d = dict(r)
        print("  " + " | ".join(str(d.get(c, "")) for c in columns))


def _cmd_demo(args: argparse.Namespace) -> int:
    import gear_scenarios
    return gear_scenarios.run_demo(args.db)


def _cmd_init(args: argparse.Namespace) -> int:
    with GearDesk(args.db).init_schema() as d:
        print(f"OK  已初始化器材柜台数据库 {d.path}（合同：{d.get_contract()}）")
    return 0


def _cmd_verify(args: argparse.Namespace) -> int:
    with GearDesk(args.db) as d:
        problems = d.verify()
        if problems:
            print("校验发现问题：", file=sys.stderr)
            for p in problems:
                print(" -", p, file=sys.stderr)
            return 1
        print("OK  凭件指纹/签收链、借期、修订冻结、槽位开放、档位唯一、交付许可全部一致")
    return 0


def _cmd_status(args: argparse.Namespace) -> int:
    with GearDesk(args.db) as d:
        _print_table("受管设备", d.conn.execute("SELECT id,name,role FROM devices ORDER BY id"),
                     ["id", "name", "role"])
        _print_table("模组与试验权限", d.conn.execute(
            "SELECT id,device_id,serial,label,seq,test_permission_state FROM modules ORDER BY device_id,seq"),
            ["id", "device_id", "serial", "label", "seq", "test_permission_state"])
        _print_table("实物槽位", d.slot_trace(),
                    ["slot_no", "rack_id", "slot_state", "module_id", "opened_at",
                     "tier_name", "consumed_by_booking_id", "result_booking", "result_at"])
        _print_table("责任凭件", d.conn.execute(
            "SELECT id,order_id,module_id,loan_period_id,revision_id,revision_version,state,compiled_at "
            "FROM custody_vouchers ORDER BY compiled_at"),
            ["id", "order_id", "module_id", "loan_period_id", "revision_id",
             "revision_version", "state", "compiled_at"])
        _print_table("预约", d.conn.execute(
            "SELECT id,kind,person_id,target_slot_no,state,assigned_slot_no,defer_used,paid "
            "FROM bookings ORDER BY created_at"),
            ["id", "kind", "person_id", "target_slot_no", "state", "assigned_slot_no",
             "defer_used", "paid"])
        _print_table("释放/交回", d.conn.execute(
            "SELECT id,module_id,slot_no,contract,released_at FROM release_records ORDER BY released_at"),
            ["id", "module_id", "slot_no", "contract", "released_at"])
        _print_table("交付记录", d.conn.execute(
            "SELECT id,booking_id,module_id,person_id,delivered_at FROM pickup_records ORDER BY delivered_at"),
            ["id", "booking_id", "module_id", "person_id", "delivered_at"])
    return 0


def _cmd_chain(args: argparse.Namespace) -> int:
    with GearDesk(args.db) as d:
        chain = d.chain(args.module_id)
        print(json.dumps(chain, ensure_ascii=False, indent=2, default=str))
    return 0


def _cmd_audit(args: argparse.Namespace) -> int:
    with GearDesk(args.db) as d:
        sql = "SELECT seq, at, actor, action, result, error_code, detail_json FROM audit_events"
        clauses, params = [], []
        if args.action:
            clauses.append("action LIKE ?")
            params.append(f"%{args.action}%")
        if args.errors_only:
            clauses.append("result != 'ok'")
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY seq DESC LIMIT ?"
        params.append(args.limit)
        rows = d.conn.execute(sql, params).fetchall()
        for r in reversed(rows):
            detail = jloads(r["detail_json"], {})
            extra = f" {r['error_code']}" if r["error_code"] else ""
            print(f"#{r['seq']:>4} {r['at']} {r['actor']:<18} {r['action']:<28} "
                  f"{r['result']}{extra}  {jdumps(detail)}")
    return 0


def _cmd_replays(args: argparse.Namespace) -> int:
    with GearDesk(args.db) as d:
        rows = d.replay_runs()
        if not rows:
            print("尚无重放结论；运行 ./gear demo 生成")
            return 0
        for r in rows:
            scope = jloads(r["releasable_scope_json"], {})
            print(f"[{r['id']}] mutation={r['mutation']} contract={r['contract']} "
                  f"delivery_allowed={r['delivery_allowed']}")
            print(f"  branch: {r['branch_db']}")
            print(f"  scope: {jdumps(scope)}")
            print(f"  结论: {r['summary']}")
    return 0


def _cmd_report(args: argparse.Namespace) -> int:
    with GearDesk(args.db) as d:
        row = d.receive_return_report(
            args.report_id, args.module_id, received_at=args.at, reported_by=args.by,
            arrived_slot_no=args.slot, arrived_at=args.arrived_at)
        print(f"OK  归还资料已接收 {row['id']}（{row['module_id']} @ {row['received_at']}）")
    return 0


def _cmd_order_open(args: argparse.Namespace) -> int:
    with GearDesk(args.db) as d:
        row = d.open_takeover_order(args.order_id, args.report_id, args.cabinet, at=args.at)
        print(f"OK  接管单已开 {row['id']}：旧机 {row['old_device_id']} -> 恢复柜 {row['new_device_id']}")
    return 0


def _cmd_order_claim(args: argparse.Namespace) -> int:
    with GearDesk(args.db) as d:
        row = d.claim_takeover(args.order_id, args.actor, at=args.at)
        print(f"OK  已领接管单 {row['id']}（claimed_at={row['claimed_at']}）；尚未签收不转归属")
    return 0


def _cmd_order_sign(args: argparse.Namespace) -> int:
    with GearDesk(args.db) as d:
        row = d.sign_takeover(args.order_id, args.signer, args.signature or "cli-signature", at=args.at)
        print(f"OK  真实签收完成 {row['id']} @ {row['signed_at']}（sign_kind={row['sign_kind']}）")
    return 0


def _cmd_voucher(args: argparse.Namespace) -> int:
    with GearDesk(args.db) as d:
        v = d.compile_voucher(args.voucher_id, args.order_id, at=args.at)
        print(f"OK  责任凭件 {v['id']}：{v['module_id']} 借期 {v['loan_period_id']}，"
              f"冻结修订 {v['revision_id']}#v{v['revision_version']}，指纹 {v['fingerprint']}")
    return 0


def _cmd_release(args: argparse.Namespace) -> int:
    with GearDesk(args.db) as d:
        out = d.release_module(args.module_id, at=args.at, contract=args.contract, actor=args.actor)
        if out.get("already_released"):
            print(f"OK  {args.module_id} 已释放过，幂等返回原记录 {out['release']['id']}")
        else:
            r = out["release"]
            print(f"OK  实物释放 {args.module_id} -> 第 {r['slot_no']} 格开放 @ {out['slot_opened_at']}；"
                  f"试验权限 {r['permission_before']} -> {r['permission_after']}（合同 {r['contract']}）")
    return 0


def _cmd_booking_add(args: argparse.Namespace) -> int:
    with GearDesk(args.db) as d:
        row = d.submit_booking(
            args.booking_id, args.kind, args.person, device_id=args.device,
            module_scope_id=args.module, target_slot_no=args.slot,
            window_start=args.window_start, window_end=args.window_end,
            paid=args.paid, amount_cents=args.amount, defer_grids=args.defer, at=args.at)
        print(f"OK  预约已受理 {row['id']} kind={row['kind']} state={row['state']}")
    return 0


def _cmd_checkin(args: argparse.Namespace) -> int:
    with GearDesk(args.db) as d:
        row = d.check_in_booking(args.booking_id, at=args.at)
        print(f"OK  签到 {row['id']} @ {row['checked_in_at']}")
    return 0


def _cmd_inspect(args: argparse.Namespace) -> int:
    with GearDesk(args.db) as d:
        row = d.run_inspection(args.booking_id, at=args.at, gauge_id=args.gauge)
        print(f"OK  实际检查结果 {row['id']}：预约 {row['booking_id']} 进入第 {row['slot_no']} 格 "
              f"档位 {row['tier_id']} 模组 {row['module_id']}，结果 {row['outcome']} @ {row['ran_at']}")
    return 0


def _cmd_pickup(args: argparse.Namespace) -> int:
    with GearDesk(args.db) as d:
        out = d.deliver_pickup(args.booking_id, at=args.at, actor=args.actor)
        if out.get("already_delivered"):
            print(f"OK  预约 {args.booking_id} 已交付过：{out['pickup']['id']}")
        else:
            p = out["pickup"]
            print(f"OK  交付 {p['id']}：预约 {p['booking_id']} -> 来客 {p['person_id']}，"
                  f"模组 {p['module_id']} @ {p['delivered_at']}")
    return 0


def _cmd_permit_revoke(args: argparse.Namespace) -> int:
    with GearDesk(args.db) as d:
        d.revoke_pickup_qualification(args.person, args.reason, at=args.at, actor=args.actor)
        print(f"OK  已撤销 {args.person} 的领取资质 @ {args.at or 'now'}（凭件不受影响）")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="gear", description="夜间训练器材交回、责任凭件与器材库分槽释放柜台")
    p.add_argument("--db", default=os.environ.get("GEAR_DB", str(DEFAULT_DB)),
                   help="SQLite 数据库路径（默认 data/gear.db）")
    sub = p.add_subparsers(dest="cmd", required=True)

    def add_db(sp: argparse.ArgumentParser) -> None:
        # SUPPRESS so a main-level --db (before the subcommand) is not
        # overwritten by the subparser default; passing --db after the
        # subcommand still sets the same namespace attribute.
        sp.add_argument("--db", default=argparse.SUPPRESS,
                        help="SQLite 数据库路径（默认 data/gear.db）")

    sp = sub.add_parser("demo", help="重建 data/gear.db 并跑完两段演练与两个重放分支")
    add_db(sp); sp.set_defaults(func=_cmd_demo)

    sp = sub.add_parser("init", help="初始化数据库 schema"); add_db(sp)
    sp.set_defaults(func=_cmd_init)

    sp = sub.add_parser("verify", help="一致性校验"); add_db(sp)
    sp.set_defaults(func=_cmd_verify)

    sp = sub.add_parser("status", help="查看设备/模组/槽位/凭件/预约/释放/交付")
    add_db(sp); sp.set_defaults(func=_cmd_status)

    sp = sub.add_parser("replays", help="列出重放分支结论"); add_db(sp)
    sp.set_defaults(func=_cmd_replays)

    sp = sub.add_parser("audit", help="查看审计事件（含被拒规则）"); add_db(sp)
    sp.add_argument("--action", help="按动作名模糊过滤，如 warehouse.release")
    sp.add_argument("--errors-only", action="store_true", help="只看被拒/延迟事件")
    sp.add_argument("--limit", type=int, default=40)
    sp.set_defaults(func=_cmd_audit)

    sp = sub.add_parser("chain", help="查看一只模组的完整记录链")
    add_db(sp); sp.add_argument("module_id"); sp.set_defaults(func=_cmd_chain)

    sp = sub.add_parser("report-receive", help="接收归还资料")
    add_db(sp)
    sp.add_argument("report_id"); sp.add_argument("module_id")
    sp.add_argument("--at"); sp.add_argument("--by", default="recovery_cabinet")
    sp.add_argument("--slot", type=int); sp.add_argument("--arrived-at")
    sp.set_defaults(func=_cmd_report)

    sp = sub.add_parser("order-open", help="据归还报告开接管单（关联原单新旧机）")
    add_db(sp)
    sp.add_argument("order_id"); sp.add_argument("report_id"); sp.add_argument("--cabinet", required=True)
    sp.add_argument("--at"); sp.set_defaults(func=_cmd_order_open)

    sp = sub.add_parser("order-claim", help="领单（只领到接管单）")
    add_db(sp); sp.add_argument("order_id"); sp.add_argument("--actor", required=True)
    sp.add_argument("--at"); sp.set_defaults(func=_cmd_order_claim)

    sp = sub.add_parser("order-sign", help="真实签收")
    add_db(sp); sp.add_argument("order_id"); sp.add_argument("--signer", required=True)
    sp.add_argument("--signature"); sp.add_argument("--at")
    sp.set_defaults(func=_cmd_order_sign)

    sp = sub.add_parser("voucher", help="责任席编责任凭件")
    add_db(sp); sp.add_argument("voucher_id"); sp.add_argument("order_id"); sp.add_argument("--at")
    sp.set_defaults(func=_cmd_voucher)

    sp = sub.add_parser("release", help="器材库实物释放 + 权限重置")
    add_db(sp); sp.add_argument("module_id"); sp.add_argument("--at")
    sp.add_argument("--contract", choices=[CONTRACT_PER_SLOT, CONTRACT_WHOLE_SET])
    sp.add_argument("--actor", default="器材库"); sp.set_defaults(func=_cmd_release)

    sp = sub.add_parser("booking-add", help="受理预约")
    add_db(sp)
    sp.add_argument("booking_id"); sp.add_argument("kind",
                   choices=["paid_single_module", "independent_demo", "next_shift_pickup"])
    sp.add_argument("person"); sp.add_argument("--device"); sp.add_argument("--module")
    sp.add_argument("--slot", type=int); sp.add_argument("--window-start")
    sp.add_argument("--window-end"); sp.add_argument("--paid", action="store_true")
    sp.add_argument("--amount", type=int, default=0); sp.add_argument("--defer", type=int, default=0)
    sp.add_argument("--at"); sp.set_defaults(func=_cmd_booking_add)

    sp = sub.add_parser("booking-checkin", help="预约签到（逾期拒绝）")
    add_db(sp); sp.add_argument("booking_id"); sp.add_argument("--at")
    sp.set_defaults(func=_cmd_checkin)

    sp = sub.add_parser("inspect", help="运行检查/演示并记录实际结果")
    add_db(sp); sp.add_argument("booking_id"); sp.add_argument("--at"); sp.add_argument("--gauge")
    sp.set_defaults(func=_cmd_inspect)

    sp = sub.add_parser("pickup", help="器材库按许可交付下班器材")
    add_db(sp); sp.add_argument("booking_id"); sp.add_argument("--at"); sp.add_argument("--actor", default="器材库")
    sp.set_defaults(func=_cmd_pickup)

    sp = sub.add_parser("permit-revoke", help="撤销某来客的领取资质")
    add_db(sp); sp.add_argument("person"); sp.add_argument("--reason", required=True)
    sp.add_argument("--at"); sp.add_argument("--actor", default="器材库")
    sp.set_defaults(func=_cmd_permit_revoke)

    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args) or 0)
    except GearError as exc:
        print(f"ERROR  {exc}", file=sys.stderr)
        return 2
    except sqlite3.Error as exc:
        print(f"DATABASE ERROR: {exc}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
