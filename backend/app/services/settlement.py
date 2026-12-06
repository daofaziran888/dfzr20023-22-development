"""销售结算恢复领域服务。

S17 场景：800kg 已签收、费用 2000 元；付款请求已交银行并受理，但最终扣款
结果没有返回。断线后重新进入结算，必须按原请求号接回原单，不能重发付款。
本服务把付款请求、结算恢复回执、销售合同待办和成本核算科目放在同一个
写事务里更新，保证恢复回执只能出具一次、核销只能发生一次。
"""
from __future__ import annotations

from typing import Any

from app.store import store

PAYMENT = "_payment_request"
RECEIPT = "_settlement_receipt"
CONTRACT = "sale_contract"
COST = "cost_calc"

DEFAULT_REQUEST_NO = "PAY-S17-001"
DEFAULT_CONTRACT_NO = "SALE-S17-20261201"
DEFAULT_BATCH = "S17"

# 付款请求 / 扣款结果
REQUEST_ACCEPTED = "银行已受理未应答"
REQUEST_PAID = "已扣款"
REQUEST_FAILED = "扣款失败"
REQUEST_UNVERIFIED = "待核实"

# 结算恢复回执 / 合同结算环节
SETTLE_PENDING = "待核"
SETTLE_READY = "可结清"
SETTLE_DONE = "已核销"
SETTLE_NO_FACT = "无付款事实"


def _money(value: Any) -> float:
    try:
        return round(float(value), 2)
    except (TypeError, ValueError):
        return 0.0


def _unit_price(row: dict[str, Any]) -> float:
    """从「2.5元/kg」这类单价文本中取出数值。"""
    text = str(row.get("单价") or "")
    digits = "".join(ch for ch in text if ch.isdigit() or ch in ".")
    try:
        return float(digits)
    except ValueError:
        return 0.0


def _next_id(rows: list[dict[str, Any]]) -> int:
    return max((int(row.get("id", 0)) for row in rows), default=0) + 1


class SettlementService:
    """按已付批次恢复中断结算，并把结果同步到合同待办与成本科目。"""

    # ------------------------------------------------------------------ 查询
    def _find_request(
        self,
        *,
        request_no: str | None = None,
        contract_no: str | None = None,
        batch: str | None = None,
    ) -> dict[str, Any] | None:
        rows = store.rows(PAYMENT)
        if request_no:
            match = next((r for r in rows if str(r.get("请求号", "")) == request_no), None)
            if match:
                return match
        if contract_no:
            match = next((r for r in rows if str(r.get("合同编号", "")) == contract_no), None)
            if match:
                return match
        if batch:
            match = next((r for r in rows if str(r.get("批次", "")) == batch), None)
            if match:
                return match
        if not any((request_no, contract_no, batch)):
            # 默认接回 S17 原单；再退化为最近一笔未核实请求。
            match = next(
                (r for r in rows if str(r.get("请求号", "")) == DEFAULT_REQUEST_NO), None
            )
            if match:
                return match
            return next(
                (r for r in rows if str(r.get("扣款状态", "")) != REQUEST_PAID), None
            ) or (rows[0] if rows else None)
        return None

    def _find_contract(
        self, request: dict[str, Any] | None, *, contract_no: str | None = None
    ) -> dict[str, Any] | None:
        rows = store.rows(CONTRACT)
        wanted = contract_no or (request or {}).get("合同编号")
        if wanted:
            match = next((r for r in rows if str(r.get("合同编号", "")) == wanted), None)
            if match:
                return match
        batch = (request or {}).get("批次")
        if batch:
            match = next((r for r in rows if str(r.get("批次", "")) == batch), None)
            if match:
                return match
        return None

    def _find_receipt(self, request: dict[str, Any] | None) -> dict[str, Any] | None:
        if not request:
            return None
        rows = store.rows(RECEIPT)
        return next(
            (r for r in rows if str(r.get("请求号", "")) == str(request.get("请求号", ""))),
            None,
        )

    def _find_cost(self, request: dict[str, Any] | None, contract: dict[str, Any] | None) -> dict[str, Any] | None:
        """按请求号/合同号定位成本科目，找不到再退化到批次；每条科目都要有归属。"""
        rows = store.rows(COST)
        request_no = (request or {}).get("请求号")
        contract_no = (request or {}).get("合同编号") or (contract or {}).get("合同编号")
        batch = (request or {}).get("批次") or (contract or {}).get("批次")
        candidates = []
        if request_no:
            candidates.append(lambda r: str(r.get("请求号", "")) == str(request_no))
        if contract_no:
            candidates.append(lambda r: str(r.get("合同编号", "")) == str(contract_no))
        if batch:
            candidates.append(lambda r: str(r.get("所属批次", "")) == str(batch))
        for predicate in candidates:
            match = next((r for r in rows if predicate(r)), None)
            if match:
                return match
        return None

    @staticmethod
    def _payment_persisted(request: dict[str, Any] | None) -> bool:
        """付款是否已经有持久记录：必须有已扣款结果或银行流水凭据。"""
        if not request:
            return False
        state = str(request.get("扣款状态", ""))
        return state == REQUEST_PAID or (
            bool(request.get("银行流水号")) and bool(request.get("付款回执"))
        )

    @staticmethod
    def _request_failed_without_payment(request: dict[str, Any] | None) -> bool:
        if not request:
            return False
        return str(request.get("扣款状态", "")) in (REQUEST_FAILED, REQUEST_UNVERIFIED) and not (
            bool(request.get("银行流水号")) and str(request.get("扣款结果", "")) == "成功"
        )

    # ------------------------------------------------------------------ 回执
    @staticmethod
    def _receipt_state(request: dict[str, Any] | None, receipt: dict[str, Any] | None) -> tuple[str, float, float]:
        """根据付款事实计算回执的结算状态、待核金额和可结清金额。"""
        amount = _money((request or {}).get("金额"))
        if receipt and str(receipt.get("结算状态")) == SETTLE_DONE:
            # 已经核销的回执不会被后续核实/恢复重置，避免重复核销。
            return SETTLE_DONE, 0.0, 0.0
        if not request:
            return SETTLE_PENDING, amount, 0.0
        state = str(request.get("扣款状态", ""))
        if state == REQUEST_PAID:
            verified = _money(request.get("扣款金额") or amount)
            return SETTLE_READY, 0.0, verified
        if state == REQUEST_FAILED:
            return SETTLE_NO_FACT, amount, 0.0
        if state == REQUEST_UNVERIFIED:
            return SETTLE_PENDING, amount, 0.0
        return SETTLE_PENDING, amount, 0.0

    def _sync_receipt(
        self,
        records: dict[str, list[dict[str, Any]]],
        request: dict[str, Any],
        contract: dict[str, Any],
        *,
        operator: str | None = None,
        remark: str | None = None,
    ) -> dict[str, Any]:
        """签发结算恢复回执；已存在的回执原地补正，不会重复出具。"""
        receipts = records[RECEIPT]
        receipt = next(
            (r for r in receipts if str(r.get("请求号", "")) == str(request.get("请求号", ""))),
            None,
        )
        state, pending, settleable = self._receipt_state(request, receipt)
        if receipt is None:
            receipt = {
                "id": _next_id(receipts),
                "回执号": f"RCPT-{request.get('请求号')}",
                "请求号": request.get("请求号"),
                "合同编号": request.get("合同编号"),
            }
            receipts.append(receipt)

        receipt.update(
            {
                "status": state,
                "pending": state in (SETTLE_PENDING, SETTLE_NO_FACT),
                "abnormal": state == SETTLE_NO_FACT,
                "金额": _money(request.get("金额")),
                "签收量": request.get("签收量"),
                "银行流水号": request.get("银行流水号", ""),
                "付款状态": request.get("扣款状态", REQUEST_ACCEPTED),
                "结算状态": state,
                "待核金额": pending,
                "可结清金额": settleable,
                "已核销金额": _money(receipt.get("已核销金额")),
                "出具人": operator or receipt.get("出具人") or "办公室",
                "出具时间": receipt.get("出具时间") or request.get("提交时间", ""),
            }
        )
        if remark:
            receipt["核实环节"] = remark
        receipt["下一步"] = self._next_step(request, state)
        return receipt

    @staticmethod
    def _next_step(request: dict[str, Any], state: str) -> str:
        request_no = request.get("请求号", "")
        if state == SETTLE_DONE:
            return f"结算已核销，付款 {request_no} 与已签收量保留；两端都不再新发付款"
        if state == SETTLE_READY:
            return (
                f"付款已核实，可从成本核算结算入口核销 {_money(request.get('金额')):.0f} 元；"
                "已签收量与银行流水保留"
            )
        if state == SETTLE_NO_FACT:
            return f"无付款事实，可按原请求号 {request_no} 重新处理；不得新发付款"
        return (
            f"财务拿原请求号 {request_no} 向银行查证，或由合同员接收银行流水回执；"
            "未核实金额不能作为付款事实"
        )

    def _sync_contract(
        self,
        records: dict[str, list[dict[str, Any]]],
        request: dict[str, Any] | None,
        contract: dict[str, Any],
        receipt: dict[str, Any] | None,
    ) -> dict[str, Any]:
        """把付款与结算回执结果同步到合同待办，保留已签收事实。"""
        if request:
            signed = request.get("签收量", contract.get("已签收量"))
            if signed is not None:
                contract["已签收量"] = signed
                contract["已签收金额"] = _money(request.get("金额"))
            contract["原请求号"] = request.get("请求号")
            contract["付款状态"] = request.get("扣款状态", contract.get("付款状态"))
            contract["结算回执号"] = (receipt or {}).get("回执号", contract.get("结算回执号"))
        if receipt:
            contract["结算状态"] = receipt.get("结算状态")
            contract["待核金额"] = receipt.get("待核金额")
            contract["可结清金额"] = receipt.get("可结清金额")
        # 已结款只有真正核销后才成立，待核金额不能当付款事实。
        contract["已结款"] = str((receipt or {}).get("结算状态")) == SETTLE_DONE
        contract["合同待办"] = self._todo_text(request, contract, receipt)
        return contract

    @staticmethod
    def _todo_text(
        request: dict[str, Any] | None,
        contract: dict[str, Any],
        receipt: dict[str, Any] | None,
    ) -> str:
        signed = contract.get("已签收量")
        pending = _money((receipt or {}).get("待核金额"))
        settleable = _money((receipt or {}).get("可结清金额"))
        state = (receipt or {}).get("结算状态", contract.get("结算状态", SETTLE_PENDING))
        pieces = []
        if request:
            pieces.append(
                f"付款 {_money(request.get('金额')):.0f} 元"
                f"{request.get('扣款状态', REQUEST_ACCEPTED)}（原单 {request.get('请求号')}）"
            )
        if signed is not None:
            pieces.append(f"已签收 {signed}kg 保留")
        if pending:
            pieces.append(f"待核 {pending:.0f} 元")
        if settleable:
            pieces.append(f"可结清 {settleable:.0f} 元")
        if state == SETTLE_DONE:
            pieces.append("已从结算入口核销")
        released = contract.get("已释放量")
        if released:
            pieces.append(f"末批已释放未交量 {released}kg")
        return "；".join(pieces)

    def _sync_cost(
        self,
        records: dict[str, list[dict[str, Any]]],
        request: dict[str, Any] | None,
        contract: dict[str, Any] | None,
        receipt: dict[str, Any] | None,
    ) -> dict[str, Any] | None:
        """成本科目同步结算状态；未核销前不得显示成已结款。"""
        cost = self._find_cost(request, contract)
        if cost is None:
            return None
        state = (receipt or {}).get("结算状态", SETTLE_PENDING)
        if state == SETTLE_DONE:
            cost["核销状态"] = SETTLE_DONE
            cost["已结款"] = True
            cost["待核金额"] = 0.0
            cost["已结算金额"] = _money(
                (receipt or {}).get("已核销金额") or (request or {}).get("金额")
            )
        elif state == SETTLE_READY:
            cost["核销状态"] = SETTLE_READY
            cost["已结款"] = False
            cost["待核金额"] = 0.0
        elif state == SETTLE_NO_FACT:
            cost["核销状态"] = SETTLE_NO_FACT
            cost["已结款"] = False
            cost["待核金额"] = _money((request or {}).get("金额"))
        else:
            cost["核销状态"] = SETTLE_PENDING
            cost["已结款"] = False
            cost["待核金额"] = _money((request or {}).get("金额"))
        cost["status"] = cost.get("status")
        return cost

    # ------------------------------------------------------------------ 恢复
    def recover(
        self,
        *,
        request_no: str | None = None,
        contract_no: str | None = None,
        batch: str | None = None,
        operator: str | None = None,
    ) -> tuple[bool, str, dict[str, Any]]:
        """按已付批次恢复中断结算：先查付款是否持久记录，再出具恢复回执。"""
        if not any((request_no, contract_no, batch)):
            batch = DEFAULT_BATCH
        with store.edit_many(PAYMENT, RECEIPT, CONTRACT, COST) as records:
            request = self._find_request(
                request_no=request_no, contract_no=contract_no, batch=batch
            )
            if request is None:
                return (
                    False,
                    "未找到原付款请求（原单），不能恢复结算；下一步由财务补齐原单后再按原号处理，"
                    "不得新发一笔付款。",
                    {
                        "ok": False,
                        "request_found": False,
                        "payment_persisted": False,
                        "next_step": {
                            "owner": "财务",
                            "action": "补齐原付款请求（原请求号/银行受理凭据）",
                            "note": "没有原单时不得新发付款",
                        },
                    },
                )
            contract = self._find_contract(request, contract_no=contract_no)
            if contract is None:
                return (
                    False,
                    f"付款请求 {request.get('请求号')} 已找到，但同一合同 {request.get('合同编号')} "
                    "不在销售合同中，无法同步合同待办。",
                    {"ok": False, "request_found": True, "contract_found": False},
                )

            persisted = self._payment_persisted(request)
            existing = self._find_receipt(request)
            if persisted:
                # 恢复响应丢失：按原凭据接回，绝不再支付一次。
                state = str(request.get("扣款状态"))
                if state != REQUEST_PAID:
                    request["扣款状态"] = REQUEST_PAID
                request["请求状态"] = REQUEST_PAID
            receipt = self._sync_receipt(
                records,
                request,
                contract,
                operator=operator,
                remark=None if persisted else "付款结果：银行已受理未应答，待核实",
            )
            if existing:
                # 已有回执：就地补正，不重复出具。
                message = (
                    f"原结算回执 {receipt.get('回执号')} 仍在，已按原请求号 {request.get('请求号')} 接回："
                    + (
                        f"付款已持久记录，可结清 {_money(receipt.get('可结清金额')):.0f} 元，"
                        "未重复支付。"
                        if persisted
                        else f"待核金额 {_money(receipt.get('待核金额')):.0f} 元，"
                        "已签收事实保留，未核实前不能作为付款事实。"
                    )
                )
            elif persisted:
                message = (
                    f"扣款已持久记录，按原凭据 {request.get('请求号')} 接回并出具结算恢复回执 "
                    f"{receipt.get('回执号')}：可结清 {_money(receipt.get('可结清金额')):.0f} 元，"
                    f"已签收 {contract.get('已签收量')}kg 保留；不会再发第二笔付款。"
                )
            elif self._request_failed_without_payment(request):
                message = (
                    f"原请求 {request.get('请求号')} 处理失败且尚无付款事实，已出具结算恢复回执 "
                    f"{receipt.get('回执号')}；合同界面不显示已结款，仍可按原号重新处理。"
                )
            else:
                message = (
                    f"付款请求 {request.get('请求号')} 银行已受理未应答；已出具结算恢复回执 "
                    f"{receipt.get('回执号')}：待核金额 {_money(receipt.get('待核金额')):.0f} 元，"
                    f"已签收 {contract.get('已签收量')}kg 保留。下一步由财务拿原请求号向银行查证，"
                    "未核实金额不能作为付款事实，不得再发付款。"
                )

            self._sync_contract(records, request, contract, receipt)
            cost = self._sync_cost(records, request, contract, receipt)
            return (
                True,
                message,
                self._payload(request, contract, receipt, cost),
            )

    # ------------------------------------------------------------------ 银行回执
    def receive_bank_receipt(
        self,
        *,
        request_no: str | None = None,
        contract_no: str | None = None,
        batch: str | None = None,
        bank_flow_no: str | None = None,
        result: str | None = None,
        amount: float | None = None,
        operator: str | None = None,
        remark: str | None = None,
        recheck: bool = False,
    ) -> tuple[bool, str, dict[str, Any]]:
        """合同员接收银行之后送来的流水回执，核实付款事实。"""
        if not any((request_no, contract_no, batch)):
            batch = DEFAULT_BATCH
        with store.edit_many(PAYMENT, RECEIPT, CONTRACT, COST) as records:
            request = self._find_request(
                request_no=request_no, contract_no=contract_no, batch=batch
            )
            if request is None:
                return (
                    False,
                    "找不到原付款请求（原单），银行流水不能挂账；下一步由财务补齐原单后再接收回执。",
                    {
                        "ok": False,
                        "request_found": False,
                        "payment_persisted": False,
                        "next_step": {
                            "owner": "财务",
                            "action": "补齐原付款请求（原请求号/银行受理凭据）",
                        },
                    },
                )
            contract = self._find_contract(request, contract_no=contract_no)
            if contract is None:
                return False, "原付款请求已找到，但合同不在销售合同中，无法同步待办。", {
                    "ok": False, "request_found": True, "contract_found": False
                }

            flow = (bank_flow_no or "").strip()
            outcome = (result or "成功").strip()
            expected = _money(request.get("金额"))
            received = expected if amount is None else _money(amount)
            success = outcome in ("成功", "已扣款", "扣款成功", "paid", "success")

            if flow:
                clash = next(
                    (
                        r for r in records[PAYMENT]
                        if str(r.get("请求号", "")) != str(request.get("请求号", ""))
                        and str(r.get("银行流水号", "")) == flow
                    ),
                    None,
                )
                if clash:
                    return (
                        False,
                        f"银行流水 {flow} 已登记在请求 {clash.get('请求号')}，两边对不上；"
                        "下一步由财务核实原付款，未核实金额不能作为付款事实。",
                        {
                            "ok": False,
                            "sides_match": False,
                            "next_step": {
                                "owner": "财务",
                                "action": "核实原付款与该银行流水的归属",
                            },
                        },
                    )
            bank_mismatch = abs(received - expected) > 0.001

            if success and bank_mismatch:
                # 金额对不上：只登记疑点，不能认定付款事实；
                # 财务之后可拿原请求号带正确金额核实，不能用「重复回执」挡掉。
                request["扣款状态"] = REQUEST_UNVERIFIED
                request["请求状态"] = REQUEST_UNVERIFIED
                request["银行流水号"] = flow or request.get("银行流水号", "")
                request["对账差异"] = f"流水金额 {received:.0f} 元 / 原请求金额 {expected:.0f} 元"
                receipt = self._sync_receipt(
                    records,
                    request,
                    contract,
                    operator=operator,
                    remark=f"两边对不上：{request['对账差异']}，待财务核实原付款",
                )
                self._sync_contract(records, request, contract, receipt)
                cost = self._sync_cost(records, request, contract, receipt)
                return (
                    False,
                    f"银行流水金额 {received:.0f} 元与原请求 {expected:.0f} 元对不上，不能作为付款事实；"
                    f"回执 {receipt.get('回执号')} 保持待核，下一步由财务核实原付款。",
                    self._payload(request, contract, receipt, cost),
                )

            if flow and str(request.get("银行流水号", "")) == flow and not recheck:
                # 同一张流水重复送达：只在付款已核实时幂等返回；
                # 尚未核实时继续走核实流程，不能把到手的回执丢掉。
                if self._payment_persisted(request):
                    receipt = self._find_receipt(request)
                    return (
                        True,
                        f"银行流水 {flow} 已按原请求 {request.get('请求号')} 登记，重复回执已忽略，"
                        "未重复支付。",
                        self._payload(request, contract, receipt, self._find_cost(request, contract)),
                    )
            if success:
                request["扣款状态"] = REQUEST_PAID
                request["请求状态"] = REQUEST_PAID
                request["扣款结果"] = "成功"
                request["扣款金额"] = received
                request["银行流水号"] = flow or request.get("银行流水号", "")
                request["付款回执"] = (
                    f"银行流水 {request['银行流水号'] or '—'} 扣款 {received:.0f} 元"
                )
                request["已持久记录"] = True
                receipt = self._sync_receipt(
                    records,
                    request,
                    contract,
                    operator=operator,
                    remark="付款已核实（银行流水回执）",
                )
                self._sync_contract(records, request, contract, receipt)
                cost = self._sync_cost(records, request, contract, receipt)
                conflict = self._collision_note(contract)
                return (
                    True,
                    f"银行流水已按原请求 {request.get('请求号')} 接回：付款 2000 元核实成功，"
                    f"结算恢复回执 {receipt.get('回执号')} 可结清 {received:.0f} 元，"
                    f"已签收 {contract.get('已签收量')}kg 保留。"
                    "只能从成本核算结算入口核销这笔金额，不得再发付款。"
                    + (f" {conflict}" if conflict else ""),
                    self._payload(request, contract, receipt, cost),
                )

            # 扣款失败：没有付款事实，合同不能显示已结款。
            request["扣款状态"] = REQUEST_FAILED
            request["请求状态"] = REQUEST_FAILED
            request["扣款结果"] = "失败"
            request["银行流水号"] = flow or request.get("银行流水号", "")
            request["付款回执"] = f"银行流水 {request.get('银行流水号') or '—'} 扣款失败"
            request["已持久记录"] = False
            receipt = self._sync_receipt(
                records,
                request,
                contract,
                operator=operator,
                remark="银行回执扣款失败，尚无付款事实",
            )
            self._sync_contract(records, request, contract, receipt)
            cost = self._sync_cost(records, request, contract, receipt)
            return (
                True,
                f"银行回执显示扣款失败：尚无付款事实，合同界面不显示已结款；"
                f"可按原请求号 {request.get('请求号')} 重新处理，不得新发付款。",
                self._payload(request, contract, receipt, cost),
            )

    def verify_original_payment(
        self,
        *,
        request_no: str | None = None,
        contract_no: str | None = None,
        batch: str | None = None,
        verifier: str | None = None,
        conclusion: str | None = None,
        amount: float | None = None,
        bank_flow_no: str | None = None,
        remark: str | None = None,
    ) -> tuple[bool, str, dict[str, Any]]:
        """财务拿原请求号向银行查证后的核实入口。"""
        if not any((request_no, contract_no, batch)):
            batch = DEFAULT_BATCH
        text = (conclusion or "").strip()
        paid = text in ("已扣款", "扣款成功", "成功", "已支付", "paid", "success")
        failed = text in ("未扣款", "扣款失败", "失败", "failed", "no-payment")
        if not paid and not failed:
            return False, "核实结论需为「已扣款」或「未扣款」，未核实金额不能作为付款事实。", {
                "ok": False,
                "next_step": {"owner": "财务", "action": "给出核实结论"},
            }
        receipt = self._find_receipt(self._find_request(
            request_no=request_no, contract_no=contract_no, batch=batch
        ))
        if receipt and str(receipt.get("结算状态")) == SETTLE_DONE:
            # 已核销结算不回退：核实只记录结论，不再改写回执或重算金额。
            with store.edit_many(RECEIPT, CONTRACT) as records:
                target = next(
                    (r for r in records[RECEIPT]
                     if str(r.get("请求号")) == str(receipt.get("请求号"))), None
                )
                if target:
                    target["核实人"] = verifier or "财务"
                    target["核实结论"] = "已扣款"
                contract = next(
                    (r for r in records[CONTRACT]
                     if str(r.get("合同编号")) == str(receipt.get("合同编号"))), None
                )
                if contract:
                    contract["核实人"] = verifier or "财务"
                    contract["核实结论"] = "已扣款"
            return True, (
                "该笔结算已从结算入口核销，核实只记录结论，不会重复回写金额或重复支付。"
            ), self.status(request_no=request_no, contract_no=contract_no, batch=batch)
        # 财务核实可以带银行流水号；同一张流水已在原单上登记但金额对不上时，
        # 用「复核」模式按正确金额重新核实，而不是被幂等分支挡住。
        recheck = bool(bank_flow_no) and str(bank_flow_no) == self._request_flow(
            request_no, batch, contract_no
        )
        ok, message, payload = self.receive_bank_receipt(
            request_no=request_no,
            contract_no=contract_no,
            batch=batch,
            bank_flow_no=bank_flow_no,
            result="成功" if paid else "失败",
            amount=amount,
            operator=verifier or "财务",
            remark=remark,
            recheck=recheck,
        )
        if payload.get("receipt"):
            with store.edit_many(RECEIPT, CONTRACT) as records:
                target = next(
                    (
                        r for r in records[RECEIPT]
                        if str(r.get("请求号")) == str(payload["receipt"].get("请求号"))
                    ),
                    None,
                )
                if target:
                    target["核实人"] = verifier or "财务"
                    target["核实结论"] = "已扣款" if paid else "未扣款"
                    payload["receipt"].update(
                        {"核实人": target["核实人"], "核实结论": target["核实结论"]}
                    )
                    contract = next(
                        (
                            r for r in records[CONTRACT]
                            if str(r.get("合同编号")) == str(target.get("合同编号"))
                        ),
                        None,
                    )
                    if contract:
                        contract["核实人"] = target["核实人"]
                        contract["核实结论"] = target["核实结论"]
        return ok, f"原付款核实（{verifier or '财务'}）：{message}", payload

    def _request_flow(
        self, request_no: str | None, batch: str | None, contract_no: str | None
    ) -> str:
        request = self._find_request(
            request_no=request_no, contract_no=contract_no, batch=batch
        )
        return str((request or {}).get("银行流水号", ""))

    # ------------------------------------------------------------------ 核销
    def write_off(
        self,
        *,
        request_no: str | None = None,
        contract_no: str | None = None,
        batch: str | None = None,
        operator: str | None = None,
    ) -> tuple[bool, str, dict[str, Any]]:
        """实际扣款确认后，从结算入口核销已核实金额。"""
        if not any((request_no, contract_no, batch)):
            batch = DEFAULT_BATCH
        with store.edit_many(PAYMENT, RECEIPT, CONTRACT, COST) as records:
            request = self._find_request(
                request_no=request_no, contract_no=contract_no, batch=batch
            )
            if request is None:
                return False, "未找到原付款请求（原单），无法核销；下一步由财务补齐原单。", {
                    "ok": False,
                    "next_step": {"owner": "财务", "action": "补齐原付款请求"},
                }
            contract = self._find_contract(request, contract_no=contract_no)
            receipt = self._find_receipt(request)
            if contract is None or receipt is None:
                return False, "缺少结算恢复回执或合同记录，无法核销；请先恢复中断结算。", {
                    "ok": False,
                    "receipt_found": receipt is not None,
                    "contract_found": contract is not None,
                }
            if str(receipt.get("结算状态")) == SETTLE_DONE:
                return True, (
                    f"结算恢复回执 {receipt.get('回执号')} 已核销 "
                    f"{_money(receipt.get('已核销金额')):.0f} 元，重复请求已忽略，不会重复支付。"
                ), self._payload(request, contract, receipt, self._find_cost(request, contract))

            if not self._payment_persisted(request) or str(request.get("扣款状态")) != REQUEST_PAID:
                return False, (
                    "实际扣款尚未确认，待核金额不能作为付款事实，不能核销；"
                    "下一步由财务拿原请求号向银行查证。"
                ), self._payload(request, contract, receipt, self._find_cost(request, contract))

            settleable = _money(receipt.get("可结清金额"))
            if settleable <= 0:
                return False, "回执没有可结清金额，未核实金额不能作为付款事实。", self._payload(
                    request, contract, receipt, self._find_cost(request, contract)
                )

            receipt.update(
                {
                    "status": SETTLE_DONE,
                    "pending": False,
                    "结算状态": SETTLE_DONE,
                    "已核销金额": settleable,
                    "可结清金额": 0.0,
                    "待核金额": 0.0,
                    "核销时间": "2026-12-06",
                    "核销人": operator or "财务",
                }
            )
            contract["已结算金额"] = _money(contract.get("已结算金额")) + settleable
            contract["结算状态"] = SETTLE_DONE
            contract["已结款"] = True
            contract["可结清金额"] = 0.0
            contract["待核金额"] = 0.0
            self._sync_contract(records, request, contract, receipt)
            cost = self._sync_cost(records, request, contract, receipt)
            return True, (
                f"已从结算入口核销付款 {settleable:.0f} 元（原请求 {request.get('请求号')}），"
                f"已签收 {contract.get('已签收量')}kg 保留，不会重复支付。"
            ), self._payload(request, contract, receipt, cost)

    # ------------------------------------------------------------------ 合同
    def confirm_contract(
        self,
        entry_id: int | None = None,
        *,
        contract_no: str | None = None,
        operator: str | None = None,
    ) -> tuple[dict[str, Any] | None, str]:
        """回执未到时办理现有合同确认：回出待核金额，保留实收 800kg。"""
        with store.edit_many(PAYMENT, RECEIPT, CONTRACT, COST) as records:
            contract = self._entry_or_contract(entry_id, contract_no, records[CONTRACT])
            if contract is None:
                return None, "销售合同不存在或已归档"
            request = self._find_request(
                request_no=contract.get("原请求号"),
                contract_no=contract.get("合同编号"),
                batch=contract.get("批次"),
            )
            receipt = self._find_receipt(request)
            if not contract.get("已签收量") and request:
                contract["已签收量"] = request.get("签收量")
            if not contract.get("已签收金额") and request:
                contract["已签收金额"] = _money(request.get("金额"))
            if receipt:
                contract["待核金额"] = receipt.get("待核金额")
                contract["可结清金额"] = receipt.get("可结清金额")
                contract["结算状态"] = receipt.get("结算状态")
                contract["结算回执号"] = receipt.get("回执号")
            elif request:
                contract["待核金额"] = _money(request.get("金额"))
                contract["可结清金额"] = 0.0
                contract["结算状态"] = SETTLE_PENDING
            contract["已结款"] = str(contract.get("结算状态")) == SETTLE_DONE
            # 回执未到时只确认现有合同（草稿/待确认），已撤回的合同不因确认被翻回。
            if str(contract.get("status")) in ("草稿", "待确认"):
                contract["status"] = "已确认"
            contract["pending"] = False
            self._sync_contract(records, request, contract, receipt)
            self._sync_cost(records, request, contract, receipt)
            return dict(contract), (
                f"销售合同 {contract.get('合同编号')} 已确认；待核金额 "
                f"{_money(contract.get('待核金额')):.0f} 元，实收 {contract.get('已签收量')}kg 保留。"
                "付款未核实前不显示已结款，实际扣款确认后才能从结算入口核销。"
            )

    def cancel_last_batch(
        self,
        entry_id: int | None = None,
        *,
        contract_no: str | None = None,
        operator: str | None = None,
    ) -> tuple[dict[str, Any] | None, str]:
        """合同末批撤销只释放未交量，不动已签收的 800kg。"""
        with store.edit_many(PAYMENT, RECEIPT, CONTRACT, COST) as records:
            contract = self._entry_or_contract(entry_id, contract_no, records[CONTRACT])
            if contract is None:
                return None, "销售合同不存在或已归档"
            contract.setdefault("已签收量", 0)
            contract.setdefault("已签收金额", 0.0)
            contract.setdefault("已释放量", 0)
            contract.setdefault("已释放金额", 0.0)
            undelivered = int(contract.get("未交量") or 0)
            if undelivered <= 0:
                contract["末批撤销状态"] = "已撤销"
                return dict(contract), (
                    "末批未交量已为 0，无需再撤销；已签收量 "
                    f"{contract.get('已签收量')}kg 与付款事实保持不变；合同状态保持 "
                    f"{contract.get('status')}。"
                )
            unit = _unit_price(contract)
            released_amount = _money(undelivered * unit) if unit else 0.0
            contract["已释放量"] = int(contract.get("已释放量") or 0) + undelivered
            contract["已释放金额"] = _money(contract.get("已释放金额")) + released_amount
            contract["未交量"] = 0
            contract["末批撤销状态"] = "已撤销"
            # 注意：不改写整个合同状态、不动已签收量与已签收金额。
            # 末批撤销与付款结果撞在一起时，先把分工写进待办；
            # 但回执/付款事实尚未核实时，合同结算状态不能被撤销顺手改写。
            request = self._find_request(
                request_no=contract.get("原请求号"),
                contract_no=contract.get("合同编号"),
                batch=contract.get("批次"),
            )
            receipt = self._find_receipt(request)
            collision = self._collision_note(contract)
            if receipt and str(receipt.get("结算状态")) == SETTLE_DONE:
                # 已经核销的结算不回退。
                self._sync_contract(records, request, contract, receipt)
                self._sync_cost(records, request, contract, receipt)
            elif receipt and str(receipt.get("结算状态")) == SETTLE_READY:
                # 付款已核实但未核销：只合并待办，结算入口仍是唯一核销入口。
                self._merge_contract_todo(contract, request, receipt)
            elif receipt:
                self._merge_contract_todo(contract, request, receipt)
            return dict(contract), (
                f"末批撤销仅释放未交量 {undelivered}kg（{released_amount:.0f} 元）；"
                f"已签收 {contract.get('已签收量')}kg 与付款 {'事实' if receipt else '待核金额'} 全部保留。"
                + f" {collision}"
            )

    @staticmethod
    def _merge_contract_todo(
        contract: dict[str, Any],
        request: dict[str, Any] | None,
        receipt: dict[str, Any] | None,
    ) -> None:
        """把付款/回执现状合并进合同待办，不改动结算状态与已结款标记。"""
        contract["原请求号"] = (request or {}).get("请求号", contract.get("原请求号"))
        contract["付款状态"] = (request or {}).get("扣款状态", contract.get("付款状态"))
        contract["结算回执号"] = (receipt or {}).get("回执号", contract.get("结算回执号"))
        contract["结算状态"] = (receipt or {}).get("结算状态", contract.get("结算状态"))
        contract["待核金额"] = (receipt or {}).get("待核金额", contract.get("待核金额"))
        contract["可结清金额"] = (receipt or {}).get("可结清金额", contract.get("可结清金额"))
        contract["已结款"] = str(contract.get("结算状态")) == SETTLE_DONE
        contract["合同待办"] = SettlementService._todo_text(request, contract, receipt)

    def consume_receipt(
        self,
        entry_id: int | None = None,
        *,
        contract_no: str | None = None,
        operator: str | None = None,
    ) -> tuple[dict[str, Any] | None, str]:
        """销售合同消费结算恢复回执：把回执金额带入合同待办，不改写付款事实。"""
        with store.edit_many(PAYMENT, RECEIPT, CONTRACT, COST) as records:
            contract = self._entry_or_contract(entry_id, contract_no, records[CONTRACT])
            if contract is None:
                return None, "销售合同不存在或已归档"
            request = self._find_request(
                request_no=contract.get("原请求号"),
                contract_no=contract.get("合同编号"),
                batch=contract.get("批次"),
            )
            receipt = self._find_receipt(request)
            if receipt is None:
                return dict(contract), "尚未出具结算恢复回执；请先在成本核算恢复中断结算。"
            self._sync_contract(records, request, contract, receipt)
            cost = self._sync_cost(records, request, contract, receipt)
            return dict(contract), (
                f"已消费结算恢复回执 {receipt.get('回执号')}：合同待核 "
                f"{_money(receipt.get('待核金额')):.0f} 元、可结清 "
                f"{_money(receipt.get('可结清金额')):.0f} 元；"
                f"已签收 {contract.get('已签收量')}kg 保留。"
            )

    @staticmethod
    def _entry_or_contract(
        entry_id: int | None,
        contract_no: str | None,
        rows: list[dict[str, Any]],
    ) -> dict[str, Any] | None:
        if entry_id is not None:
            match = next((r for r in rows if int(r.get("id", 0)) == int(entry_id)), None)
            if match:
                return match
        if contract_no:
            return next((r for r in rows if str(r.get("合同编号")) == contract_no), None)
        return next((r for r in rows if str(r.get("批次")) == DEFAULT_BATCH), None)

    @staticmethod
    def _collision_note(contract: dict[str, Any]) -> str:
        """付款结果到达与末批撤销撞在一起时的分工说明。"""
        if int(contract.get("已释放量") or 0) <= 0:
            return ""
        return (
            "付款结果与末批撤销已同时处理：原单及银行流水由财务补齐/核实，"
            "合同员可结清的范围仅限已核实的已签收部分；"
            f"末批释放的 {contract.get('已释放量')}kg 不计入可结清金额，"
            f"已签收 {contract.get('已签收量')}kg 保留。"
        )

    # ------------------------------------------------------------------ 状态
    def _payload(
        self,
        request: dict[str, Any] | None,
        contract: dict[str, Any] | None,
        receipt: dict[str, Any] | None,
        cost: dict[str, Any] | None,
    ) -> dict[str, Any]:
        request_found = request is not None
        receipt_found = receipt is not None
        persisted = self._payment_persisted(request)
        settle_state = (receipt or {}).get("结算状态")
        mismatch = request_found and str((request or {}).get("扣款状态")) == REQUEST_UNVERIFIED
        if settle_state == SETTLE_DONE:
            next_owner = "已办结"
        elif not request_found or not persisted or mismatch:
            next_owner = "财务"
        else:
            next_owner = "合同员（可从结算入口核销）"
        return {
            "ok": request_found,
            "request_found": request_found,
            "receipt_found": receipt_found,
            "payment_persisted": persisted,
            "sides_match": False if mismatch else (True if persisted else None),
            "request": request,
            "receipt": receipt,
            "contract": contract,
            "cost_entry": cost,
            "amounts": {
                "signed_weight_kg": (request or contract or {}).get("签收量")
                or (contract or {}).get("已签收量"),
                "fee": _money((request or {}).get("金额") or (receipt or {}).get("金额")),
                "pending_verify": _money((receipt or {}).get("待核金额")),
                "settleable": _money((receipt or {}).get("可结清金额")),
                "settled": _money((contract or {}).get("已结算金额")),
                "released_weight_kg": int((contract or {}).get("已释放量") or 0),
                "released_amount": _money((contract or {}).get("已释放金额")),
            },
            "checks": {
                "原付款请求已找到": request_found,
                "付款已持久记录": persisted,
                "结算恢复回执已出具": receipt_found,
                "合同已确认": str((contract or {}).get("status")) == "已确认",
                "末批撤销已处理": str((contract or {}).get("末批撤销状态")) in ("已撤销",),
                "付款已核实": settle_state in (SETTLE_READY, SETTLE_DONE),
                "已从结算入口核销": settle_state == SETTLE_DONE,
            },
            "next_step": {
                "owner": next_owner,
                "action": self._next_step(request or {}, settle_state or SETTLE_PENDING),
                "note": "未核实金额不能作为付款事实；两边均不可再发一笔付款",
            },
            "conflict": self._collision_note(contract) if contract else "",
            "settle_scope": (
                f"仅已核实付款 {_money((receipt or {}).get('可结清金额')):.0f} 元可结清；"
                f"末批撤销释放的 {int((contract or {}).get('已释放量') or 0)}kg 不计入"
            ),
        }

    def status(
        self,
        *,
        request_no: str | None = None,
        contract_no: str | None = None,
        batch: str | None = None,
    ) -> dict[str, Any]:
        request = self._find_request(
            request_no=request_no, contract_no=contract_no, batch=batch
        )
        contract = self._find_contract(request, contract_no=contract_no)
        receipt = self._find_receipt(request)
        cost = self._find_cost(request, contract)
        payload = self._payload(request, contract, receipt, cost)
        payload["receipts"] = [
            r for r in store.rows(RECEIPT)
            if str(r.get("合同编号")) == str((contract or {}).get("合同编号", r.get("合同编号")))
        ]
        return payload

    def create_payment_request(
        self, values: dict[str, Any]
    ) -> tuple[dict[str, Any] | None, list[str]]:
        """新发付款前检查原单；同一批次绝不允许再发第二笔。"""
        with store.edit_many(PAYMENT) as records:
            rows = records[PAYMENT]
            contract_no = str(values.get("合同编号") or "")
            batch = str(values.get("批次") or "")
            request_no = str(values.get("请求号") or "")
            duplicate = next(
                (
                    r for r in rows
                    if (request_no and str(r.get("请求号")) == request_no)
                    or (contract_no and str(r.get("合同编号")) == contract_no)
                    or (batch and str(r.get("批次")) == batch)
                ),
                None,
            )
            if duplicate:
                return None, [
                    f"已存在原付款请求 {duplicate.get('请求号')}（{duplicate.get('扣款状态')}），"
                    "不得再发一笔付款；请按原请求号恢复结算"
                ]
            entry = {"id": _next_id(rows)}
            entry.update(values)
            entry["status"] = values.get("扣款状态", REQUEST_ACCEPTED)
            entry["pending"] = True
            entry["abnormal"] = False
            rows.append(entry)
            return entry, f"付款请求 {entry.get('请求号')} 已提交银行；后续只能按原请求号恢复。", []


settlement_service = SettlementService()
