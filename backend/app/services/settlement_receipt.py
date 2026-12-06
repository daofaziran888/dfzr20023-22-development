"""结算恢复回执领域服务：回执只读，出具和核销都走 settlement 的同一事务。"""
from __future__ import annotations

from app.services.base import BaseModuleService


class SettlementReceiptService(BaseModuleService):
    MODULE = "_settlement_receipt"
    ENTITY = "结算恢复回执"
    LIST_FIELDS = [
        "回执号", "请求号", "合同编号", "金额", "签收量", "付款状态",
        "结算状态", "待核金额", "可结清金额", "已核销金额", "核实环节",
        "下一步", "出具人", "出具时间",
    ]
    REQUIRED_FIELDS = ["回执号", "请求号"]
    STATUS_ORDER = ["待核", "可结清", "已核销", "无付款事实"]
    # 回执由恢复/核实入口一次性出具，不允许直接登记或改状态。
    ACTION_RULES: dict[str, str] = {}
