"""N5 节点进度迁移、连续凭证和重放核准的回归测试。"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.progress import (
    MigrationInterrupted,
    ProgressMigrator,
    ProgressService,
    parse_sequence,
)
from app.progress_scenario import run_n5_scenario, seed_n5_fixture


class SequenceCompatibilityTests(unittest.TestCase):
    def test_legacy_zero_padded_string_keeps_raw_and_numeric_value(self):
        value, raw = parse_sequence("027", field="最后序号")
        self.assertEqual(value, 27)
        self.assertEqual(raw, "027")

        value, raw = parse_sequence(" 028 ")
        self.assertEqual(value, 28)
        self.assertEqual(raw, " 028 ")

        self.assertEqual(parse_sequence(29)[0], 29)
        with self.assertRaises(Exception):
            parse_sequence("N5-029")


class N5AcceptanceScenarioTests(unittest.TestCase):
    def test_exact_timeline_passes_all_invariants(self):
        with tempfile.TemporaryDirectory() as temporary:
            db_path = Path(temporary) / "n5-progress.sqlite3"
            report = run_n5_scenario(db_path)

            failed = [name for name, check in report["checks"].items() if not check["passed"]]
            self.assertEqual(
                failed,
                [],
                msg=json.dumps(
                    {name: report["checks"][name] for name in failed},
                    ensure_ascii=False,
                    indent=2,
                ),
            )
            self.assertTrue(report["ok"])
            self.assertEqual(report["summary"]["legacy_n5_raw_sequence"], "027")
            self.assertEqual(report["summary"]["legacy_n5_numeric_sequence"], 27)
            self.assertEqual(report["summary"]["receipt_28_voucher_count"], 1)
            self.assertEqual(report["summary"]["approval_decision"], "partial")
            self.assertEqual(
                report["summary"]["approved_sequences"], [24, 25, 26, 27, 28]
            )
            self.assertEqual(report["summary"]["blocked_sequences"], [29])
            self.assertEqual(report["summary"]["rollback_mode"], "rolled_back")


class MigrationIdempotencyTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.db_path = Path(self.temporary.name) / "progress.sqlite3"
        self.service = ProgressService(self.db_path)
        seed_n5_fixture(self.service)
        self.migrator = ProgressMigrator(self.service)
        self.migrator.start("MIG-IDEMPOTENT")

    def test_interrupt_resume_and_rollback_retry_advance_source_only_once(self):
        # 处理 N5 的 027 后注入进程中断；该来源已经提交。
        with self.assertRaises(MigrationInterrupted):
            self.migrator.run(fail_after_key="cursor:1")

        item = self.service.get_migration_item("cursor:1")
        self.assertIsNotNone(item)
        self.assertEqual(item["outcome"], "migrated")
        self.assertEqual(item["attempts"], 1)
        self.assertEqual(
            self.service.count_vouchers(node_name="N5", range_end=27, source_kind="legacy_cursor"),
            1,
        )

        # 迟到的 28 回执到达；即使重复投递也只保留一条凭证。
        receipt = self.service.confirm_receipt(
            node_name="N5", seq="028", receipt_no="RCP-N5-28"
        )
        duplicate = self.service.confirm_receipt(
            node_name="N5", seq="028", receipt_no="RCP-N5-28"
        )
        self.assertTrue(receipt["created"])
        self.assertFalse(duplicate["created"])

        # 中断后恢复：cursor:1 被幂等重放，不新增来源记录或凭证。
        self.migrator.resume()
        with self.service.connect() as conn:
            voucher_source_count = conn.execute(
                "SELECT COUNT(*) AS count FROM continuity_vouchers WHERE source_key='cursor:1'"
            ).fetchone()["count"]
            record_source_count = conn.execute(
                "SELECT COUNT(*) AS count FROM progress_records WHERE source_key='cursor:1'"
            ).fetchone()["count"]
            voucher_28_count = conn.execute(
                "SELECT COUNT(*) AS count FROM continuity_vouchers "
                "WHERE node_name='N5' AND range_end=28 AND source_kind='late_receipt'"
            ).fetchone()["count"]
        self.assertEqual(int(voucher_source_count), 1)
        self.assertEqual(int(record_source_count), 1)
        self.assertEqual(int(voucher_28_count), 1)
        self.assertEqual(self.service.get_migration_item("cursor:1")["attempts"], 2)

        evaluation = self.service.evaluate_replay("N5", 24, 29)
        self.assertEqual(evaluation["approved_sequences"], [24, 25, 26, 27, 28])
        self.assertEqual(evaluation["blocked_sequences"], [29])

        # 回滚迁移段后，27 不再属于 active 连续范围；28 回执仍保留。
        rollback = self.migrator.rollback("幂等测试回滚")
        self.assertEqual(rollback["rolled_back_legacy_vouchers"], 2)
        after_rollback = self.service.evaluate_replay("N5", 24, 29)
        self.assertEqual(after_rollback["approved_sequences"], [])
        self.assertEqual(after_rollback["coverage_runs"][0]["end"], 28)

        # 回滚后重试：同一来源重新激活同一凭证，序号仍只推进一次。
        self.migrator.resume()
        self.migrator.run()
        with self.service.connect() as conn:
            voucher_source_count = conn.execute(
                "SELECT COUNT(*) AS count FROM continuity_vouchers WHERE source_key='cursor:1'"
            ).fetchone()["count"]
            n5_27_state = conn.execute(
                "SELECT state FROM continuity_vouchers WHERE source_key='cursor:1'"
            ).fetchone()["state"]
            total_n5_vouchers = conn.execute(
                "SELECT COUNT(*) AS count FROM continuity_vouchers WHERE node_name='N5'"
            ).fetchone()["count"]
        self.assertEqual(int(voucher_source_count), 1)
        self.assertEqual(n5_27_state, "active")
        # N5 只有 cursor:1 的 27 凭证和 receipt 28 凭证两条，不能因重试膨胀。
        self.assertEqual(int(total_n5_vouchers), 2)
        retried = self.service.evaluate_replay("N5", 24, 29)
        self.assertEqual(retried["approved_sequences"], [24, 25, 26, 27, 28])


class ReplayServiceCertificateActionTests(unittest.TestCase):
    def test_generic_replay_action_enforces_continuous_certificate(self):
        with tempfile.TemporaryDirectory() as temporary:
            db_path = Path(temporary) / "workbench.sqlite3"
            env_patch = patch.dict(os.environ, {"WORKBENCH_DB": str(db_path)})
            env_patch.start()
            self.addCleanup(env_patch.stop)

            from app.store import Store

            temporary_store = Store()
            progress = ProgressService(db_path)
            seed_n5_fixture(progress)
            migrator = ProgressMigrator(progress)
            migrator.start("MIG-SERVICE")
            migrator.run(until_key="cursor:1")
            progress.confirm_receipt(node_name="N5", seq="028", receipt_no="RCP-N5-28")

            from app.services import base as base_module
            from app.services.replay import ReplayService

            replay_service = ReplayService()
            with (
                patch.object(base_module, "store", temporary_store),
                patch("app.services.replay.progress_service", progress),
            ):
                entry, message = replay_service.run_action(1, "核准重放")
                self.assertIsNotNone(entry)
                self.assertEqual(entry["status"], "待确认")
                self.assertEqual(entry["核准序号"], [24, 25, 26, 27, 28])
                self.assertEqual(entry["未核准序号"], [29])
                self.assertIn("29", message)

                created, missing = replay_service.create_entry(
                    {
                        "起始序号": "1",
                        "截止序号": "2",
                        "重放原因": "缺少节点的申请",
                    }
                )
                self.assertEqual(missing, [])
                self.assertIsNotNone(created)
                missing_node_entry, missing_message = replay_service.run_action(
                    created["id"], "核准重放"
                )
                self.assertIsNone(missing_node_entry)
                self.assertIn("节点名称", missing_message)

            persisted = next(
                row for row in temporary_store.rows("replay") if row["id"] == 1
            )
            self.assertEqual(persisted["status"], "待确认")
            self.assertEqual(persisted["核准序号"], [24, 25, 26, 27, 28])


if __name__ == "__main__":
    unittest.main()
