"""N5「027 → 迟到 28 → 重放 24-29 → 恢复/回滚」验收时序。

该模块既被单元测试调用，也被 ``scripts/run_n5_progress_scenario.py`` 调用。
所有数据都落在传入的 SQLite 文件中，不依赖外部服务。
"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path
from typing import Any

from app.progress import (
    MODE_PAUSED,
    MODE_ROLLED_BACK,
    PHASE_COMPLETED,
    ProgressMigrator,
    ProgressService,
    parse_sequence,
)


N5_REGISTRATION = "CURS-N5-00027"
N5_REPLAY_REGISTRATION = "REPL-N5-2429"
N5_RECEIPT_NO = "RCP-N5-28"


def n5_cursor_fixture() -> list[dict[str, Any]]:
    return [
        {
            "id": 1,
            "status": "已确认",
            "pending": False,
            "abnormal": False,
            "最后序号": "027",
            "节点名称": "N5",
            "确认时刻": "2026-12-01T16:18:00+08:00",
            "登记编号": N5_REGISTRATION,
            "负责人": "值班人",
            "生效版本": "cursor-v1",
            "附注": "N5 存量消费进度，字符串前导零必须保持原值",
        },
        {
            "id": 2,
            "status": "已确认",
            "pending": False,
            "abnormal": False,
            "最后序号": "031",
            "节点名称": "",
            "确认时刻": "2026-12-01T16:19:00+08:00",
            "登记编号": "CURS-NO-NODE-031",
            "负责人": "值班人",
            "生效版本": "cursor-v1",
            "附注": "找不到所属节点的旧记录，必须保留可恢复结果",
        },
        {
            "id": 3,
            "status": "待确认",
            "pending": True,
            "abnormal": False,
            "最后序号": "030",
            "节点名称": "N6",
            "确认时刻": "2026-12-01T16:19:30+08:00",
            "登记编号": "CURS-N6-030",
            "负责人": "值班人",
            "生效版本": "cursor-v1",
            "附注": "尚未办结，不能进入连续范围",
        },
        {
            "id": 4,
            "status": "已确认",
            "pending": False,
            "abnormal": False,
            "最后序号": "020",
            "节点名称": "N4",
            "确认时刻": "2026-12-01T16:20:00+08:00",
            "登记编号": "CURS-N4-020",
            "负责人": "值班人",
            "生效版本": "cursor-v1",
            "附注": "其他节点，不能与 N5 合并",
        },
    ]


def n5_replay_fixture() -> list[dict[str, Any]]:
    return [
        {
            "id": 1,
            "status": "待确认",
            "pending": True,
            "abnormal": False,
            "节点名称": "N5",
            "起始序号": "24",
            "截止序号": "29",
            "重放原因": "N5 迁移期间迟到 28 回执，值班人核对 24 到 29 的可补范围",
            "登记编号": N5_REPLAY_REGISTRATION,
            "负责人": "值班人",
            "生效版本": "replay-v1",
            "附注": "办理中的重放申请，迁移和回滚期间仍需可查询",
        }
    ]


def seed_n5_fixture(service: ProgressService) -> dict[str, Any]:
    with service.connect() as conn, conn:
        service.write_module_rows("cursor", n5_cursor_fixture(), conn)
        service.write_module_rows("replay", n5_replay_fixture(), conn)
    return {"cursor_rows": len(n5_cursor_fixture()), "replay_rows": 1}


def _check(checks: dict[str, Any], name: str, actual: Any, expected: Any) -> None:
    checks[name] = {"actual": actual, "expected": expected, "passed": actual == expected}


def run_n5_scenario(db_path: str | Path | None = None) -> dict[str, Any]:
    temporary_directory: tempfile.TemporaryDirectory[str] | None = None
    if db_path is None:
        temporary_directory = tempfile.TemporaryDirectory(prefix="n5-progress-")
        db_path = Path(temporary_directory.name) / "n5-progress.sqlite3"
    db_path = Path(db_path)

    service = ProgressService(db_path)
    seed = seed_n5_fixture(service)
    migrator = ProgressMigrator(service)
    timeline: list[dict[str, Any]] = []
    checks: dict[str, Any] = {}

    def record(event: str, **details: Any) -> None:
        timeline.append({"event": event, **details})

    # 1. 启动迁移，并只处理到 N5 的 cursor:1（最后序号原始值 "027"）。
    migrator.start(migration_id="MIG-N5-ACCEPTANCE")
    first_batch = migrator.run(until_key="cursor:1")
    paused_state = migrator.status()
    record("migrate_n5_027_and_pause", result=first_batch, state_mode=paused_state["mode"])
    _check(checks, "paused_after_n5_27", paused_state["mode"], MODE_PAUSED)

    legacy_n5_before = service.get_legacy_cursor(registration_no=N5_REGISTRATION)
    _check(
        checks,
        "legacy_027_raw_preserved",
        legacy_n5_before is not None and legacy_n5_before.get("最后序号"),
        "027",
    )
    numeric_27, raw_27 = parse_sequence(legacy_n5_before["最后序号"])
    _check(checks, "string_027_numeric_value", numeric_27, 27)
    _check(checks, "string_027_raw_unchanged", raw_27, "027")

    cert_at_27 = service.evaluate_replay("N5", 24, 29)
    _check(
        checks,
        "n5_coverage_before_receipt",
        cert_at_27["coverage_runs"],
        [{"start": 1, "end": 27, "sources": ["cursor:1"]}],
    )
    _check(checks, "replay_blocked_28_29_before_receipt", cert_at_27["blocked_sequences"], [28, 29])

    # 2. 序号 28 的迟到回执到达；重复投递同一回执也只能落一次凭证。
    receipt_28 = service.confirm_receipt(
        node_name="N5",
        seq="028",
        receipt_no=N5_RECEIPT_NO,
        registration_no="CURS-N5-028-RECEIPT",
        confirmed_at="2026-12-01T16:21:00+08:00",
    )
    duplicate_receipt_28 = service.confirm_receipt(
        node_name="N5",
        seq="028",
        receipt_no=N5_RECEIPT_NO,
        registration_no="CURS-N5-028-RECEIPT",
        confirmed_at="2026-12-01T16:21:00+08:00",
    )
    record(
        "late_receipt_28_arrived",
        receipt=receipt_28,
        duplicate_created=duplicate_receipt_28["created"],
    )
    _check(checks, "receipt_28_first_created", receipt_28["created"], True)
    _check(checks, "receipt_28_duplicate_not_created", duplicate_receipt_28["created"], False)

    cert_at_28 = service.evaluate_replay("N5", 24, 29)
    _check(
        checks,
        "n5_continuous_through_28",
        cert_at_28["coverage_runs"],
        [{"start": 1, "end": 28, "sources": ["cursor:1", f"receipt:{N5_RECEIPT_NO}"]}],
    )
    _check(checks, "approved_24_to_28", cert_at_28["approved_sequences"], [24, 25, 26, 27, 28])
    _check(checks, "blocked_29", cert_at_28["blocked_sequences"], [29])

    # 3. 值班人对仍在办理的 REPL-N5-2429 执行核准；29 未办结不能核准。
    application_before = service.get_replay_application(1)
    _check(checks, "replay_application_queryable_before_approval", application_before is not None, True)
    approval = service.approve_replay_application(1, actor="值班人")
    record("approve_24_29_with_certificate", decision=approval["decision"])
    _check(checks, "approval_decision", approval["decision"]["decision"], "partial")
    _check(
        checks,
        "approval_approved_sequences",
        approval["evaluation"]["approved_sequences"],
        [24, 25, 26, 27, 28],
    )
    _check(checks, "approval_blocked_29", approval["evaluation"]["blocked_sequences"], [29])
    _check(
        checks,
        "application_remains_in_progress",
        approval["application"]["status"],
        "待确认",
    )
    _check(
        checks,
        "application_retains_blocked_29",
        approval["application"].get("未核准序号"),
        [29],
    )

    # 4. 中途恢复迁移，处理缺节点、未办结和其他节点来源；随后回滚一次。
    resume_result = migrator.resume()
    record("migration_resumed", result=resume_result)
    resumed_status = migrator.status()
    _check(checks, "migration_phase_completed_after_resume", resumed_status["phase"], PHASE_COMPLETED)

    n6_runs_before_rollback = service.evaluate_replay("N6", 29, 30)
    _check(checks, "unfinished_n6_not_in_certificate", n6_runs_before_rollback["coverage_runs"], [])
    n4_runs = service.evaluate_replay("N4", 20, 20)
    _check(
        checks,
        "other_node_n4_not_merged_into_n5",
        n4_runs["approved_sequences"],
        [20],
    )
    missing_node_item = service.get_migration_item("cursor:2")
    _check(
        checks,
        "missing_node_record_retained_recoverable",
        missing_node_item is not None
        and missing_node_item["outcome"] == "quarantined_missing_node"
        and bool(missing_node_item["recoverable"])
        and json.loads(missing_node_item["raw_json"])["登记编号"] == "CURS-NO-NODE-031",
        True,
    )
    unfinished_item = service.get_migration_item("cursor:3")
    _check(
        checks,
        "unfinished_record_ledger_excluded",
        unfinished_item is not None and unfinished_item["outcome"] == "excluded_unfinished",
        True,
    )

    rollback_result = migrator.rollback("N5 验收演练：恢复后回滚一次")
    record("migration_rolled_back_once", result=rollback_result)
    _check(checks, "rollback_mode", rollback_result["mode"], MODE_ROLLED_BACK)
    _check(
        checks,
        "rollback_deactivates_two_legacy_checkpoints",
        rollback_result["rolled_back_legacy_vouchers"],
        2,  # N5 的 27 累计凭证与 N4 的 20 凭证；缺节点/未办结来源本就没有凭证
    )
    all_n5_vouchers = service.vouchers_for_node("N5", state=None)
    legacy_n5_voucher = next(
        (item for item in all_n5_vouchers if item["source_key"] == "cursor:1"), None
    )
    _check(
        checks,
        "legacy_voucher_27_state_after_rollback",
        legacy_n5_voucher["state"] if legacy_n5_voucher else None,
        "rolled_back",
    )
    receipt_n5_voucher = next(
        (item for item in all_n5_vouchers if item["source_key"] == f"receipt:{N5_RECEIPT_NO}"),
        None,
    )
    _check(
        checks,
        "receipt_28_voucher_remains_durable_after_rollback",
        receipt_n5_voucher["state"] if receipt_n5_voucher else None,
        "active",
    )

    # 5. 回滚后核对原值、28 的唯一凭证、申请结果和回滚期间连续性。
    legacy_n5_after = service.get_legacy_cursor(registration_no=N5_REGISTRATION)
    _check(
        checks,
        "legacy_027_still_queryable_after_rollback",
        legacy_n5_after is not None
        and legacy_n5_after.get("最后序号") == "027"
        and legacy_n5_after.get("登记编号") == N5_REGISTRATION
        and legacy_n5_after.get("节点名称") == "N5",
        True,
    )
    receipt_28_voucher_count = service.count_vouchers(
        node_name="N5", range_end=28, source_kind="late_receipt"
    )
    _check(checks, "seq28_enters_certificate_exactly_once", receipt_28_voucher_count, 1)
    receipt_28_row_count = (
        service.connect()
        .execute("SELECT COUNT(*) AS count FROM progress_receipts WHERE node_name='N5' AND seq_value=28")
        .fetchone()["count"]
    )
    _check(checks, "seq28_receipt_row_count", int(receipt_28_row_count), 1)

    after_rollback_eval = service.evaluate_replay("N5", 24, 29)
    _check(
        checks,
        "rollback_excludes_migrated_24_27_range",
        after_rollback_eval["approved_sequences"],
        [],
    )
    _check(
        checks,
        "rollback_keeps_receipt_28_as_standalone_run",
        after_rollback_eval["coverage_runs"],
        [{"start": 28, "end": 28, "sources": [f"receipt:{N5_RECEIPT_NO}"]}],
    )
    _check(checks, "rollback_still_blocks_29", after_rollback_eval["blocked_sequences"], [24, 25, 26, 27, 28, 29])

    replay_after_rollback = service.get_replay_application(1)
    _check(checks, "replay_application_queryable_after_rollback", replay_after_rollback is not None, True)
    _check(
        checks,
        "replay_result_retained_after_rollback",
        replay_after_rollback is not None
        and replay_after_rollback["进度凭证核对"]["decision"] == "partial"
        and replay_after_rollback["核准序号"] == [24, 25, 26, 27, 28]
        and replay_after_rollback["未核准序号"] == [29]
        and replay_after_rollback["status"] == "待确认",
        True,
    )

    decision_count = service.connect().execute(
        "SELECT COUNT(*) AS count FROM replay_progress_decisions WHERE application_id=1"
    ).fetchone()["count"]
    _check(checks, "replay_decision_audit_count", int(decision_count), 1)

    passed = all(item["passed"] for item in checks.values())
    report = {
        "ok": passed,
        "db_path": str(db_path),
        "seed": seed,
        "timeline": timeline,
        "checks": checks,
        "summary": {
            "legacy_n5_raw_sequence": "027",
            "legacy_n5_numeric_sequence": 27,
            "receipt_28_voucher_count": receipt_28_voucher_count,
            "approval_decision": approval["decision"]["decision"],
            "approved_sequences": approval["evaluation"]["approved_sequences"],
            "blocked_sequences": approval["evaluation"]["blocked_sequences"],
            "rollback_mode": rollback_result["mode"],
            "rolled_back_legacy_vouchers": rollback_result["rolled_back_legacy_vouchers"],
        },
    }
    if temporary_directory is not None:
        report["temporary_db"] = True
        temporary_directory.cleanup()
    return report
