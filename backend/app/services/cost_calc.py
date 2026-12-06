"""成本核算领域服务：在通用状态流转之外提供结算恢复入口。

成本科目是结算的落点：断线后按已付批次恢复中断结算、出具结算恢复回执，
实际扣款确认后再从同一入口核销。未核实金额一律保持「待核」，不能显示成已结款。
"""
from __future__ import annotations

from typing import Any

from app.services import settlement
from app.services.base import BaseModuleService
from app.store import store


class CostCalcService(BaseModuleService):
    MODULE = "cost_calc"
    ENTITY = "成本科目"
    OPERATION_TERM = "提交确认"
    ACTION_HOLD = None
    LIST_FIELDS = [
        "科目名称", "费用类型", "金额", "发生日期", "经办人", "所属批次", "备注",
        "合同编号", "请求号", "核销状态", "待核金额",
    ]
    REQUIRED_FIELDS = ["科目名称", "费用类型", "金额"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {
        "提交确认": "待确认",
        "提交成本科目": "已确认",
        "撤回记录": "已撤回",
        "恢复中断结算": "待确认",
        "开具结算恢复回执": "待确认",
        "接收银行流水回执": "待确认",
        "核实原付款": "待确认",
        "核销结算金额": "已确认",
    }
    NEGATIVE_ACTIONS = ["撤回记录"]

    def run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        # 结算动作跨多个模块写账，直接交给 settlement 的同一事务处理；
        # 通用动作仍走基类的单模块事务。
        if action in (
            "恢复中断结算", "开具结算恢复回执", "接收银行流水回执",
            "核实原付款", "核销结算金额",
        ):
            entry = store.find(self.MODULE, entry_id)
            if entry is None:
                return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
            context = {
                "request_no": entry.get("请求号"),
                "contract_no": entry.get("合同编号"),
                "batch": entry.get("所属批次"),
            }
            if action in ("恢复中断结算", "开具结算恢复回执"):
                ok, message, _ = settlement.settlement_service.recover(**context)
                return (entry if ok else None), message
            if action == "接收银行流水回执":
                ok, message, _ = settlement.settlement_service.receive_bank_receipt(
                    **context, operator=entry.get("经办人")
                )
                return (entry if ok else None), message
            if action == "核实原付款":
                ok, message, _ = settlement.settlement_service.verify_original_payment(
                    **context, verifier=entry.get("经办人"), conclusion="已扣款"
                )
                return (entry if ok else None), message
            # 核销结算金额
            ok, message, _ = settlement.settlement_service.write_off(
                **context, operator=entry.get("经办人")
            )
            return (entry if ok else None), message
        return super().run_action(entry_id, action)
