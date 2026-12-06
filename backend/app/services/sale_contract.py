"""销售合同领域服务：字段、状态和动作来自业务配置，数据处理骨架由基类复用。

销售合同额外挂接结算恢复动作：合同确认回出待核金额、末批撤销只释放未交量、
消费结算恢复回执。付款与结算事实由 settlement 服务统一持有。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.services import settlement
from app.store import store


class SaleContractService(BaseModuleService):
    MODULE = "sale_contract"
    ENTITY = "销售合同"
    OPERATION_TERM = "提交确认"
    ACTION_HOLD = None
    LIST_FIELDS = [
        "合同编号", "收购商", "品种", "数量", "单价", "签订日期", "交付期限",
        "已签收量", "已签收金额", "未交量", "待核金额", "可结清金额", "结算状态", "合同待办",
    ]
    REQUIRED_FIELDS = ["合同编号", "收购商", "品种"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {
        "提交确认": "待确认",
        "提交销售合同": "已确认",
        "撤回记录": "已撤回",
        "撤销末批": "已确认",
        "消费结算恢复回执": "已确认",
    }
    NEGATIVE_ACTIONS = ["撤回记录"]

    def run_action(self, entry_id: int, action: str) -> tuple[dict[str, Any] | None, str]:
        # 结算动作要在同一事务里改付款请求、回执、合同和成本科目，
        # 不能再套上一层单模块事务，否则会锁住数据库。
        if action == "撤销末批":
            return settlement.settlement_service.cancel_last_batch(entry_id)
        if action == "消费结算恢复回执":
            return settlement.settlement_service.consume_receipt(entry_id)
        entry = store.find(self.MODULE, entry_id)
        if entry is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        if action == "提交销售合同":
            return settlement.settlement_service.confirm_contract(entry_id)
        if action == "撤回记录" and int(entry.get("已签收量") or 0) > 0:
            # 已签收的合同不能整单撤回抹掉签收事实，只释放未交付末批。
            return settlement.settlement_service.cancel_last_batch(entry_id)
        return super().run_action(entry_id, action)

