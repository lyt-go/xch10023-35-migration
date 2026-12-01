"""节点进度迁移与连续凭证的运维/查询 API。"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.progress import (
    ProgressError,
    ProgressMigrator,
    ProgressService,
    progress_migrator,
    progress_service,
)

router = APIRouter(prefix="/api/progress", tags=["节点进度迁移"])


class ReceiptRequest(BaseModel):
    node_name: str = Field(min_length=1)
    seq: int | str
    receipt_no: str | None = None
    registration_no: str | None = None
    confirmed_at: str | None = None
    status: str = "已确认"
    completed: bool | None = None
    raw: dict[str, Any] | None = None


class MigrationRunRequest(BaseModel):
    until_key: str | None = None
    fail_after_key: str | None = None
    limit: int | None = Field(default=None, ge=1)
    migration_id: str | None = None
    reason: str | None = None


class ReplayApprovalRequest(BaseModel):
    application_id: int | None = None
    node_name: str | None = None
    start_seq: int | str | None = None
    end_seq: int | str | None = None
    actor: str = "值班员"


def _http_error(exc: ProgressError) -> HTTPException:
    return HTTPException(status_code=exc.status_code, detail=exc.message)


@router.get("/migration/status")
def migration_status() -> dict[str, Any]:
    return progress_migrator.status()


@router.post("/migration/start", status_code=201)
def migration_start(body: MigrationRunRequest | None = None) -> dict[str, Any]:
    try:
        return progress_migrator.start(body.migration_id if body else None)
    except ProgressError as exc:
        raise _http_error(exc) from exc


@router.post("/migration/run")
def migration_run(body: MigrationRunRequest) -> dict[str, Any]:
    try:
        return progress_migrator.run(
            until_key=body.until_key,
            fail_after_key=body.fail_after_key,
            limit=body.limit,
        )
    except ProgressError as exc:
        raise _http_error(exc) from exc


@router.post("/migration/pause")
def migration_pause(body: MigrationRunRequest | None = None) -> dict[str, Any]:
    try:
        return progress_migrator.pause(body.reason if body and body.reason else "API 暂停迁移")
    except ProgressError as exc:
        raise _http_error(exc) from exc


@router.post("/migration/resume")
def migration_resume() -> dict[str, Any]:
    try:
        return progress_migrator.resume()
    except ProgressError as exc:
        raise _http_error(exc) from exc


@router.post("/migration/rollback")
def migration_rollback(body: MigrationRunRequest | None = None) -> dict[str, Any]:
    try:
        return progress_migrator.rollback(body.reason if body and body.reason else "API 回滚迁移")
    except ProgressError as exc:
        raise _http_error(exc) from exc


@router.post("/migration/cutover")
def migration_cutover() -> dict[str, Any]:
    try:
        return progress_migrator.cutover()
    except ProgressError as exc:
        raise _http_error(exc) from exc


@router.get("/cursors")
def list_cursors(node_name: str | None = None) -> dict[str, Any]:
    return {
        "node_name": node_name,
        "legacy_records": progress_service.list_legacy_cursors(node_name),
        "migration_items": progress_service.list_migration_items(node_name),
        "progress_records": progress_service.list_progress_records(node_name),
    }


@router.get("/migration/items/{source_key:path}")
def migration_item(source_key: str) -> dict[str, Any]:
    item = progress_service.get_migration_item(source_key)
    if item is None:
        raise HTTPException(status_code=404, detail=f"迁移来源 {source_key} 不存在")
    return item


@router.get("/nodes/{node_name}/certificate")
def node_certificate(node_name: str) -> dict[str, Any]:
    try:
        vouchers = progress_service.vouchers_for_node(node_name, state=None)
        active = [item for item in vouchers if item["state"] == "active"]
        intervals = [
            (item["range_start"], item["range_end"], item["source_key"]) for item in active
        ]
        from app.progress import merge_interval_runs

        return {
            "node_name": node_name,
            "vouchers": vouchers,
            "active_runs": merge_interval_runs(intervals),
        }
    except ProgressError as exc:
        raise _http_error(exc) from exc


@router.get("/nodes/{node_name}/coverage")
def node_coverage(node_name: str, start: int = 1, end: int = 10_000_000) -> dict[str, Any]:
    try:
        return progress_service.evaluate_replay(node_name, start, end)
    except ProgressError as exc:
        raise _http_error(exc) from exc


@router.post("/receipts", status_code=201)
def confirm_receipt(body: ReceiptRequest) -> dict[str, Any]:
    try:
        return progress_service.confirm_receipt(**body.model_dump())
    except ProgressError as exc:
        raise _http_error(exc) from exc


@router.get("/replay-applications/{application_id}")
def get_replay_application(application_id: int) -> dict[str, Any]:
    application = progress_service.get_replay_application(application_id)
    if application is None:
        raise HTTPException(status_code=404, detail=f"重放申请 {application_id} 不存在")
    return application


@router.post("/replay-approvals")
def approve_replay(body: ReplayApprovalRequest) -> dict[str, Any]:
    try:
        if body.application_id is not None:
            return progress_service.approve_replay_application(
                body.application_id,
                actor=body.actor,
                node_name=body.node_name,
            )
        if body.node_name is None or body.start_seq is None or body.end_seq is None:
            raise ProgressError(
                "必须提供 application_id，或同时提供 node_name、start_seq、end_seq",
                status_code=422,
            )
        evaluation = progress_service.evaluate_replay(
            body.node_name, body.start_seq, body.end_seq
        )
        return {"evaluation": evaluation}
    except ProgressError as exc:
        raise _http_error(exc) from exc
