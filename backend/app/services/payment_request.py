"""付款请求领域服务：只允许按原单核对，不允许在同一合同/批次上再发一笔付款。"""
from __future__ import annotations

from typing import Any

from app.services import settlement
from app.services.base import BaseModuleService


class PaymentRequestService(BaseModuleService):
    MODULE = "_payment_request"
    ENTITY = "付款请求"
    LIST_FIELDS = [
        "请求号", "合同编号", "批次", "签收量", "金额", "币种",
        "请求状态", "扣款状态", "银行流水号", "提交人", "提交时间", "备注",
    ]
    REQUIRED_FIELDS = ["请求号", "合同编号", "金额"]
    STATUS_ORDER = ["银行已受理", "已扣款", "待核实", "扣款失败"]
    ACTION_RULES = {
        "恢复中断结算": "银行已受理",
        "接收银行流水回执": "银行已受理",
        "核实原付款": "银行已受理",
    }

    def create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        # 新发付款要在 settlement 的跨模块事务里做重复校验，不能再套单模块事务。
        return settlement.settlement_service.create_payment_request(values)

    def run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        entry = self.get_entry(entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        context = {
            "request_no": entry.get("请求号"),
            "contract_no": entry.get("合同编号"),
            "batch": entry.get("批次"),
        }
        if action == "恢复中断结算":
            ok, message, _ = settlement.settlement_service.recover(**context)
            return (entry if ok else None), message
        if action == "接收银行流水回执":
            ok, message, _ = settlement.settlement_service.receive_bank_receipt(
                **context, operator=entry.get("提交人")
            )
            return (entry if ok else None), message
        if action == "核实原付款":
            ok, message, _ = settlement.settlement_service.verify_original_payment(
                **context, verifier=entry.get("提交人"), conclusion="已扣款"
            )
            return (entry if ok else None), message
        return super().run_action(entry_id, action)
