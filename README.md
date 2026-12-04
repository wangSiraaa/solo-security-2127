# 本地账号恢复柜台

> **同仓库另有第二套演练：夜间训练器材交回 / 责任凭件 / 器材库分槽释放柜台。**
> 入口 `./gear demo`、代码 `gear_desk.py` + `gear_scenarios.py` + `tests/test_gear.py`，
> 完整说明见文末「夜间训练器材交回柜台（`gear_desk`）」一节。

结论先说：**会。两份看起来不同的确认，可能通过“补发时依赖的旧凭据”或“同步关系”追到同一把旧钥匙/同一个同步根。** 本柜台不按确认数量判断，而按来源血缘的闭包判断：两份确认的根集合/血缘闭包只要相交，就不算两个独立来源。

纯 Python 标准库 + SQLite。所有申请、接管单、来源关系、拒绝记录和设置修订都在本地数据库里；进程重启后仍可复查。

## 30 秒运行

```bash
./desk demo                 # 重建 data/desk.db 并跑完所有桌面演练
./desk verify               # 检查接管单证据数、销毁记录、设置修订一致性
./desk status               # 查看虚构账号、接管单、旧机草稿
./desk history --all-branches
./desk replays
python3 -m unittest discover -s tests -v
```

演示结束后：

- `data/desk.db`：主柜台，保存 5 个虚构账号和主时间线真实提交的设置。
- `data/snapshots/dana-base.db`：Dana 同一笔已办成接管的分叉快照。
- `data/replay/dana-paper-loss.db`：重放“纸册先报失”的分支。
- `data/replay/dana-witness-correction.db`：重放“见证记录先更正”的分支。

这些都是普通 SQLite 文件，重启后可用 `./desk ...` 或 `sqlite3` 复查。

## 判定规则

1. 登记设备、纸质恢复册、见证席、设备钥匙等来源。
2. 补发凭据时用 `credential_dependencies` 明确记录它依赖哪些旧凭据。
3. 来源血缘包括：
   - 显式同步/依赖边；
   - 凭据补发依赖边传递到的旧凭据来源；
   - 相同的 `root_id` 同步根。
4. 两份确认只有同时满足以下条件，程序才会开接管单：
   - 确认材料仍保留；
   - 来源状态为 `valid` 且未过 `valid_until`；
   - 两个血缘闭包不相交、根不同。
5. 接管单的 `order_evidence` **恰好两行**，只固化本次选中的两份证据、根、血缘和指纹。
6. 同一轮未选中的第三份确认会被销毁陈述和签名（`retained=0`，`statement/signature/signer/device_id=NULL`），只保留用于接收撤销通知的来源 ID。它不能回填旧单。
7. 开单后，新机还要：
   - `order-claim`：领单；
   - `order-sign`：签收接管确认；
   - 然后才能 `setting-change`。
8. 旧设备上只开始、未确认的设置变更保持 `pending`；接管不会携带或落地该草稿。

## 虚构账号与对应演练

| 账号 | 场景 | 结果 |
|---|---|---|
| `acct-alice` | 纸册 + 见证席两条独立来源 | 接管成功，`auto_lock_minutes: 30 -> 5` |
| `acct-bob` | 先让纸册/见证席独立办成；再把见证来源改成纸册的同步副本 | 第一笔成功并留下真实修订；血缘变更后 `ord-bob-1` 被重新校验为 `paused`，第二笔申请报 `NO_INDEPENDENT_PAIR`，不生成 `ord-bob-2` |
| `acct-carol` | 接管单已开、新机已领单但未签收；旧机有未确认草稿 | 旧机搭车、旧机直接提交、旧机代签收、新机未签收改设置全部被拒；新机签收后才能改设置；旧草稿仍 `pending` |
| `acct-eric` | 平板和由它同步的手机各签一次；另有补发凭据追到旧主钥匙 | 两次签名存在，但共享同步根/旧钥匙血缘，不能凑成两份独立证明 |
| `acct-dana` | 三条合格证明与两种明早前后续 | 程序选“纸册 + 设备钥匙”；从同一已完成快照重放两种撤销 |

## 来源关系图

关键关系如下；完整输出保存在 `docs/source-graph.mmd`，也可用 `./desk graph --format mermaid` 重新生成。实线表示补发凭据对旧凭据的信任依赖，虚线表示同步副本；Bob 的边是演练中“把一条来源改成另一条同步副本”后产生的。

```mermaid
flowchart LR
  classDef paper fill:#fff4ce,stroke:#8a6d00;
  classDef witness fill:#e3f2fd,stroke:#1565c0;
  classDef key fill:#e8f5e9,stroke:#2e7d32;
  classDef oldkey fill:#ffebee,stroke:#c62828;
  classDef person fill:#f3e5f5,stroke:#6a1b9a;
  classDef source fill:#f5f5f5,stroke:#666;
  subgraph acct_dana["Dana Example (acct-dana)"]
    src_dana_key["可留到次晨的 K-17 设备钥匙"]
    class src_dana_key key;
    src_dana_oldkey["K-17 补发所依赖的旧钥匙根"]
    class src_dana_oldkey oldkey;
    src_dana_paper["随人出差的 D-7 纸册"]
    class src_dana_paper paper;
    src_dana_witness["晚间换班 W-3 见证席"]
    class src_dana_witness witness;
  end
  subgraph acct_eric["Eric Example (acct-eric)"]
    src_eric_tablet["平板本地钥匙"]
    class src_eric_tablet key;
    src_eric_phone["从平板同步出的手机钥匙"]
    class src_eric_phone key;
    src_eric_laptop["补发后的笔电钥匙"]
    class src_eric_laptop key;
    src_eric_oldkey["2025 旧主钥匙"]
    class src_eric_oldkey oldkey;
  end
  src_bob_witness -.->|同步副本| src_bob_paper
  src_eric_phone -.->|同步副本| src_eric_tablet
  src_dana_key -->|补发凭据依赖旧凭据| src_dana_oldkey
  src_eric_laptop -->|补发凭据依赖旧凭据| src_eric_oldkey
```

也可随时生成最新图：

```bash
./desk graph --format mermaid
./desk graph --account acct-dana --format ascii
```

## Dana：同一笔已办成接管的两种重放

初始三条合格来源：

- `src-dana-paper`：随人出差的纸册；
- `src-dana-witness`：晚间换班见证席；
- `src-dana-key`：可留到次晨 09:00 的设备钥匙；该钥匙凭据补发时依赖 `src-dana-oldkey`。

程序的选择策略是：

1. 过滤当前有效、未过期的确认；
2. 枚举血缘/根互不相交的两份组合；
3. 按风险分和稳定 ID 排序；
4. 本轮选择 **设备钥匙 + 纸册**（数据库中顺序为 `src-dana-key,src-dana-paper`），不选见证席；
5. 当前两份已足够，因此决定 **暂不额外当面换证**。

同一笔 `ord-dana` 已在 20:20 签收，并在 20:25 把设置从 `30` 改成 `10`。随后从同一个 `dana-base.db` 分叉出两个未来：

| 重放分支 | 撤销的来源 | 是否在冻结的两份证据中 | 原接管单/新机能否办事 | 截止前处理 |
|---|---|---:|---|---|
| `paper-loss` | 纸册 | 是 | **必须暂停**；再改 `10 -> 5` 被 `EVIDENCE_REVOKED` 拒绝，订单变 `paused` | 不能用已丢弃的 `cnf-dana-witness` 补签昨天的单；07:15 程序判断本人到场可立新单，07:20 建立新的当面信任根和 `ord-dana-remedy`，07:45 成功改成 `5` |
| `witness-correction` | 当班见证来源 | 否；它正是未选用且材料已销毁的第三来源 | **仍可办事**；纸册+钥匙仍有效且独立，01:15 成功改成 `5` | 不需要当面换证 |

两个分支都尝试把旧见证确认回填到 `ord-dana`，结果都是：

```text
THIRD_PROOF_DISCARDED: 第三份证明材料已丢弃，不能补签或回填昨天已冻结的接管单
```

注意：纸册报失分支里，见证来源在该替代未来中并没有被更正、仍然有效；但因为它的证明材料在开单时已按规则销毁，仍然不能拿来补签昨天的单。合法路径只能是本人重新到场、建立新来源/新申请/新接管单。

持久化的重放结论：

```bash
./desk replays
```

数据库本身也是普通 SQLite 文件；若机器上装有 `sqlite3`，也可直接查询 `replay_runs` 表。

## 重启后复查“哪次设置真的改过”

只有成功提交才会写 `setting_revisions` 并更新当前 `settings`。被拒绝的尝试只进 `audit_events`，不会产生修订。

```bash
./desk history --all-branches
```

主库当前真实修订：

```text
#1 acct-alice 30 -> 5  order=ord-alice-1
#2 acct-bob   30 -> 5  order=ord-bob-1
#3 acct-carol 30 -> 7  order=ord-carol
#4 acct-dana  30 -> 10 order=ord-dana
```

分支库中额外的真实修订：

```text
witness-correction: ord-dana         10 -> 5 at 2026-11-27T01:15
paper-loss:         ord-dana-remedy  10 -> 5 at 2026-11-27T07:45
```

纸册报失分支中对原 `ord-dana` 的 `10 -> 5` 请求没有修订；该订单状态为 `paused`。

## 手工命令流

可以在临时库中手工提交一笔申请：

```bash
DB=/tmp/recovery-counter.db

./desk init --db "$DB"
./desk account-add acct-t Taro --db "$DB"
./desk device-add dev-old acct-t old-phone --role old --db "$DB"
./desk device-add dev-new acct-t new-phone --role new --db "$DB"

./desk source-add src-p acct-t paper_booklet "P-1 paper booklet" --db "$DB"
./desk source-add src-w acct-t witness_desk "W-1 witness" --db "$DB"
./desk credential-add c-p acct-t src-p paper-code --db "$DB"
./desk credential-add c-w acct-t src-w witness-code --db "$DB"

./desk application-submit app-t acct-t --old dev-old --new dev-new \
  --deadline 2026-11-27T08:00:00 --db "$DB"
./desk confirm c1 acct-t src-p --app app-t --credential c-p --db "$DB"
./desk confirm c2 acct-t src-w --app app-t --credential c-w --db "$DB"

./desk order-issue app-t ord-t --db "$DB"
./desk order-claim ord-t dev-new --db "$DB"

# 尚未 order-sign，下面会报 ORDER_NOT_EFFECTIVE：
./desk setting-change acct-t dev-new 9 --order ord-t --db "$DB" || true

./desk order-sign ord-t dev-new --db "$DB"
./desk setting-change acct-t dev-new 9 --order ord-t --db "$DB"
./desk history --db "$DB"
```

补发依赖和同步副本：

```bash
./desk credential-reissue c-key-2 acct-dana src-dana-key night-key \
  --parent cred-dana-oldkey --db data/desk.db

./desk source-link-sync src-bob-witness src-bob-paper \
  --note "演练：改成同步副本"
```

撤销来源与程序换证判断：

```bash
./desk source-revoke src-dana-paper "paper booklet lost" \
  --at 2026-11-26T23:05:00

./desk remedy-decide ord-dana \
  --at 2026-11-27T07:15:00
```

## 代码地图

- `recovery_desk.py`：SQLite schema、血缘/独立性判断、申请/接管单/设置状态机、CLI。
- `scenarios.py`：五个虚构账号、Dana 双未来快照重放。
- `tests/test_desk.py`：独立性、同步副本、第三证明销毁、未签收/旧草稿、双分支重放和重启持久化测试。
- `docs/source-graph.mmd`：生成的 Mermaid 来源图。

---

# 夜间训练器材交回柜台（`gear_desk`）

第二套同构但独立的纯标准库 + SQLite 系统，回答题面的夜间换班问题：**同一台训练设备的两只合成测试模组分别在两个领用人手里，夜间交回时，责任席凭真实签认编成责任凭件，器材库按凭件分槽做实物释放与模拟试验权限重置，下班谁能领取由器材库按各自许可决定。**

> 入口：`./gear demo` 一键重建 `data/gear.db` 并跑完两段演练与两个重放分支；`./equipment` 是同一程序的别名启动器，`equipment_desk.py` 导出 `GearDesk / EquipmentDesk`。

## 30 秒运行

```bash
./gear demo                 # 重建 data/gear.db，跑场景 A/B 与两个重放分支
./gear verify               # 凭件指纹、签收链、借期、修订冻结、槽位、档位、交付许可一致性
./gear status               # 设备/模组/槽位/凭件/预约/释放/交付总览
./gear chain mod-g4         # 一只模组的完整记录链（实物槽、交领回单、演示结果、交付）
./gear replays              # 两个变异分支的持久化结论
./gear audit --errors-only  # 所有被拒规则事件（含错误码）
python3 -m unittest discover -s tests -v   # 17 个测试（旧柜台 7 + 器材柜台 10）
```

演示会生成普通 SQLite 复查件：

- `data/gear.db`：主柜台（场景 A 分槽竞争 + 场景 B 黄金路径）。
- `data/snapshots/gear-night-claimed.db`：两件都只领单、未签收的分叉点。
- `data/snapshots/gear-night-ready.db`：两件都真实签收、凭件齐备并已释放的分叉点。
- `data/replay/gear-claim-only.db`：把真签收换成仅领单的分支。
- `data/replay/gear-permit-revoked.db`：凭件有效、仅撤销同一来客领取资质的分支。

## 选定的营业合同：分槽放行（`per_slot`）

程序实现了两种合同并记录对照，本次营业**选定分槽放行**：

| 合同 | 行为 | 代价/收益 |
|---|---|---|
| `whole_set` 整套确认再开放 | 同设备所有模组凭件齐备前，任何槽都不释放（`WHOLE_SET_NOT_COMPLETE`） | 省下逐槽重查；只归还一只时，下班不能借出整套 |
| **`per_slot` 分槽放行（选定）** | 每只模组凭自己的真实签收+借期+修订凭件独立释放；早到槽先服务，迟归槽保持关闭且可证明 | 需要逐槽核验，但早到的学员不必等迟到的模组 |

合同存在 `meta.business_contract`，`release --contract whole_set` 可切到整套策略；`plan_release(device_id, contract=...)` 给出每只模组的 `eligible_now / reasons` 与可释放/关闭范围。

## 题面场景 A 的实测时间线（2026-12-04 夜，设备 `dev-grid`）

两只模组：`mod-g3`（序列号 `SN-TM-GRID-03`，第一只）实到**第 3 格**；`mod-g4`（`SN-TM-GRID-04`，第二只）**第 4 格才到**。第 3 格只有一个检查档 `tier-s3-1`（配现场检具 `jg-01`）。管控修订 `rev-grid-v2`（`NIGHT_PERSLOT_CONTRACT`）18:00 启用，两张凭件都冻结 `rev-grid-v2#v2`。

| 时刻 | 事实 | 记录/结果 |
|---|---|---|
| 19:10–19:25 | 第一只上报→第3格实到→开接管单 `ord-ret-g3`→领单→**真实签收** 19:20→凭件 `vch-g3`（冻结 v2）→释放 | **第 3 格 19:25 实际开放**，试验权限 `loaned_borrower→warehouse_reset` |
| 19:40 | 学员乙先到、在预约窗口 19:30–20:30 内签到（`bk-yi`，已付费 1200 分，限单用 `mod-g3`） | 逾期才会 `BOOKING_OVERDUE_REBOOK`，本次准时 |
| 19:45 | 乙的检查在第 3 格用唯一档 `tier-s3-1` 完成 | `inspection_results/insp-yi`：`bk-yi → 第3格 → mod-g3 → pass`；档位 `consumed_by=bk-yi` |
| 19:50 | 独立单槽演示 `bk-demo`（受理时允许推迟一格）请求同一档 | 档位已用不可同格再用 → 推迟到第 4 格；第 4 格尚未到/未释放，报 `SLOT_NOT_OPEN`，预约置 `deferred_waiting`（审计可查） |
| 20:10–20:25 | 第二只上报→第4格 20:12 实到→签收 20:20（借期至 23:30，有效）→凭件 `vch-g4` 20:22→释放 | **迟归槽第 4 格 20:25 才实际开放**（`slots.opened_at`） |
| 20:35 | 推迟一格的演示重跑，分配到第 4 格档 `tier-s4-1`（检具 `jg-02` 在校准期） | `insp-demo`：`bk-demo → 第4格 → mod-g4 → pass`，`defer_used=1` |
| 20:41 | 探针预约第三次要求用第 3 格档 | `TIER_ALREADY_USED_IN_SLOT`，拒绝且不产生第二条结果 |

**“哪笔进了哪格、迟归槽何时开放”的查法**：`./gear status` 的实物槽位表、`./gear chain mod-g4`（槽位/接管单/凭件/实际结果链）、`./gear audit` 中 19:50 的 `SLOT_NOT_OPEN` 与 20:35 的成功记录。合同对照（`contract_comparison`）：分槽下第 3 格 19:25 即可服务；整套合同要等最后凭件 20:22 齐备才统一开放。

## 题面场景 B 与两个变异分支（设备 `dev-night`）

`seed_night_base` 登记另一台设备的两只模组 `mod-n1/mod-n2`、两个原领用人（陈岸/林渡）、三个下班预约（钱序、孙和持 `pickup:module`；赵六无许可）和 20:00 启用的修订 `rev-night-v2`。黄金路径：

1. 两件归还资料 `rep-n1/rep-n2` 分别进入第 7、8 格；接管单 `ord-ret-n1/n2` 经**领单→真实签收**（21:15/21:25，均在借期 23:30 前）→责任凭件 `vch-n1/n2`（各冻结 `rev-night-v2#v2`，并记录原单实际关联旧机 `dev-night` 与接收恢复柜 `cab-r2`）。
2. 器材库按分槽合同 21:20/21:30 释放：实物槽 `open`、模拟试验权限重置、写 `release_records` 与 `return_records`。
3. 两件权限、证据均齐后跑领取：钱序 21:40 交付 `pick-res-night-1`、孙和 21:45 交付 `pick-res-night-2`（`pickup_records` 落到实际领用人并固化许可快照）；赵六被 `PICKUP_PERMIT_MISSING` 拒绝。
4. 21:55 用**新报告号**第二次上报同一实物 `mod-n1`：`DUPLICATE_RETURN_CLOSED`——凭件/释放/交回/交付计数全部不变，权限不重开；同一报告号重放则幂等返回。

两个从检查点分叉的重放（结论持久化在 `gear_replay_runs`，`./gear replays` 可查）：

| 分支库 | 变异 | 结果 |
|---|---|---|
| `data/replay/gear-claim-only.db`（从 `gear-night-claimed.db` 复制） | 把 n2 的**真签收换成仅领单**（停在 `claimed`） | n2 编凭件报 `VOUCHER_NOT_SIGNED`、释放报 `RELEASE_BLOCKED_NO_VOUCHER`；可释放范围收缩为 `['mod-n1']`，第 8 格保持 `docked` 未开放；整套合同下范围为空 |
| `data/replay/gear-permit-revoked.db`（从 `gear-night-ready.db` 复制，凭件已还原有效） | **仅撤销同一来客钱序**的领取资质（21:35） | 钱序交付报 `PICKUP_PERMIT_REVOKED` 且无交付记录；孙和凭有效许可正常交付；赵六仍 `PICKUP_PERMIT_MISSING`；两槽仍 `open`、两份凭件仍 `valid` |

## 判定规则与错误码

1. **领单 ≠ 签收**：接管单状态 `issued → claimed（只领到接管单）→ signed（`sign_kind='real'` + 签名）`。未真实签收不能编凭件（`VOUCHER_NOT_SIGNED`），半单不转归属、不释放。
2. **凭件冻结三件事实**：真实签认；原交领回单实际关联的旧机（训练台）/新机（恢复柜）与模组（不一致报 `VOUCHER_OLD_MACHINE_MISMATCH` 等）；签收时刻已生效的最新管控修订（`revision_id/version` 入凭件并做 SHA-256 指纹；签收后才启用的修订不回填）。
3. **借期时效**：签收时刻必须落在该模组当前受管借期 `[started_at, due_at]` 内；过期报 `LOAN_PERIOD_EXPIRED`，之后补签/重编仍失败，不能回溯生效。
4. **分槽合同**：`plan_release` 逐模组核验凭件指纹、签收链、借期、槽位；`release_module` 每只模组恰有一条 `release_records`（`UNIQUE(module_id)`），重复释放幂等返回；整套合同额外要求同设备全部证据齐（`WHOLE_SET_NOT_COMPLETE`）。
5. **实物与上报幂等**：报告按报告号幂等；已有释放记录的实物收到第二次**新**上报报 `DUPLICATE_RETURN_CLOSED`；序列号与登记不符报 `PHYSICAL_MISMATCH`。
6. **检查档唯一性**：`inspection_tiers` 每槽每档容量 1，消费时写 `consumed_by_booking_id/consumed_at`，`inspection_results.tier_id UNIQUE`；同格同档第二次分配报 `TIER_ALREADY_USED_IN_SLOT`；预约允许 `defer_grids` 格顺延，顺延目标槽未开放报 `SLOT_NOT_OPEN` 并置 `deferred_waiting`，开放后可重跑。
7. **预约时效**：付费一格预约必须 `paid` 且指定模组范围；签到晚于窗口 `BOOKING_OVERDUE_REBOOK` 并置 `lapsed_overdue`，不占档；检具校准过期报 `GAUGE_CALIBRATION_EXPIRED`；工作台时段重叠报 `WORKBENCH_PERIOD_CONFLICT`。
8. **领取由器材库按许可决定**：交付前校验来客 `pickup_revoked_at`（`PICKUP_PERMIT_REVOKED`）与 `permits_json` 中的 `pickup:module`（`PICKUP_PERMIT_MISSING`），并校验模组已释放且权限为 `warehouse_reset`；每次尝试（含拒绝）写 `pickup_attempts`，成功才写 `pickup_records` 并把模组置 `next_shift_held`。
9. 所有成功提交与被拒尝试都进 `audit_events`；`GearDesk.verify()` 复核凭件指纹、签收/借期/修订不变量、每模组唯一释放、槽位开放、档位结果唯一、交付许可与工作台时段不重叠。

## 代码地图（器材柜台）

- `gear_desk.py`：SQLite schema（人/设备/模组/借期/原单/修订/报告/接管单/凭件/槽/检具/档位/工作台时段/预约/检查结果/释放/交回/领取尝试与记录/审计/重放结论）、`GearDesk` 状态机与两种释放合同、CLI（`demo/verify/status/chain/replays/audit/report-receive/order-open/order-claim/order-sign/voucher/release/booking-add/booking-checkin/inspect/pickup/permit-revoke`）。
- `gear_scenarios.py`：场景 A（3/4 格与档位竞争）、场景 B（夜班双模组黄金路径）、两个变异分支构建器与 `run_demo`。
- `equipment_desk.py`：域名别名导出（`EquipmentDesk/WarehouseDesk/Desk = GearDesk`）。
- `tests/test_gear.py`：10 个用例，覆盖格位分配与迟归开放时刻、逾期重约、过期借期不可补签、修订冻结、仅领单缩范围、撤资质拒交付、整套合同闸门、重复上报幂等、demo 落盘与 CLI。
- `docs/gear-flow.md`：交接/释放/领取流程图与合同决策说明。

