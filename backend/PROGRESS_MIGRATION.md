# 消费进度节点化迁移与连续进度凭证

旧实现把 `cursor` 模块的全部登记放在 SQLite `modules.records` 的整块 JSON 中。
本目录新增 `app/progress.py`，在同一个 SQLite 数据库内建立可按节点、序号定位的
进度记录、迁移台账和连续性凭证；`app/progress_api.py` 提供运维与查询接口。

## 核心规则

- 历史序号 `027` 解析为数值 `27`，但 `seq_raw`/旧 JSON 的 `最后序号` 继续保留
  原始字符串 `"027"`。
- 只有 `节点名称` 非空且旧记录状态为 `已确认` 的来源，才会生成 active 连续凭证。
- 缺节点的旧记录进入 `progress_migration_items`，`outcome=quarantined_missing_node`、
  `recoverable=1`，原始 JSON 保存在 `raw_json`，不进入连续范围。
- 草稿、待确认等尚未办结记录标记为 `excluded_unfinished`，不进入连续范围。
- 凭证区间按节点合并；整数相邻区间视为连续。不同节点绝不合并。
- 重放核准只读取该节点的 active 凭证：申请区间从起始序号开始的连续前缀会被核准，
  缺口之后的序号列入 `blocked_sequences`，申请保持 `待确认`，结果写回原
  `replay` JSON 并写入 `replay_progress_decisions` 审计表。
- `progress_migration_items.source_key` 和 `continuity_vouchers.source_key`
  保证同一来源中断重试、回滚后重试或重复回执不会重复推进序号。
- 回滚只把 `source_kind='legacy_cursor'` 的 active 凭证置为 `rolled_back`；
  迟到回执等运行期凭证和原始 `modules.records` 保留。回滚后重试会复用原凭证行
  并重新激活，不产生第二份 27/28 凭证。

## 主要表

- `progress_migration_state`：迁移模式与阶段（`legacy`、`migrating`、`paused`、
  `active`、`rolled_back`）和检查点。
- `progress_migration_items`：每条旧 JSON 来源的处理结果、尝试次数和原始数据。
- `progress_records`：节点化进度/回执记录，可按 `(node_name, seq_value)` 查询。
- `continuity_vouchers`：连续区间凭证，含来源键、原始序号、状态和区间。
- `progress_receipts`：迟到/补达回执的幂等登记。
- `replay_progress_decisions`：每次重放核准的凭证核算结果。

## N5 验收时序

运行确定性场景（默认使用临时 SQLite）：

```sh
make scenario
# 或
cd backend
.venv/bin/python scripts/run_n5_progress_scenario.py --db /tmp/n5-progress.sqlite3
```

场景严格按要求执行：

1. N5 旧记录以字符串 `"027"` 写入 `modules.records.cursor`，登记编号
   `CURS-N5-00027`。
2. 迁移处理 `cursor:1` 后暂停切换，N5 凭证覆盖 `1..27`。
3. 序号 `028` 的迟到回执到达；重复投递同一回执不会增加凭证。
4. 对 `REPL-N5-2429`（申请 `24..29`）执行凭证核准：
   - 核准 `24,25,26,27,28`；
   - `29` 未完成，列入未核准序号；
   - 申请仍为 `待确认`，可继续查询结果。
5. 恢复迁移，处理缺节点、N6 未办结和 N4 等来源；随后回滚一次。
6. 回滚后核对：
   - 旧 JSON 中 N5 的 `最后序号` 仍是 `"027"`，中文列和登记编号可回查；
   - N5 的 28 回执凭证恰好一行；
   - N5 的 27 迁移凭证变为 `rolled_back`，迁移段不再计入 active 连续范围；
   - 29 仍不会取得核准；
   - 重放申请及 partial 核准结果在回滚后仍可查询。

自动化回归位于 `tests/test_progress_migration.py`，包含完整时序、中断/回滚重试
幂等和通用 `/api/replay/{id}/actions` 核准集成。

## HTTP 接口

启动服务后可使用：

```sh
curl http://127.0.0.1:8000/api/progress/migration/status
curl -X POST http://127.0.0.1:8000/api/progress/migration/start
curl -X POST http://127.0.0.1:8000/api/progress/migration/run \
  -H 'Content-Type: application/json' -d '{"until_key":"cursor:1"}'
curl -X POST http://127.0.0.1:8000/api/progress/receipts \
  -H 'Content-Type: application/json' \
  -d '{"node_name":"N5","seq":"028","receipt_no":"RCP-N5-28"}'
curl 'http://127.0.0.1:8000/api/progress/nodes/N5/coverage?start=24&end=29'
curl -X POST http://127.0.0.1:8000/api/progress/replay-approvals \
  -H 'Content-Type: application/json' -d '{"application_id":1}'
curl -X POST http://127.0.0.1:8000/api/progress/migration/resume
curl -X POST http://127.0.0.1:8000/api/progress/migration/rollback \
  -H 'Content-Type: application/json' -d '{"reason":"演练回滚"}'
curl http://127.0.0.1:8000/api/progress/replay-applications/1
```

通用重放动作 `POST /api/replay/{id}/actions` 在动作为 `核准重放` 时也会读取同一
节点凭证；缺少 `节点名称` 或凭证不足时不会把整个申请无条件置为已确认。
