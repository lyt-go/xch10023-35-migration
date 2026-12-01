"""节点化消费进度、连续进度凭证与幂等迁移。

旧的 ``modules.records`` 仍是 JSON 登记源；迁移过程把其中节点明确且已经办结的
cursor 记录复制到关系表。连续性只由 ``active`` 凭证区间合并得到，因此缺节点、
未办结、回滚后的迁移段都不会进入可重放范围。

迁移台账以 ``source_key`` 为幂等键；中断或回滚后重试只会复用同一来源对应的
记录和凭证，不会重复推进序号。
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from app.store import store as default_store

CURSOR_MODULE = "cursor"
REPLAY_MODULE = "replay"
MIGRATION_KEY = "cursor-progress:v1"

MODE_LEGACY = "legacy"
MODE_MIGRATING = "migrating"
MODE_PAUSED = "paused"
MODE_ACTIVE = "active"
MODE_ROLLED_BACK = "rolled_back"

PHASE_IDLE = "idle"
PHASE_RUNNING = "running"
PHASE_PAUSED = "paused"
PHASE_INTERRUPTED = "interrupted"
PHASE_COMPLETED = "completed"
PHASE_ROLLED_BACK = "rolled_back"

VOUCHER_ACTIVE = "active"
VOUCHER_ROLLED_BACK = "rolled_back"
VOUCHER_EXCLUDED = "excluded"
VOUCHER_INCOMPLETE = "incomplete"

OUTCOME_MIGRATED = "migrated"
OUTCOME_QUARANTINED_NODE = "quarantined_missing_node"
OUTCOME_EXCLUDED_UNFINISHED = "excluded_unfinished"
OUTCOME_INVALID_SEQUENCE = "invalid_sequence"


class ProgressError(Exception):
    """进度领域的可预期错误，API 层可转换为 HTTP 错误。"""

    def __init__(
        self,
        message: str,
        *,
        status_code: int = 409,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.details = details or {}


class SequenceParseError(ProgressError):
    def __init__(self, message: str) -> None:
        super().__init__(message, status_code=422)


class MigrationInterrupted(ProgressError):
    """测试或运维注入的迁移中断；已提交的来源台账仍然有效。"""

    def __init__(self, message: str, *, source_key: str) -> None:
        super().__init__(message, status_code=409, details={"source_key": source_key})


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def parse_sequence(value: Any, *, field: str = "序号") -> tuple[int, str]:
    """把历史序号解析为数值，同时保留原始字符串。

    ``"027"`` 的数值是 ``27``，但调用方必须继续保存/展示 ``"027"``。
    """

    if isinstance(value, bool):
        raise SequenceParseError(f"{field}不能是布尔值：{value!r}")
    if isinstance(value, int):
        return value, str(value)
    if isinstance(value, float):
        if not math.isfinite(value) or not value.is_integer():
            raise SequenceParseError(f"{field}必须是整数序号：{value!r}")
        return int(value), str(int(value))
    if value is None:
        raise SequenceParseError(f"缺少{field}")

    raw = str(value)
    text = raw.strip()
    if not re.fullmatch(r"[+-]?\d+", text):
        raise SequenceParseError(f"{field}不是合法整数序号：{raw!r}")
    number = int(text)
    if number < 0:
        raise SequenceParseError(f"{field}不能为负数：{raw!r}")
    return number, raw


def normalize_node(value: Any) -> str | None:
    """节点名称按文本去空白；空值统一为 ``None``，表示无法归属节点。"""

    if value is None:
        return None
    text = str(value).strip()
    return text or None


def is_completed_cursor(row: dict[str, Any]) -> bool:
    """只有明确办结（已确认）的旧进度才能生成连续凭证。"""

    if row.get("completed") is True:
        return True
    return str(row.get("status") or "").strip() == "已确认"


def source_key_for_cursor(row: dict[str, Any], index: int) -> str:
    """为一条旧 JSON 记录生成稳定来源键。"""

    record_id = row.get("id")
    if record_id is not None and str(record_id).strip():
        return f"cursor:{record_id}"
    registration_no = row.get("登记编号")
    if registration_no is not None and str(registration_no).strip():
        return f"cursor-reg:{registration_no}"
    return f"cursor-index:{index}"


def voucher_id_for_source(source_key: str) -> str:
    return "cv_" + hashlib.sha256(source_key.encode("utf-8")).hexdigest()[:24]


def merge_interval_runs(intervals: list[tuple[int, int, str]]) -> list[dict[str, Any]]:
    """合并相交或整数相邻的凭证区间。"""

    ordered = sorted(intervals, key=lambda item: (item[0], item[1], item[2]))
    runs: list[dict[str, Any]] = []
    for start, end, source_key in ordered:
        if not runs or start > runs[-1]["end"] + 1:
            runs.append({"start": start, "end": end, "sources": [source_key]})
        else:
            runs[-1]["end"] = max(runs[-1]["end"], end)
            runs[-1]["sources"].append(source_key)
    return runs


def apply_replay_evaluation(
    entry: dict[str, Any], evaluation: dict[str, Any], *, actor: str = "值班员"
) -> dict[str, Any]:
    """把凭证核算结果写回重放申请，不把缺失序号伪装成已核准。"""

    approved = list(evaluation["approved_sequences"])
    blocked = list(evaluation["blocked_sequences"])
    checkpoint = {
        "node_name": evaluation["node_name"],
        "requested_start": evaluation["requested_start"],
        "requested_end": evaluation["requested_end"],
        "coverage_runs": evaluation["coverage_runs"],
        "eligible_ranges": evaluation["eligible_ranges"],
        "approved_start": evaluation["approved_start"],
        "approved_end": evaluation["approved_end"],
        "approved_sequences": approved,
        "blocked_sequences": blocked,
        "certificate_through": evaluation["certificate_through"],
        "continuous_through_from_one": evaluation["continuous_through_from_one"],
        "evaluated_at": now_iso(),
        "actor": actor,
    }
    entry["进度凭证核对"] = checkpoint

    if approved:
        entry["核准起始序号"] = str(evaluation["approved_start"])
        entry["核准截止序号"] = str(evaluation["approved_end"])
        entry["核准序号"] = approved
        entry["未核准序号"] = blocked
        if evaluation["fully_covered"]:
            entry["status"] = "已确认"
            entry["pending"] = False
            entry["abnormal"] = False
            decision = "approved"
            message = (
                f"节点 {evaluation['node_name']} 的连续凭证覆盖 "
                f"{evaluation['requested_start']}-{evaluation['requested_end']}，"
                "重放已核准"
            )
        else:
            entry["status"] = "待确认"
            entry["pending"] = True
            entry["abnormal"] = False
            decision = "partial"
            blocked_text = "、".join(str(seq) for seq in blocked)
            message = (
                f"连续凭证仅可核准 {evaluation['approved_start']}-"
                f"{evaluation['approved_end']}；序号 {blocked_text} 尚未办结，"
                "未纳入核准，申请保持办理中"
            )
    else:
        entry["未核准序号"] = blocked
        entry.setdefault("status", "待确认")
        entry["pending"] = True
        decision = "rejected"
        message = (
            f"节点 {evaluation['node_name']} 的 active 连续凭证不能覆盖申请起始序号 "
            f"{evaluation['requested_start']}，本次不予核准"
        )

    checkpoint["decision"] = decision
    return {"decision": decision, "message": message, "checkpoint": checkpoint}


SCHEMA = """
CREATE TABLE IF NOT EXISTS modules (
    name TEXT PRIMARY KEY,
    records TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS progress_migration_state (
    key TEXT PRIMARY KEY,
    mode TEXT NOT NULL,
    migration_id TEXT NOT NULL,
    phase TEXT NOT NULL,
    processed_sources INTEGER NOT NULL DEFAULT 0,
    eligible_sources INTEGER NOT NULL DEFAULT 0,
    quarantined_sources INTEGER NOT NULL DEFAULT 0,
    checkpoint_source_key TEXT,
    message TEXT,
    last_error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS progress_migration_items (
    source_key TEXT PRIMARY KEY,
    source_module TEXT NOT NULL,
    source_record_id INTEGER,
    node_name TEXT,
    seq_raw TEXT,
    seq_value INTEGER,
    registration_no TEXT,
    confirmed_at TEXT,
    source_status TEXT,
    completed INTEGER NOT NULL DEFAULT 0,
    raw_json TEXT NOT NULL,
    outcome TEXT NOT NULL,
    eligible INTEGER NOT NULL DEFAULT 0,
    recoverable INTEGER NOT NULL DEFAULT 0,
    message TEXT,
    migration_id TEXT,
    attempts INTEGER NOT NULL DEFAULT 0,
    first_seen_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_progress_items_node
    ON progress_migration_items(node_name, outcome);

CREATE TABLE IF NOT EXISTS progress_records (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    node_name TEXT NOT NULL,
    seq_value INTEGER NOT NULL,
    seq_raw TEXT NOT NULL,
    source_kind TEXT NOT NULL,
    source_key TEXT NOT NULL UNIQUE,
    source_module TEXT,
    source_record_id INTEGER,
    registration_no TEXT,
    confirmed_at TEXT,
    status TEXT,
    completed INTEGER NOT NULL DEFAULT 1,
    migration_id TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_progress_records_node_seq
    ON progress_records(node_name, seq_value, id);

CREATE TABLE IF NOT EXISTS continuity_vouchers (
    voucher_id TEXT PRIMARY KEY,
    node_name TEXT NOT NULL,
    range_start INTEGER NOT NULL,
    range_end INTEGER NOT NULL,
    seq_raw TEXT NOT NULL,
    source_kind TEXT NOT NULL,
    source_key TEXT NOT NULL UNIQUE,
    registration_no TEXT,
    receipt_no TEXT,
    migration_id TEXT,
    generation INTEGER NOT NULL DEFAULT 1,
    state TEXT NOT NULL DEFAULT 'active',
    prev_voucher_id TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_vouchers_node_state_range
    ON continuity_vouchers(node_name, state, range_start, range_end);

CREATE TABLE IF NOT EXISTS progress_receipts (
    receipt_no TEXT PRIMARY KEY,
    node_name TEXT NOT NULL,
    seq_value INTEGER NOT NULL,
    seq_raw TEXT NOT NULL,
    registration_no TEXT,
    confirmed_at TEXT,
    status TEXT NOT NULL,
    completed INTEGER NOT NULL,
    source_key TEXT NOT NULL UNIQUE,
    raw_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_progress_receipts_node_seq
    ON progress_receipts(node_name, seq_value);

CREATE TABLE IF NOT EXISTS replay_progress_decisions (
    decision_id TEXT PRIMARY KEY,
    application_id INTEGER,
    registration_no TEXT,
    node_name TEXT NOT NULL,
    requested_start INTEGER NOT NULL,
    requested_end INTEGER NOT NULL,
    approved_start INTEGER,
    approved_end INTEGER,
    approved_sequences_json TEXT NOT NULL,
    blocked_sequences_json TEXT NOT NULL,
    coverage_runs_json TEXT NOT NULL,
    certificate_through INTEGER,
    decision TEXT NOT NULL,
    message TEXT NOT NULL,
    actor TEXT,
    created_at TEXT NOT NULL
);
"""


class ProgressService:
    """关系型进度存储；所有多表写入都在单个 SQLite 事务内完成。"""

    def __init__(self, path: str | Path | None = None) -> None:
        self.path = Path(path) if path is not None else default_store.path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.init_schema()

    def connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.path), timeout=15)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=15000")
        return conn

    def init_schema(self) -> None:
        with closing(self.connect()) as conn:
            conn.executescript(SCHEMA)

    # ------------------------------------------------------------------
    # modules.records JSON 兼容读写
    # ------------------------------------------------------------------

    def read_module_rows(
        self, module: str, conn: sqlite3.Connection | None = None
    ) -> list[dict[str, Any]]:
        own_connection = conn is None
        db = conn or self.connect()
        try:
            row = db.execute(
                "SELECT records FROM modules WHERE name = ?", (module,)
            ).fetchone()
            if row is None:
                return []
            data = json.loads(row["records"])
            return data if isinstance(data, list) else []
        finally:
            if own_connection:
                db.close()

    def write_module_rows(
        self, module: str, rows: list[dict[str, Any]], conn: sqlite3.Connection
    ) -> None:
        conn.execute(
            """
            INSERT INTO modules(name, records) VALUES (?, ?)
            ON CONFLICT(name) DO UPDATE SET records = excluded.records
            """,
            (module, json.dumps(rows, ensure_ascii=False)),
        )

    def list_legacy_cursors(self, node_name: str | None = None) -> list[dict[str, Any]]:
        rows = self.read_module_rows(CURSOR_MODULE)
        if node_name is None:
            return rows
        wanted = normalize_node(node_name)
        return [row for row in rows if normalize_node(row.get("节点名称")) == wanted]

    def get_legacy_cursor(
        self,
        *,
        registration_no: str | None = None,
        record_id: int | None = None,
        source_key: str | None = None,
    ) -> dict[str, Any] | None:
        rows = self.read_module_rows(CURSOR_MODULE)
        if source_key is not None:
            if source_key.startswith("cursor:") and not source_key.startswith("cursor-reg:"):
                try:
                    record_id = int(source_key.split(":", 1)[1])
                except ValueError:
                    record_id = None
            elif source_key.startswith("cursor-reg:"):
                registration_no = source_key.split(":", 1)[1]
        if registration_no is not None:
            return next(
                (
                    row
                    for row in rows
                    if str(row.get("登记编号") or "") == str(registration_no)
                ),
                None,
            )
        if record_id is not None:
            return next((row for row in rows if int(row.get("id", -1)) == int(record_id)), None)
        return None

    # ------------------------------------------------------------------
    # 迁移状态与台账
    # ------------------------------------------------------------------

    def get_migration_state(self, key: str = MIGRATION_KEY) -> dict[str, Any] | None:
        with closing(self.connect()) as conn:
            row = conn.execute(
                "SELECT * FROM progress_migration_state WHERE key = ?", (key,)
            ).fetchone()
            return dict(row) if row else None

    def update_migration_state(self, key: str = MIGRATION_KEY, **changes: Any) -> None:
        allowed = {
            "mode",
            "migration_id",
            "phase",
            "processed_sources",
            "eligible_sources",
            "quarantined_sources",
            "checkpoint_source_key",
            "message",
            "last_error",
        }
        now = now_iso()
        assignments: list[str] = []
        values: list[Any] = []
        for column, value in changes.items():
            if column in allowed:
                assignments.append(f"{column} = ?")
                values.append(value)
        assignments.append("updated_at = ?")
        values.append(now)

        with closing(self.connect()) as conn, conn:
            existing = conn.execute(
                "SELECT key FROM progress_migration_state WHERE key = ?", (key,)
            ).fetchone()
            if existing is None:
                conn.execute(
                    """
                    INSERT INTO progress_migration_state(
                        key, mode, migration_id, phase, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (key, MODE_LEGACY, f"INIT-{uuid4().hex[:12]}", PHASE_IDLE, now, now),
                )
            conn.execute(
                f"UPDATE progress_migration_state SET {', '.join(assignments)} WHERE key = ?",
                (*values, key),
            )

    def upsert_migration_item(
        self, conn: sqlite3.Connection, item: dict[str, Any]
    ) -> None:
        now = item.get("updated_at") or now_iso()
        conn.execute(
            """
            INSERT INTO progress_migration_items (
                source_key, source_module, source_record_id, node_name, seq_raw,
                seq_value, registration_no, confirmed_at, source_status, completed,
                raw_json, outcome, eligible, recoverable, message, migration_id,
                attempts, first_seen_at, updated_at
            ) VALUES (
                :source_key, :source_module, :source_record_id, :node_name, :seq_raw,
                :seq_value, :registration_no, :confirmed_at, :source_status, :completed,
                :raw_json, :outcome, :eligible, :recoverable, :message, :migration_id,
                1, :first_seen_at, :updated_at
            )
            ON CONFLICT(source_key) DO UPDATE SET
                source_module = excluded.source_module,
                source_record_id = excluded.source_record_id,
                node_name = excluded.node_name,
                seq_raw = excluded.seq_raw,
                seq_value = excluded.seq_value,
                registration_no = excluded.registration_no,
                confirmed_at = excluded.confirmed_at,
                source_status = excluded.source_status,
                completed = excluded.completed,
                raw_json = excluded.raw_json,
                outcome = excluded.outcome,
                eligible = excluded.eligible,
                recoverable = excluded.recoverable,
                message = excluded.message,
                migration_id = excluded.migration_id,
                attempts = progress_migration_items.attempts + 1,
                updated_at = excluded.updated_at
            """,
            {**item, "updated_at": now, "first_seen_at": item.get("first_seen_at") or now},
        )

    def get_migration_item(self, source_key: str) -> dict[str, Any] | None:
        with closing(self.connect()) as conn:
            row = conn.execute(
                "SELECT * FROM progress_migration_items WHERE source_key = ?",
                (source_key,),
            ).fetchone()
            return dict(row) if row else None

    def list_migration_items(self, node_name: str | None = None) -> list[dict[str, Any]]:
        sql = "SELECT * FROM progress_migration_items"
        params: list[Any] = []
        node = normalize_node(node_name) if node_name is not None else None
        if node is not None:
            sql += " WHERE node_name = ?"
            params.append(node)
        sql += " ORDER BY first_seen_at, source_key"
        with closing(self.connect()) as conn:
            return [dict(row) for row in conn.execute(sql, params).fetchall()]

    def upsert_progress_record(
        self, conn: sqlite3.Connection, record: dict[str, Any]
    ) -> None:
        now = now_iso()
        conn.execute(
            """
            INSERT INTO progress_records (
                node_name, seq_value, seq_raw, source_kind, source_key,
                source_module, source_record_id, registration_no, confirmed_at,
                status, completed, migration_id, created_at, updated_at
            ) VALUES (
                :node_name, :seq_value, :seq_raw, :source_kind, :source_key,
                :source_module, :source_record_id, :registration_no, :confirmed_at,
                :status, :completed, :migration_id, :created_at, :updated_at
            )
            ON CONFLICT(source_key) DO UPDATE SET
                node_name = excluded.node_name,
                seq_value = excluded.seq_value,
                seq_raw = excluded.seq_raw,
                source_kind = excluded.source_kind,
                source_module = excluded.source_module,
                source_record_id = excluded.source_record_id,
                registration_no = excluded.registration_no,
                confirmed_at = excluded.confirmed_at,
                status = excluded.status,
                completed = excluded.completed,
                migration_id = excluded.migration_id,
                updated_at = excluded.updated_at
            """,
            {**record, "created_at": record.get("created_at") or now, "updated_at": now},
        )

    def upsert_voucher(self, conn: sqlite3.Connection, voucher: dict[str, Any]) -> None:
        now = now_iso()
        conn.execute(
            """
            INSERT INTO continuity_vouchers (
                voucher_id, node_name, range_start, range_end, seq_raw,
                source_kind, source_key, registration_no, receipt_no, migration_id,
                generation, state, prev_voucher_id, created_at, updated_at
            ) VALUES (
                :voucher_id, :node_name, :range_start, :range_end, :seq_raw,
                :source_kind, :source_key, :registration_no, :receipt_no, :migration_id,
                :generation, :state, :prev_voucher_id, :created_at, :updated_at
            )
            ON CONFLICT(voucher_id) DO UPDATE SET
                node_name = excluded.node_name,
                range_start = excluded.range_start,
                range_end = excluded.range_end,
                seq_raw = excluded.seq_raw,
                source_kind = excluded.source_kind,
                source_key = excluded.source_key,
                registration_no = excluded.registration_no,
                receipt_no = excluded.receipt_no,
                migration_id = excluded.migration_id,
                generation = excluded.generation,
                state = excluded.state,
                prev_voucher_id = excluded.prev_voucher_id,
                updated_at = excluded.updated_at
            """,
            {
                **voucher,
                "generation": voucher.get("generation", 1),
                "state": voucher.get("state", VOUCHER_ACTIVE),
                "created_at": voucher.get("created_at") or now,
                "updated_at": now,
            },
        )

    def deactivate_source_voucher(
        self, conn: sqlite3.Connection, source_key: str, state: str
    ) -> None:
        now = now_iso()
        conn.execute(
            "UPDATE continuity_vouchers SET state = ?, updated_at = ? WHERE source_key = ?",
            (state, now, source_key),
        )
        conn.execute(
            "UPDATE progress_records SET completed = 0, updated_at = ? WHERE source_key = ?",
            (now, source_key),
        )

    def list_progress_records(self, node_name: str | None = None) -> list[dict[str, Any]]:
        node = normalize_node(node_name) if node_name is not None else None
        sql = "SELECT * FROM progress_records"
        params: list[Any] = []
        if node is not None:
            sql += " WHERE node_name = ?"
            params.append(node)
        sql += " ORDER BY node_name, seq_value, id"
        with closing(self.connect()) as conn:
            return [dict(row) for row in conn.execute(sql, params).fetchall()]

    def vouchers_for_node(
        self, node_name: str, *, state: str | None = VOUCHER_ACTIVE
    ) -> list[dict[str, Any]]:
        node = normalize_node(node_name)
        if not node:
            raise ProgressError("查询凭证必须提供节点名称", status_code=422)
        sql = "SELECT * FROM continuity_vouchers WHERE node_name = ?"
        params: list[Any] = [node]
        if state is not None:
            sql += " AND state = ?"
            params.append(state)
        sql += " ORDER BY range_start, range_end, created_at"
        with closing(self.connect()) as conn:
            return [dict(row) for row in conn.execute(sql, params).fetchall()]

    def count_vouchers(
        self,
        *,
        node_name: str,
        range_end: int | None = None,
        source_kind: str | None = None,
        state: str | None = None,
    ) -> int:
        clauses = ["node_name = ?"]
        params: list[Any] = [normalize_node(node_name)]
        if range_end is not None:
            clauses.append("range_end = ?")
            params.append(range_end)
        if source_kind is not None:
            clauses.append("source_kind = ?")
            params.append(source_kind)
        if state is not None:
            clauses.append("state = ?")
            params.append(state)
        with closing(self.connect()) as conn:
            row = conn.execute(
                f"SELECT COUNT(*) AS count FROM continuity_vouchers WHERE {' AND '.join(clauses)}",
                params,
            ).fetchone()
            return int(row["count"])

    # ------------------------------------------------------------------
    # 连续凭证与重放核算
    # ------------------------------------------------------------------

    def evaluate_replay(
        self,
        node_name: str,
        start_seq: Any,
        end_seq: Any,
        *,
        conn: sqlite3.Connection | None = None,
    ) -> dict[str, Any]:
        node = normalize_node(node_name)
        if not node:
            raise ProgressError("重放核对必须提供所属节点名称", status_code=422)
        start, _ = parse_sequence(start_seq, field="起始序号")
        end, _ = parse_sequence(end_seq, field="截止序号")
        if start > end:
            raise ProgressError("起始序号不能大于截止序号", status_code=422)

        own_connection = conn is None
        db = conn or self.connect()
        try:
            rows = db.execute(
                """
                SELECT voucher_id, range_start, range_end, source_key
                FROM continuity_vouchers
                WHERE node_name = ? AND state = ?
                ORDER BY range_start, range_end
                """,
                (node, VOUCHER_ACTIVE),
            ).fetchall()
        finally:
            if own_connection:
                db.close()

        intervals = [(r["range_start"], r["range_end"], r["source_key"]) for r in rows]
        runs = merge_interval_runs(intervals)

        eligible_ranges: list[dict[str, Any]] = []
        for run in runs:
            left = max(start, run["start"])
            right = min(end, run["end"])
            if left <= right:
                eligible_ranges.append(
                    {
                        "start": left,
                        "end": right,
                        "sequences": list(range(left, right + 1)),
                        "sources": run["sources"],
                    }
                )

        # 从申请起点开始，要求整数序号连续；遇到第一个缺口即停止本次核准前缀。
        cursor = start
        prefix_end = start - 1
        for run in runs:
            if run["start"] <= cursor <= run["end"]:
                cursor = run["end"] + 1
                prefix_end = cursor - 1
            elif run["start"] > cursor:
                break

        approved_end = min(end, prefix_end)
        approved_sequences = (
            list(range(start, approved_end + 1)) if approved_end >= start else []
        )
        blocked_sequences = list(range(approved_end + 1, end + 1))
        certificate_through = max((run["end"] for run in runs), default=0)
        continuous_through_from_one = next(
            (run["end"] for run in runs if run["start"] <= 1 <= run["end"]), 0
        )

        return {
            "node_name": node,
            "requested_start": start,
            "requested_end": end,
            "coverage_runs": runs,
            "eligible_ranges": eligible_ranges,
            "approved_start": start if approved_sequences else None,
            "approved_end": approved_end if approved_sequences else None,
            "approved_sequences": approved_sequences,
            "blocked_sequences": blocked_sequences,
            "certificate_through": certificate_through,
            "continuous_through_from_one": continuous_through_from_one,
            "fully_covered": not blocked_sequences,
        }

    # ------------------------------------------------------------------
    # 迟到回执
    # ------------------------------------------------------------------

    def confirm_receipt(
        self,
        *,
        node_name: Any = None,
        seq: Any = None,
        receipt_no: str | None = None,
        registration_no: str | None = None,
        confirmed_at: str | None = None,
        status: str = "已确认",
        completed: bool | None = None,
        raw: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        node = normalize_node(node_name)
        if not node:
            raise ProgressError("回执缺少所属节点名称，不能参与节点连续性核对", status_code=422)
        if seq is None:
            raise ProgressError("回执缺少序号", status_code=422)
        seq_value, seq_raw = parse_sequence(seq, field="回执序号")
        is_completed = (
            bool(completed)
            if completed is not None
            else str(status or "").strip() == "已确认"
        )
        receipt_no = str(receipt_no or f"RCP-{node}-{seq_value:06d}").strip()
        source_key = f"receipt:{receipt_no}"
        now = now_iso()
        payload = raw or {
            "receipt_no": receipt_no,
            "node_name": node,
            "seq": seq,
            "registration_no": registration_no,
            "confirmed_at": confirmed_at,
            "status": status,
        }

        with closing(self.connect()) as conn, conn:
            existing = conn.execute(
                "SELECT receipt_no, node_name, seq_value, completed FROM progress_receipts WHERE receipt_no = ?",
                (receipt_no,),
            ).fetchone()
            created = existing is None
            if existing is not None and (
                existing["node_name"] != node or existing["seq_value"] != seq_value
            ):
                raise ProgressError(
                    "回执编号已用于不同节点或序号，不能覆盖既有核对结果", status_code=409
                )

            conn.execute(
                """
                INSERT INTO progress_receipts (
                    receipt_no, node_name, seq_value, seq_raw, registration_no,
                    confirmed_at, status, completed, source_key, raw_json,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(receipt_no) DO UPDATE SET
                    node_name = excluded.node_name,
                    seq_value = excluded.seq_value,
                    seq_raw = excluded.seq_raw,
                    registration_no = excluded.registration_no,
                    confirmed_at = excluded.confirmed_at,
                    status = excluded.status,
                    completed = excluded.completed,
                    source_key = excluded.source_key,
                    raw_json = excluded.raw_json,
                    updated_at = excluded.updated_at
                """,
                (
                    receipt_no,
                    node,
                    seq_value,
                    seq_raw,
                    registration_no,
                    confirmed_at or now,
                    status,
                    1 if is_completed else 0,
                    source_key,
                    json.dumps(payload, ensure_ascii=False),
                    now,
                    now,
                ),
            )

            conn.execute(
                """
                INSERT INTO progress_records (
                    node_name, seq_value, seq_raw, source_kind, source_key,
                    source_module, source_record_id, registration_no, confirmed_at,
                    status, completed, migration_id, created_at, updated_at
                ) VALUES (?, ?, ?, 'late_receipt', ?, 'receipt', NULL, ?, ?, ?, ?,
                          NULL, ?, ?)
                ON CONFLICT(source_key) DO UPDATE SET
                    node_name = excluded.node_name,
                    seq_value = excluded.seq_value,
                    seq_raw = excluded.seq_raw,
                    registration_no = excluded.registration_no,
                    confirmed_at = excluded.confirmed_at,
                    status = excluded.status,
                    completed = excluded.completed,
                    updated_at = excluded.updated_at
                """,
                (
                    node,
                    seq_value,
                    seq_raw,
                    source_key,
                    registration_no,
                    confirmed_at or now,
                    status,
                    1 if is_completed else 0,
                    now,
                    now,
                ),
            )

            voucher_id = voucher_id_for_source(source_key)
            voucher_state = VOUCHER_ACTIVE if is_completed else VOUCHER_INCOMPLETE
            conn.execute(
                """
                INSERT INTO continuity_vouchers (
                    voucher_id, node_name, range_start, range_end, seq_raw,
                    source_kind, source_key, registration_no, receipt_no,
                    migration_id, generation, state, prev_voucher_id,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, 'late_receipt', ?, ?, ?, NULL, 1, ?, NULL, ?, ?)
                ON CONFLICT(voucher_id) DO UPDATE SET
                    node_name = excluded.node_name,
                    range_start = excluded.range_start,
                    range_end = excluded.range_end,
                    seq_raw = excluded.seq_raw,
                    registration_no = excluded.registration_no,
                    receipt_no = excluded.receipt_no,
                    state = excluded.state,
                    updated_at = excluded.updated_at
                """,
                (
                    voucher_id,
                    node,
                    seq_value,
                    seq_value,
                    seq_raw,
                    source_key,
                    registration_no,
                    receipt_no,
                    voucher_state,
                    now,
                    now,
                ),
            )

        return {
            "receipt_no": receipt_no,
            "source_key": source_key,
            "node_name": node,
            "seq_value": seq_value,
            "seq_raw": seq_raw,
            "completed": is_completed,
            "voucher_id": voucher_id,
            "voucher_state": voucher_state,
            "created": created,
        }

    # ------------------------------------------------------------------
    # 重放申请 JSON 与核准审计
    # ------------------------------------------------------------------

    def create_replay_application(
        self,
        *,
        node_name: Any,
        start_seq: Any,
        end_seq: Any,
        reason: str,
        registration_no: str | None = None,
        owner: str | None = None,
        note: str | None = None,
    ) -> dict[str, Any]:
        node = normalize_node(node_name)
        if not node:
            raise ProgressError("重放申请必须提供节点名称", status_code=422)
        start_value, start_raw = parse_sequence(start_seq, field="起始序号")
        end_value, end_raw = parse_sequence(end_seq, field="截止序号")
        if start_value > end_value:
            raise ProgressError("起始序号不能大于截止序号", status_code=422)

        with closing(self.connect()) as conn, conn:
            rows = self.read_module_rows(REPLAY_MODULE, conn)
            next_id = max((int(row.get("id", 0)) for row in rows if str(row.get("id") or "").isdigit()), default=0) + 1
            entry = {
                "id": next_id,
                "status": "待确认",
                "pending": True,
                "abnormal": False,
                "节点名称": node,
                "起始序号": start_raw,
                "截止序号": end_raw,
                "重放原因": reason,
                "登记编号": registration_no or f"REPL-{node}-{start_value}-{end_value}",
                "负责人": owner or "值班员",
                "生效版本": "v1",
                "附注": note or "由节点连续进度凭证发起",
            }
            rows.append(entry)
            self.write_module_rows(REPLAY_MODULE, rows, conn)
            return dict(entry)

    def get_replay_application(self, application_id: int) -> dict[str, Any] | None:
        return next(
            (row for row in self.read_module_rows(REPLAY_MODULE) if int(row.get("id", -1)) == int(application_id)),
            None,
        )

    def approve_replay_application(
        self,
        application_id: int,
        *,
        actor: str = "值班员",
        node_name: Any = None,
    ) -> dict[str, Any]:
        decision_id = "DEC-" + uuid4().hex[:16]
        with closing(self.connect()) as conn, conn:
            rows = self.read_module_rows(REPLAY_MODULE, conn)
            entry = next(
                (row for row in rows if int(row.get("id", -1)) == int(application_id)),
                None,
            )
            if entry is None:
                raise ProgressError(f"重放申请 {application_id} 不存在", status_code=404)

            node = normalize_node(node_name) or normalize_node(entry.get("节点名称"))
            if not node:
                raise ProgressError(
                    "重放申请缺少「节点名称」，无法读取该节点的连续进度凭证",
                    status_code=422,
                )
            if normalize_node(entry.get("节点名称")) != node:
                entry["节点名称"] = node
            start, _ = parse_sequence(entry.get("起始序号"), field="起始序号")
            end, _ = parse_sequence(entry.get("截止序号"), field="截止序号")
            evaluation = self.evaluate_replay(node, start, end, conn=conn)
            decision = apply_replay_evaluation(entry, evaluation, actor=actor)
            entry["核准时间"] = now_iso()
            self.write_module_rows(REPLAY_MODULE, rows, conn)

            conn.execute(
                """
                INSERT INTO replay_progress_decisions (
                    decision_id, application_id, registration_no, node_name,
                    requested_start, requested_end, approved_start, approved_end,
                    approved_sequences_json, blocked_sequences_json,
                    coverage_runs_json, certificate_through, decision, message,
                    actor, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    decision_id,
                    int(application_id),
                    entry.get("登记编号"),
                    node,
                    evaluation["requested_start"],
                    evaluation["requested_end"],
                    evaluation["approved_start"],
                    evaluation["approved_end"],
                    json.dumps(evaluation["approved_sequences"], ensure_ascii=False),
                    json.dumps(evaluation["blocked_sequences"], ensure_ascii=False),
                    json.dumps(evaluation["coverage_runs"], ensure_ascii=False),
                    evaluation["certificate_through"],
                    decision["decision"],
                    decision["message"],
                    actor,
                    now_iso(),
                ),
            )

        return {
            "decision_id": decision_id,
            "application": entry,
            "evaluation": evaluation,
            "decision": decision,
        }


class ProgressMigrator:
    """cursor JSON → 节点进度表的可暂停、可恢复、可回滚迁移器。"""

    def __init__(self, service: ProgressService, key: str = MIGRATION_KEY) -> None:
        self.service = service
        self.key = key

    def status(self) -> dict[str, Any]:
        state = self.service.get_migration_state(self.key)
        if state is None:
            state = {
                "key": self.key,
                "mode": MODE_LEGACY,
                "migration_id": None,
                "phase": PHASE_IDLE,
                "processed_sources": 0,
                "eligible_sources": 0,
                "quarantined_sources": 0,
                "checkpoint_source_key": None,
                "message": "尚未启动迁移",
                "last_error": None,
            }
        with closing(self.service.connect()) as conn:
            item_counts = {
                row["outcome"]: int(row["count"])
                for row in conn.execute(
                    "SELECT outcome, COUNT(*) AS count FROM progress_migration_items GROUP BY outcome"
                ).fetchall()
            }
            voucher_counts = {
                row["state"]: int(row["count"])
                for row in conn.execute(
                    "SELECT state, COUNT(*) AS count FROM continuity_vouchers GROUP BY state"
                ).fetchall()
            }
        return {**state, "item_counts": item_counts, "voucher_counts": voucher_counts}

    def start(self, migration_id: str | None = None) -> dict[str, Any]:
        migration_id = migration_id or f"MIG-{uuid4().hex[:12]}"
        self.service.update_migration_state(
            self.key,
            mode=MODE_MIGRATING,
            migration_id=migration_id,
            phase=PHASE_RUNNING,
            checkpoint_source_key=None,
            message="迁移已启动",
            last_error=None,
        )
        return self.status()

    def pause(self, message: str = "迁移已暂停；切换尚未完成") -> dict[str, Any]:
        self.service.update_migration_state(
            self.key, mode=MODE_PAUSED, phase=PHASE_PAUSED, message=message
        )
        return self.status()

    def resume(self) -> dict[str, Any]:
        state = self.status()
        if state.get("mode") == MODE_ACTIVE:
            raise ProgressError("已经完成切换，不能继续执行旧迁移流程", status_code=409)
        self.service.update_migration_state(
            self.key,
            mode=MODE_MIGRATING,
            phase=PHASE_RUNNING,
            message="迁移从检查点恢复",
            last_error=None,
        )
        result = self.run()
        return {"status": self.status(), "run": result}

    def rollback(self, reason: str = "人工回滚迁移切换") -> dict[str, Any]:
        now = now_iso()
        with closing(self.service.connect()) as conn, conn:
            current = conn.execute(
                "SELECT migration_id FROM progress_migration_state WHERE key = ?",
                (self.key,),
            ).fetchone()
            migration_id = current["migration_id"] if current else None
            rolled_back = conn.execute(
                """
                UPDATE continuity_vouchers
                SET state = ?, updated_at = ?
                WHERE source_kind = 'legacy_cursor' AND state = ?
                """,
                (VOUCHER_ROLLED_BACK, now, VOUCHER_ACTIVE),
            ).rowcount
            conn.execute(
                """
                UPDATE progress_migration_state
                SET mode = ?, phase = ?, message = ?, last_error = ?, updated_at = ?
                WHERE key = ?
                """,
                (MODE_ROLLED_BACK, PHASE_ROLLED_BACK, reason, reason, now, self.key),
            )
        return {
            "mode": MODE_ROLLED_BACK,
            "phase": PHASE_ROLLED_BACK,
            "migration_id": migration_id,
            "rolled_back_legacy_vouchers": int(rolled_back),
            "reason": reason,
            "status": self.status(),
        }

    def cutover(self) -> dict[str, Any]:
        self.service.update_migration_state(
            self.key, mode=MODE_ACTIVE, phase="cutover", message="节点进度表成为读取源"
        )
        return self.status()

    def run(
        self,
        *,
        until_key: str | None = None,
        fail_after_key: str | None = None,
        limit: int | None = None,
    ) -> dict[str, Any]:
        state = self.status()
        mode = state.get("mode", MODE_LEGACY)
        if mode == MODE_ACTIVE:
            raise ProgressError("迁移已切换到 active，不能重复运行旧迁移", status_code=409)
        if mode == MODE_LEGACY or not state.get("migration_id"):
            self.start()
            state = self.status()
        migration_id = state["migration_id"]

        rows = self.service.read_module_rows(CURSOR_MODULE)
        results: list[dict[str, Any]] = []
        processed = 0

        for index, row in enumerate(rows):
            source_key = source_key_for_cursor(row, index)
            result = self.apply_cursor_row(row, index, migration_id)
            results.append(result)
            processed += 1
            self.service.update_migration_state(
                self.key,
                processed_sources=processed,
                checkpoint_source_key=source_key,
            )

            if until_key is not None and source_key == until_key:
                self.service.update_migration_state(
                    self.key,
                    mode=MODE_PAUSED,
                    phase=PHASE_PAUSED,
                    message=f"已处理到检查点 {source_key}，暂停切换",
                )
                return {
                    "ok": True,
                    "processed": processed,
                    "checkpoint_source_key": source_key,
                    "paused": True,
                    "results": results,
                }

            if fail_after_key is not None and source_key == fail_after_key:
                error = f"迁移进程在来源 {source_key} 后中断"
                self.service.update_migration_state(
                    self.key, phase=PHASE_INTERRUPTED, last_error=error
                )
                raise MigrationInterrupted(error, source_key=source_key)

            if limit is not None and processed >= limit:
                self.service.update_migration_state(
                    self.key,
                    mode=MODE_PAUSED,
                    phase=PHASE_PAUSED,
                    message=f"达到本批 limit={limit}，暂停",
                )
                return {
                    "ok": True,
                    "processed": processed,
                    "checkpoint_source_key": source_key,
                    "paused": True,
                    "results": results,
                }

        self.service.update_migration_state(
            self.key, phase=PHASE_COMPLETED, message="全部 cursor JSON 来源已幂等处理"
        )
        return {"ok": True, "processed": processed, "paused": False, "results": results}

    def apply_cursor_row(
        self, row: dict[str, Any], index: int, migration_id: str
    ) -> dict[str, Any]:
        source_key = source_key_for_cursor(row, index)
        node = normalize_node(row.get("节点名称"))
        raw_seq = row.get("最后序号")
        registration_no = row.get("登记编号")
        confirmed_at = row.get("确认时刻")
        source_status = str(row.get("status") or "")
        record_id = row.get("id")
        try:
            source_record_id = int(record_id) if record_id is not None else None
        except (TypeError, ValueError):
            source_record_id = None
        raw_json = json.dumps(row, ensure_ascii=False)
        now = now_iso()

        base_item = {
            "source_module": CURSOR_MODULE,
            "source_record_id": source_record_id,
            "node_name": node,
            "seq_raw": str(raw_seq) if raw_seq is not None else None,
            "registration_no": str(registration_no) if registration_no is not None else None,
            "confirmed_at": str(confirmed_at) if confirmed_at is not None else None,
            "source_status": source_status,
            "raw_json": raw_json,
            "migration_id": migration_id,
        }

        try:
            seq_value, seq_raw = parse_sequence(raw_seq, field="最后序号")
        except ProgressError as exc:
            with closing(self.service.connect()) as conn, conn:
                self.service.upsert_migration_item(
                    conn,
                    {
                        "source_key": source_key,
                        **base_item,
                        "seq_value": None,
                        "completed": 0,
                        "outcome": OUTCOME_INVALID_SEQUENCE,
                        "eligible": 0,
                        "recoverable": 1,
                        "message": exc.message,
                        "first_seen_at": now,
                        "updated_at": now,
                    },
                )
                self.service.deactivate_source_voucher(conn, source_key, VOUCHER_EXCLUDED)
            return {
                "source_key": source_key,
                "outcome": OUTCOME_INVALID_SEQUENCE,
                "eligible": False,
                "message": exc.message,
            }

        if not node:
            message = "旧记录缺少所属节点名称，已保留原始 JSON 和可恢复台账，不进入连续范围"
            with closing(self.service.connect()) as conn, conn:
                self.service.upsert_migration_item(
                    conn,
                    {
                        "source_key": source_key,
                        **base_item,
                        "seq_value": seq_value,
                        "seq_raw": seq_raw,
                        "completed": 0,
                        "outcome": OUTCOME_QUARANTINED_NODE,
                        "eligible": 0,
                        "recoverable": 1,
                        "message": message,
                        "first_seen_at": now,
                        "updated_at": now,
                    },
                )
                self.service.deactivate_source_voucher(conn, source_key, VOUCHER_EXCLUDED)
            return {
                "source_key": source_key,
                "outcome": OUTCOME_QUARANTINED_NODE,
                "eligible": False,
                "seq_value": seq_value,
                "message": message,
            }

        if not is_completed_cursor(row):
            message = f"旧记录状态为「{source_status or '未知'}」，尚未办结，不进入连续范围"
            with closing(self.service.connect()) as conn, conn:
                self.service.upsert_migration_item(
                    conn,
                    {
                        "source_key": source_key,
                        **base_item,
                        "seq_value": seq_value,
                        "seq_raw": seq_raw,
                        "completed": 0,
                        "outcome": OUTCOME_EXCLUDED_UNFINISHED,
                        "eligible": 0,
                        "recoverable": 1,
                        "message": message,
                        "first_seen_at": now,
                        "updated_at": now,
                    },
                )
                self.service.deactivate_source_voucher(conn, source_key, VOUCHER_EXCLUDED)
            return {
                "source_key": source_key,
                "outcome": OUTCOME_EXCLUDED_UNFINISHED,
                "eligible": False,
                "seq_value": seq_value,
                "message": message,
            }

        voucher_id = voucher_id_for_source(source_key)
        with closing(self.service.connect()) as conn, conn:
            existing_voucher = conn.execute(
                "SELECT voucher_id, state FROM continuity_vouchers WHERE source_key = ?",
                (source_key,),
            ).fetchone()
            self.service.upsert_migration_item(
                conn,
                {
                    "source_key": source_key,
                    **base_item,
                    "seq_value": seq_value,
                    "seq_raw": seq_raw,
                    "completed": 1,
                    "outcome": OUTCOME_MIGRATED,
                    "eligible": 1,
                    "recoverable": 0,
                    "message": "已迁移为节点进度并签发连续凭证",
                    "first_seen_at": now,
                    "updated_at": now,
                },
            )
            self.service.upsert_progress_record(
                conn,
                {
                    "node_name": node,
                    "seq_value": seq_value,
                    "seq_raw": seq_raw,
                    "source_kind": "legacy_cursor",
                    "source_key": source_key,
                    "source_module": CURSOR_MODULE,
                    "source_record_id": source_record_id,
                    "registration_no": str(registration_no) if registration_no is not None else None,
                    "confirmed_at": str(confirmed_at) if confirmed_at is not None else None,
                    "status": source_status,
                    "completed": 1,
                    "migration_id": migration_id,
                    "created_at": now,
                    "updated_at": now,
                },
            )
            self.service.upsert_voucher(
                conn,
                {
                    "voucher_id": voucher_id,
                    "node_name": node,
                    # cursor 的“最后序号”是累计位点，因此该存量登记证明 1..n 已连续办结。
                    "range_start": 1,
                    "range_end": seq_value,
                    "seq_raw": seq_raw,
                    "source_kind": "legacy_cursor",
                    "source_key": source_key,
                    "registration_no": str(registration_no) if registration_no is not None else None,
                    "receipt_no": None,
                    "migration_id": migration_id,
                    "generation": 1,
                    "state": VOUCHER_ACTIVE,
                    "prev_voucher_id": None,
                    "created_at": now,
                    "updated_at": now,
                },
            )

        return {
            "source_key": source_key,
            "outcome": OUTCOME_MIGRATED,
            "eligible": True,
            "node_name": node,
            "seq_value": seq_value,
            "seq_raw": seq_raw,
            "voucher_id": voucher_id,
            "voucher_created": existing_voucher is None,
            "previous_voucher_state": existing_voucher["state"] if existing_voucher else None,
        }


progress_service = ProgressService()
progress_migrator = ProgressMigrator(progress_service)
