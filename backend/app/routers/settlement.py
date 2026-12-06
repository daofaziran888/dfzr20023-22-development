"""销售结算恢复接口：按原请求号恢复中断结算、出具回执、核实付款与核销。

这些入口不替代销售合同/成本核算的资源路由，而是把跨模块结算事实集中起来，
让财务、合同员和办公室都能在同一处看清款项与合同余额哪些环节已经办成。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel, Field

from app.services import settlement

router = APIRouter(prefix="/api/settlement", tags=["销售结算恢复"])


class SettlementContext(BaseModel):
    request_no: str | None = None
    contract_no: str | None = None
    batch: str | None = None
    operator: str | None = None


class BankReceiptPayload(SettlementContext):
    bank_flow_no: str | None = None
    result: str | None = None
    amount: float | None = None
    remark: str | None = None


class VerifyPayload(SettlementContext):
    verifier: str | None = None
    conclusion: str | None = None
    amount: float | None = None
    bank_flow_no: str | None = None
    remark: str | None = None


@router.get("/status")
def settlement_status(
    request_no: str | None = None,
    contract_no: str | None = None,
    batch: str | None = None,
) -> dict[str, Any]:
    """办公室核实入口：款项、回执和合同余额各环节是否办成。"""
    return settlement.settlement_service.status(
        request_no=request_no, contract_no=contract_no, batch=batch
    )


@router.post("/recover")
def recover_settlement(payload: SettlementContext) -> dict[str, Any]:
    """按已付批次恢复中断结算并出具结算恢复回执（幂等，不会重复支付）。"""
    ok, message, result = settlement.settlement_service.recover(
        request_no=payload.request_no,
        contract_no=payload.contract_no,
        batch=payload.batch,
        operator=payload.operator,
    )
    # 合并顺序：结算结果里的 ok 以本次操作的结果为准。
    return {**result, "ok": ok, "message": message}


@router.post("/bank-receipt")
def receive_bank_receipt(payload: BankReceiptPayload) -> dict[str, Any]:
    """合同员接收银行之后送来的流水回执。"""
    ok, message, result = settlement.settlement_service.receive_bank_receipt(
        request_no=payload.request_no,
        contract_no=payload.contract_no,
        batch=payload.batch,
        bank_flow_no=payload.bank_flow_no,
        result=payload.result,
        amount=payload.amount,
        operator=payload.operator,
        remark=payload.remark,
    )
    # 合并顺序：结算结果里的 ok 以本次操作的结果为准。
    return {**result, "ok": ok, "message": message}


@router.post("/verify")
def verify_original_payment(payload: VerifyPayload) -> dict[str, Any]:
    """财务拿原请求号向银行查证后的核实入口。"""
    ok, message, result = settlement.settlement_service.verify_original_payment(
        request_no=payload.request_no,
        contract_no=payload.contract_no,
        batch=payload.batch,
        verifier=payload.verifier,
        conclusion=payload.conclusion,
        amount=payload.amount,
        bank_flow_no=payload.bank_flow_no,
        remark=payload.remark,
    )
    # 合并顺序：结算结果里的 ok 以本次操作的结果为准。
    return {**result, "ok": ok, "message": message}


@router.post("/write-off")
def write_off_settlement(payload: SettlementContext) -> dict[str, Any]:
    """实际扣款确认后，从同一结算入口核销已核实金额（幂等）。"""
    ok, message, result = settlement.settlement_service.write_off(
        request_no=payload.request_no,
        contract_no=payload.contract_no,
        batch=payload.batch,
        operator=payload.operator,
    )
    # 合并顺序：结算结果里的 ok 以本次操作的结果为准。
    return {**result, "ok": ok, "message": message}


@router.post("/contract/{entry_id}/confirm")
def confirm_contract(entry_id: int, payload: SettlementContext | None = None) -> dict[str, Any]:
    """回执未到时由销售合同操作员办理现有合同确认。"""
    entry, message = settlement.settlement_service.confirm_contract(
        entry_id, operator=(payload.operator if payload else None)
    )
    return {"ok": entry is not None, "message": message, "entry": entry}


@router.post("/contract/{entry_id}/cancel-last-batch")
def cancel_last_batch(entry_id: int, payload: SettlementContext | None = None) -> dict[str, Any]:
    """末批撤销只释放未交量，保留已签收事实。"""
    entry, message = settlement.settlement_service.cancel_last_batch(
        entry_id, operator=(payload.operator if payload else None)
    )
    return {"ok": entry is not None, "message": message, "entry": entry}


@router.post("/contract/{entry_id}/consume-receipt")
def consume_receipt(entry_id: int, payload: SettlementContext | None = None) -> dict[str, Any]:
    """销售合同消费结算恢复回执。"""
    entry, message = settlement.settlement_service.consume_receipt(
        entry_id, operator=(payload.operator if payload else None)
    )
    return {"ok": entry is not None, "message": message, "entry": entry}
