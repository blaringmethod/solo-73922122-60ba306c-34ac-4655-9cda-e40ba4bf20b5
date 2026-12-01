# 接力赛交棒判定（FastAPI + SQLite）

两台相机时钟未对齐。系统用整数毫秒、闭区间记录对时点，求出唯一固定时差；
只有当一次交棒的**所有可能时刻全部在区内、或全部在区外**时才允许裁判公布判定，
否则待复核。对时点可整组更正；更正或手动撤下后公告立即失效，且不会自动复活。

## 启动

```bash
docker compose up --build -d
```

打开 <http://localhost:8000/docs>。数据库位于命名卷 `relay-data`（容器内 `/data/relay.db`），
重启后数据保留。健康检查：`GET /healthz`。

本地（无 Docker）运行：

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
RELAY_DB_PATH=./data/relay.db .venv/bin/python -m uvicorn app.main:app --port 8000
```

## 时钟模型

以 A 机时刻为准，B 机读数为 `t_B = t_A + delta`，`delta` 为固定整数毫秒时差。

一条对时点：同一闪光在 A 机上的区间 `[a_from_ms, a_to_ms]`（含端点）、在 B 机上的时刻 `b_ms`。
它与时差相容当且仅当

```
delta ∈ [b_ms - a_to_ms,  b_ms - a_from_ms]
```

一组对时点的可行时差 = 各区间交集。交集为空即「无共同解」，整组更正退回、原记录不动。

一次交棒的可能的 A 机交棒时刻为

```
[b_ms - delta_hi,  b_ms - delta_lo]
```

可行范围整体落在 `[zone_a_from_ms, zone_a_to_ms]` 内 → 区内；整体落在其外 → 区外；
部分落在区内 → 待复核（`possible_times_straddle_zone_boundary`）。

## 接口

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| PUT | `/api/sync-points` | 记录或**整组更正**对时点（整体替换，≥1 条）；无共同解返回 422 且不改动旧记录 |
| GET | `/api/sync-points` | 当前对时点与可行时差 |
| POST | `/api/handovers` | 记录一次交接，返回当前可公布与否 |
| GET | `/api/handovers` / `/api/handovers/{id}` | 交接列表 / 单条当前判定（含 `pending_reason`） |
| POST | `/api/handovers/{id}/publication` | 公布判定；在写事务内读取落库证据 |
| POST | `/api/handovers/{id}/publication/retraction` | 撤下当前公告（可选 `expected_revision` 乐观锁） |
| GET | `/api/handovers/{id}/publications` | 全部公告版本（含已撤回） |
| GET | `/api/publications/retractions` | 撤回审计（含更正触发的自动撤回） |
| GET | `/api/public/announcements` | 观众查询：仅当前生效公告，单一已提交快照 |
| POST | `/api/review-cards` | 登记 A 机存储卡（一次可多张，累计 ≤12 张），每张填卡号与各段录像起止毫秒 |
| GET | `/api/review-cards` | 列出卡、录像时段与当前借出状态 |
| POST | `/api/tickets` | 按交棒号借卡：从空闲卡中选最少张覆盖所有可能时刻；不覆盖则列缺口且不占卡 |
| GET | `/api/tickets` / `/api/tickets/{id}` | 借卡单列表 / 单张（含卡号、各棒所需时段、状态） |
| POST | `/api/tickets/{id}/return` | 按单号归还；归还后卡才可再借 |

### 调阅卡与借卡

- 登记卡时每张给出唯一卡号，以及该卡**各段**录像 `[from_ms, to_ms]`（闭区间，含两端）。
  累计最多 12 张；重复卡号、倒置区间、超过 12 张均拒绝。
- `POST /api/tickets` 的请求体为 `{"handover_ids": [1, 2, ...]}`（重复号自动去重）。
  系统在写事务内用**落库时**的对时点，把每次交棒换算成 A 机上的全部可能时刻
  `[b_ms - delta_hi, b_ms - delta_lo]`（含端点），再从当前空闲卡中取**数量最少**的一组，
  使其录像并集覆盖每个时段（一张卡的多段录像若有空档，不能跨空档覆盖；两张卡可以
  在换卡处接续覆盖）。
- 成功：返回 201，单号为 `id`，含所选卡号与各棒所需时段；同一事务内占齐所选卡。
- 空闲卡覆盖不全：返回 200 `{"status": "insufficient_coverage", "gaps": [...],
  "required_periods": [...]}`，缺口按所需时段裁剪；**不创建单、不占卡**。
- 一张卡同一时刻只属于一张未归还的单（部分唯一索引 `one_active_loan_per_card` 强制）。
  按单号归还后卡恢复空闲，可再被借出；重复归还 409。
- 借卡分两步：先在**只读快照**上算最少卡方案（不持写锁），所以选卡还在计算时，归还或整组
  更正对时点可以先提交落库。随后在 `BEGIN IMMEDIATE` 写事务内重新读取当前已提交状态；
  若对时差、各棒所需时段、空闲卡或其录像段有变化，就按**落库时**的状态重算后再占卡。
  因此开单永远以落库时的对时点和当时可借的卡为准，不会写入基于旧快照的方案。
  借卡单上同时记录所用对时差 `offset_from_ms/offset_to_ms` 与各棒时段，作为凭据。


## 并发与证据语义

- 每次写操作使用 SQLite `BEGIN IMMEDIATE` 事务，SQLite 写锁将「更正」与「公布」串行化。
- **公布以落库时的证据为准**：公布在写事务内读取对时点并计算，写入的 `evidence`
  就是签名落库瞬间已提交的那组对时点，绝不会拿更正前的旧快照签名。
- **更正即撤**：整组更正在与写入对时点相同的事务内重算所有生效公告；判定不再成立或
  变为无法确定的，立刻置为 `retracted`。观众读不到「新证据 + 旧公告」的组合。
- **撤回不复活**：被撤回的公告不会因对时点改回原值而自动恢复，必须重新签名（版本号 +1）。
- 同一交棒至多一条 `active` 公告，由部分唯一索引强制。

## 演示（/docs 或脚本）

在 `/docs` 中依次：`PUT /api/sync-points` → `POST /api/handovers` →
`POST /api/handovers/1/publication` → `GET /api/public/announcements`；
随后 `PUT` 一组新对时点使判定变化，观察公告自动撤下；再 `POST .../publication` 重新公布；
最后 `POST .../publication/retraction` 手动撤回。

也可运行脚本（服务已启动）：

```bash
.venv/bin/python -I scripts/demo.py http://127.0.0.1:8000
.venv/bin/python -I scripts/demo_cards.py http://127.0.0.1:8000
```

`scripts/demo_cards.py` 演示调阅卡全套流程：登记卡 → 借卡（选最少卡、占卡）→ 两单争同一张卡 →
按单号归还 → 缺口与不占卡。

示例数据（演示用）：对时点 `(1000–1010 @ 5000)`、`(2000–2010 @ 6000)` 得时差
`[3990, 4000]`；交棒区内 `[1470, 1480]`、B 机 `5470` → 可能时刻 `[1470, 1480]`，判**区内**。
把对时点更正为 `(1035–1040 @ 5000)`、`(2035–2040 @ 6000)` 后时差变为 `[3960, 3965]`，
可能时刻 `[1505, 1510]`，判**区外**——旧公告随之撤下。

## 测试

```bash
.venv/bin/python -m pytest -q
```

覆盖：纯时差模型（交集、端点包含、无共同解）、API 状态流转、更正联动撤回、
改回不复活、乐观锁、观众视图，三类真实多线程并发测试（公布 vs 更正、
并发公布只产生一条 active、更正期间观众不读到陈旧 active）；调阅卡覆盖模型
（区间合并、跨卡接续、空档、最少卡选择与确定性破平），借卡 API（登记上限、
缺口不占卡、按单号归还、两单争卡），以及借卡并发（并发借卡不共享卡、归还与借卡不交错、
借卡时对时更正以落库时为准、选卡计算期间归还可先落库）。

`scripts/demo_cards.py` 可对已启动的服务跑一遍借卡 / 争卡 / 归还 / 缺口演示。

## 已知限制 / 未完成项

- **仅保存一场比赛**：`race` 表固定单行（`id = 1`），接口无比赛维度。多场比赛需扩展模型。
- **调阅卡与借卡单不按比赛隔离 / 无鉴权**：卡、借卡单为全局；登记后不能改卡号或改录像
  时段（只能新增另一张卡），也无删除接口。生产使用需补编辑接口与鉴权。
- **借卡选卡为精确最小集覆盖**：卡数 ≤12 时穷举全部子集，随卡数指数增长（12 张
  最多 4095 个子集，可忽略）；「最少张数」相同则按卡 id 升序取第一个，仅保证确定性，
  不追求其它最优目标。
- **Docker 未在本环境实测**：本机无 Docker，已验证编排文件可解析、并以同样的
  `uvicorn app.main:app` 命令在本地跑通完整演示；`docker compose up` 的实际构建未在此环境执行。
- **无鉴权**：裁判接口与观众接口未做身份区分，生产部署需在网关层加认证。
- **单实例假设**：并发正确性依赖 SQLite 写锁与单进程；多副本共享同一 SQLite 文件不在设计范围。
- **公告「签名」为记录性字段**：`signed_at` 与证据快照构成审计凭据，未做密码学签名。
