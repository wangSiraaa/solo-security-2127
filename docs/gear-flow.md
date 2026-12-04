# 夜间器材交回 — 责任凭件与分槽释放流程

对应 `gear_desk.py` / `gear_scenarios.py`。所有时间为 2026-12-04 夜间虚构时间线，
可由 `./gear demo` 重建到 `data/gear.db` 与 `data/replay/gear-*.db`。

## 主流程（黄金路径）

```mermaid
flowchart TD
  A[训练馆原交领回单<br/>origin_orders：实际关联旧机训练台 + 模组 + 受管借期] --> B[恢复柜接收归还资料<br/>return_reports + 实物槽位 docked]
  B --> C[开接管单 takeover_orders<br/>old_device=原单旧机 / new_device=恢复柜]
  C --> D[领单 claim<br/>state=claimed —— 仅领到接管单]
  D --> E{真实签收 sign<br/>sign_kind=real + 签名 + 签收时刻}
  E -- 未签收/仅领单 --> X[半单不转归属<br/>VOUCHER_NOT_SIGNED]
  E -- 签收晚于借期 due --> Y[LOAN_PERIOD_EXPIRED<br/>不能补签回溯]
  E -- 借期内 --> F[责任席编责任凭件 custody_vouchers<br/>冻结借期段 + 原单新旧机 + 签收时生效修订]
  F --> G{器材库营业合同}
  G -- whole_set 整套 --> H[同设备全部模组凭件齐才释放<br/>WHOLE_SET_NOT_COMPLETE]
  G -- per_slot 分槽 选定 --> I[逐槽实物释放 slots.open<br/>模拟试验权限重置 warehouse_reset<br/>写 release/return 记录]
  I --> J{下班领取 deliver_pickup}
  J -- 来客资质已撤销 --> K[PICKUP_PERMIT_REVOKED<br/>尝试入 pickup_attempts，不交付]
  J -- 无 pickup:module 许可 --> L[PICKUP_PERMIT_MISSING]
  J -- 许可有效 + 模组已释放 --> M[交付 pickup_records<br/>实际领用人 + 许可快照<br/>模组 next_shift_held]
```

## 场景 A：第 3 格 / 第 4 格与唯一检查档

```mermaid
sequenceDiagram
  participant Y as 学员乙（付费一格预约 bk-yi）
  participant D as 独立单槽演示 bk-demo（可推迟一格）
  participant W as 器材库/检查档
  participant S3 as 第3格 tier-s3-1（仅一个档）
  participant S4 as 第4格 tier-s4-1（迟归模组 mod-g4）
  Note over S3: mod-g3 19:12 实到；19:25 凭件齐 → 槽开放
  Y->>W: 19:40 准时签到（窗口 19:30–20:30，已付费）
  W->>S3: 19:45 占用唯一检查档，insp-yi pass（mod-g3）
  D->>W: 19:48 签到，19:50 请求同一档
  W-->>D: 同格档已用不可复用 → 顺延一格；第4格未开放 SLOT_NOT_OPEN
  Note over S4: mod-g4 20:12 才到；20:20 签收；20:25 槽实际开放
  D->>W: 20:35 重跑（defer_used=1）
  W->>S4: 分配 tier-s4-1，insp-demo pass（mod-g4）
```

关键断言：`insp-yi` 在第 3 格、`insp-demo` 在第 4 格且 `ran_at >= slots.opened_at=20:25`；
`tier-s3-1` 只被 `bk-yi` 消费一次；第三次同格请求得到 `TIER_ALREADY_USED_IN_SLOT`。

## 变异分支

| 分支 | 分叉点快照 | 单一变异 | 必须观察到的结果 |
|---|---|---|---|
| `gear-claim-only` | `snapshots/gear-night-claimed.db`（两件均 claimed） | `mod-n2` 不做真实签收 | 凭件/释放范围只剩 `mod-n1`；第 8 格 `docked`；整套合同范围为空 |
| `gear-permit-revoked` | `snapshots/gear-night-ready.db`（两件凭件有效、槽已开） | 仅撤销 `visitor-qian` 的领取资质 | 钱序 `PICKUP_PERMIT_REVOKED` 不交付；孙和正常；赵六 `PICKUP_PERMIT_MISSING` |

同一实物的第二次**新**归还上报在释放后一律 `DUPLICATE_RETURN_CLOSED`，
不新增凭件/释放/交回/交付记录，也不把权限从已交付状态重开。
