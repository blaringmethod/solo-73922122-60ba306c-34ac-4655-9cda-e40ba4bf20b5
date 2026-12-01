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
```

示例数据（演示用）：对时点 `(1000–1010 @ 5000)`、`(2000–2010 @ 6000)` 得时差
`[3990, 4000]`；交棒区内 `[1470, 1480]`、B 机 `5470` → 可能时刻 `[1470, 1480]`，判**区内**。
把对时点更正为 `(1035–1040 @ 5000)`、`(2035–2040 @ 6000)` 后时差变为 `[3960, 3965]`，
可能时刻 `[1505, 1510]`，判**区外**——旧公告随之撤下。

## 测试

```bash
.venv/bin/python -m pytest -q
```

覆盖：纯时差模型（交集、端点包含、无共同解）、API 状态流转、更正联动撤回、
改回不复活、乐观锁、观众视图，以及三类真实多线程并发测试（公布 vs 更正、
并发公布只产生一条 active、更正期间观众不读到陈旧 active）。

## 已知限制 / 未完成项

- **仅保存一场比赛**：`race` 表固定单行（`id = 1`），接口无比赛维度。多场比赛需扩展模型。
- **Docker 未在本环境实测**：本机无 Docker，已验证编排文件可解析、并以同样的
  `uvicorn app.main:app` 命令在本地跑通完整演示；`docker compose up` 的实际构建未在此环境执行。
- **无鉴权**：裁判接口与观众接口未做身份区分，生产部署需在网关层加认证。
- **单实例假设**：并发正确性依赖 SQLite 写锁与单进程；多副本共享同一 SQLite 文件不在设计范围。
- **公告「签名」为记录性字段**：`signed_at` 与证据快照构成审计凭据，未做密码学签名。
