"""S17 销售结算恢复链路测试：断线恢复、回执、付款核实、末批撤销与核销。"""
from __future__ import annotations

import copy
import os
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

CONTRACT_NO = "SALE-S17-20261201"
BATCH = "S17"
REQUEST_NO = "PAY-S17-001"


class SettlementRecoveryTests(unittest.TestCase):
    """整个模块共用干净库，每个用例前把各模块恢复到示例数据。"""

    @classmethod
    def setUpClass(cls):
        cls.tempdir = tempfile.TemporaryDirectory()
        db_path = str(Path(cls.tempdir.name) / "workbench.sqlite3")
        os.environ["WORKBENCH_DB"] = db_path
        from app.main import app
        from app.seed import SEED_ROWS
        from app.store import store
        store.use_path(db_path)
        cls.store = store
        cls.seed = SEED_ROWS
        cls.client = TestClient(app)

    @classmethod
    def tearDownClass(cls):
        cls.tempdir.cleanup()

    def setUp(self):
        for module, rows in self.seed.items():
            with self.store.edit(module) as current:
                current.clear()
                current.extend(copy.deepcopy(rows))

    # -------------------------------------------------------------- 工具
    def status(self, **params):
        response = self.client.get(
            "/api/settlement/status", params=params or {"batch": BATCH}
        )
        self.assertEqual(response.status_code, 200)
        return response.json()

    def contract(self):
        return self.client.get("/api/sale_contract/6").json()

    def assert_signed_kept(self, contract):
        self.assertEqual(contract["已签收量"], 800, "已签收 800kg 不能被抹掉")
        self.assertEqual(contract["已签收金额"], 2000.0)

    # -------------------------------------------------------------- 恢复
    def test_recovery_without_payment_fact_keeps_amount_pending(self):
        """银行已受理未应答：回执待核 2000，已签收 800kg 保留，不得当作已结款。"""
        result = self.client.post(
            "/api/settlement/recover", json={"batch": BATCH, "operator": "办公室"}
        ).json()
        self.assertTrue(result["ok"])
        self.assertFalse(result["payment_persisted"])
        self.assertEqual(result["amounts"]["signed_weight_kg"], 800)
        self.assertEqual(result["amounts"]["pending_verify"], 2000.0)
        self.assertEqual(result["amounts"]["settleable"], 0.0)
        self.assertEqual(result["receipt"]["结算状态"], "待核")
        self.assertEqual(result["receipt"]["待核金额"], 2000.0)
        contract = self.contract()
        self.assert_signed_kept(contract)
        self.assertFalse(contract["已结款"], "待核费用不能显示成已结款")

    def test_recover_is_idempotent_and_does_not_issue_second_receipt(self):
        first = self.client.post("/api/settlement/recover", json={"batch": BATCH}).json()
        second = self.client.post("/api/settlement/recover", json={"batch": BATCH}).json()
        receipts = self.client.get("/api/_settlement_receipt").json()["items"]
        self.assertEqual(len(receipts), 1, "恢复只能出具一份回执")
        self.assertEqual(first["receipt"]["回执号"], second["receipt"]["回执号"])
        self.assertEqual(second["amounts"]["pending_verify"], 2000.0)

    def test_lost_response_after_paid_reconnects_without_second_payment(self):
        """已扣款已持久记录但恢复响应丢失：按原凭据接回，不再支付一次。"""
        with self.store.edit("_payment_request") as rows:
            rows[0].update({
                "扣款状态": "已扣款", "请求状态": "已扣款", "扣款结果": "成功",
                "扣款金额": 2000.0, "银行流水号": "BANK-S17-L01",
                "付款回执": "银行流水 BANK-S17-L01 扣款 2000 元", "已持久记录": True,
            })
        with self.store.edit("_settlement_receipt") as rows:
            rows.clear()
        result = self.client.post("/api/settlement/recover", json={"batch": BATCH}).json()
        self.assertTrue(result["ok"])
        self.assertTrue(result["payment_persisted"])
        self.assertEqual(result["amounts"]["settleable"], 2000.0)
        self.assertEqual(len(self.client.get("/api/_settlement_receipt").json()["items"]), 1)
        again = self.client.post("/api/settlement/recover", json={"batch": BATCH}).json()
        self.assertEqual(again["amounts"]["settleable"], 2000.0)
        self.assertEqual(again["request"]["银行流水号"], "BANK-S17-L01")
        self.assertEqual(len(self.client.get("/api/_payment_request").json()["items"]), 1)

    def test_missing_original_request_tells_finance_to_supply_it(self):
        with self.store.edit("_payment_request") as rows:
            rows.clear()
        result = self.client.post("/api/settlement/recover", json={"batch": BATCH}).json()
        self.assertFalse(result["ok"])
        self.assertFalse(result["request_found"])
        self.assertIn("财务", result["next_step"]["owner"])
        self.assertIn("不得新发", result["message"])

    def test_request_found_but_contract_missing_blocks_recovery(self):
        with self.store.edit("sale_contract") as rows:
            rows[:] = [r for r in rows if r["合同编号"] != CONTRACT_NO]
        result = self.client.post("/api/settlement/recover", json={"batch": BATCH}).json()
        self.assertFalse(result["ok"])
        self.assertTrue(result["request_found"])
        self.assertFalse(result["contract_found"] if "contract_found" in result else False)

    # -------------------------------------------------------------- 合同确认
    def test_contract_confirmation_without_receipt_returns_pending_amount(self):
        result = self.client.post(
            "/api/sale_contract/6/actions", json={"action": "提交销售合同"}
        ).json()
        self.assertTrue(result["ok"])
        contract = result["entry"]
        self.assertEqual(contract["status"], "已确认")
        self.assertEqual(contract["已签收量"], 800, "实收 800kg 必须保留")
        self.assertEqual(contract["待核金额"], 2000.0, "合同确认要回出待核金额")
        self.assertEqual(contract["可结清金额"], 0.0)
        self.assertFalse(contract["已结款"])
        self.assert_signed_kept(self.contract())

    def test_no_write_off_before_payment_verified(self):
        result = self.client.post("/api/settlement/write-off", json={"batch": BATCH}).json()
        self.assertFalse(result["ok"], "未核实金额不能核销")
        self.assertEqual(result["amounts"]["settled"], 0.0)
        self.assertFalse(self.contract()["已结款"])

    def test_failed_without_payment_keeps_cost_as_not_settled(self):
        """处理失败且尚无付款事实：成本界面不能显示已结款，仍可按原号处理。"""
        self.client.post("/api/settlement/bank-receipt", json={
            "batch": BATCH, "bank_flow_no": "BANK-S17-F01", "result": "失败", "amount": 2000,
        })
        contract = self.contract()
        self.assertFalse(contract["已结款"])
        self.assertEqual(contract["已签收量"], 800)
        cost = self.client.get("/api/cost_calc/6").json()
        self.assertFalse(cost["已结款"])
        self.assertEqual(cost["核销状态"], "无付款事实")
        retried = self.client.post("/api/settlement/bank-receipt", json={
            "batch": BATCH, "bank_flow_no": "BANK-S17-R02", "result": "成功", "amount": 2000,
        }).json()
        self.assertTrue(retried["ok"])
        self.assertTrue(retried["payment_persisted"])

    # -------------------------------------------------------------- 银行回执
    def test_bank_receipt_makes_amount_settleable_and_writes_back_to_todo(self):
        result = self.client.post("/api/settlement/bank-receipt", json={
            "batch": BATCH, "bank_flow_no": "BANK-S17-8801", "result": "成功",
            "amount": 2000, "operator": "合同员",
        }).json()
        self.assertTrue(result["ok"])
        self.assertTrue(result["payment_persisted"])
        self.assertTrue(result["sides_match"])
        self.assertEqual(result["amounts"]["settleable"], 2000.0)
        self.assertEqual(result["amounts"]["pending_verify"], 0.0)
        contract = self.contract()
        self.assert_signed_kept(contract)
        self.assertEqual(contract["原请求号"], REQUEST_NO)
        self.assertEqual(contract["付款状态"], "已扣款")
        self.assertIn("已扣款", contract["合同待办"])
        self.assertIn("800kg", contract["合同待办"])
        self.assertFalse(contract["已结款"], "只有核销后才算已结款")
        cost = self.client.get("/api/cost_calc/6").json()
        self.assertFalse(cost["已结款"])
        self.assertEqual(cost["核销状态"], "可结清")

    def test_duplicate_bank_receipt_is_ignored(self):
        for _ in range(2):
            self.client.post("/api/settlement/bank-receipt", json={
                "batch": BATCH, "bank_flow_no": "BANK-S17-8801", "result": "成功", "amount": 2000,
            })
        receipt = self.client.get("/api/_settlement_receipt").json()["items"][0]
        self.assertEqual(receipt["结算状态"], "可结清")
        self.assertEqual(receipt["已核销金额"], 0.0)

    def test_amount_mismatch_requires_finance_verification(self):
        result = self.client.post("/api/settlement/bank-receipt", json={
            "batch": BATCH, "bank_flow_no": "BANK-S17-8802", "result": "成功", "amount": 1500,
        }).json()
        self.assertFalse(result["ok"])
        self.assertFalse(result["sides_match"])
        self.assertEqual(result["amounts"]["settleable"], 0.0)
        self.assertIn("财务", result["next_step"]["owner"])
        verified = self.client.post("/api/settlement/verify", json={
            "batch": BATCH, "verifier": "财务", "conclusion": "已扣款",
            "amount": 2000, "bank_flow_no": "BANK-S17-8802",
        }).json()
        self.assertTrue(verified["ok"])
        self.assertEqual(verified["amounts"]["settleable"], 2000.0)
        self.assertEqual(verified["receipt"]["核实人"], "财务")

    # -------------------------------------------------------------- 核销
    def test_write_off_once_and_syncs_cost_and_contract(self):
        self.client.post("/api/settlement/bank-receipt", json={
            "batch": BATCH, "bank_flow_no": "BANK-S17-8901", "result": "成功", "amount": 2000,
        })
        first = self.client.post("/api/settlement/write-off", json={"batch": BATCH}).json()
        self.assertTrue(first["ok"])
        self.assertEqual(first["amounts"]["settled"], 2000.0)
        contract = self.contract()
        self.assert_signed_kept(contract)
        self.assertEqual(contract["已结算金额"], 2000.0)
        self.assertTrue(contract["已结款"])
        cost = self.client.get("/api/cost_calc/6").json()
        self.assertTrue(cost["已结款"])
        self.assertEqual(cost["核销状态"], "已核销")
        second = self.client.post("/api/settlement/write-off", json={"batch": BATCH}).json()
        self.assertEqual(second["amounts"]["settled"], 2000.0)
        self.assertEqual(self.contract()["已结算金额"], 2000.0)

    def test_second_payment_request_is_rejected(self):
        result = self.client.post("/api/_payment_request", json={"values": {
            "请求号": "PAY-S17-002", "合同编号": CONTRACT_NO, "批次": BATCH,
            "签收量": 800, "金额": 2000,
        }}).json()
        self.assertFalse(result["ok"])
        self.assertIn(REQUEST_NO, result["message"])
        payments = self.client.get("/api/_payment_request").json()["items"]
        self.assertEqual(len(payments), 1, "同一批次不能再发一笔付款")

    # -------------------------------------------------------------- 末批撤销
    def test_last_batch_cancel_only_releases_undelivered_weight(self):
        self.client.post("/api/settlement/recover", json={"batch": BATCH})
        self.client.post("/api/sale_contract/6/actions", json={"action": "提交销售合同"})
        result = self.client.post(
            "/api/sale_contract/6/actions", json={"action": "撤销末批"}
        ).json()
        self.assertTrue(result["ok"])
        contract = self.contract()
        self.assert_signed_kept(contract)
        self.assertEqual(contract["未交量"], 0)
        self.assertEqual(contract["已释放量"], 200)
        self.assertEqual(contract["status"], "已确认", "撤销末批不应把合同状态当整单撤回")
        self.assertEqual(len(self.client.get("/api/_payment_request").json()["items"]), 1)

    def test_legacy_withdraw_on_signed_contract_only_releases_undelivered(self):
        with self.store.edit("sale_contract") as rows:
            rows[5]["status"] = "已确认"
        result = self.client.post(
            "/api/sale_contract/6/actions", json={"action": "撤回记录"}
        ).json()
        self.assertTrue(result["ok"])
        contract = self.contract()
        self.assert_signed_kept(contract)
        self.assertEqual(contract["status"], "已确认")
        self.assertEqual(contract["已释放量"], 200)
        self.assertEqual(contract["未交量"], 0)

    def test_payment_arriving_with_last_batch_cancel_states_who_finishes_what(self):
        """付款结果到达与末批撤销撞在一起：页面明确补齐原单与可结清范围。"""
        self.client.post("/api/settlement/contract/6/cancel-last-batch")
        result = self.client.post("/api/settlement/bank-receipt", json={
            "batch": BATCH, "bank_flow_no": "BANK-S17-C01", "result": "成功", "amount": 2000,
        }).json()
        self.assertTrue(result["ok"])
        self.assertIn("财务", result["conflict"])
        self.assertIn("合同员", result["conflict"])
        self.assertIn("200kg", result["conflict"])
        self.assertEqual(result["amounts"]["settleable"], 2000.0, "可结清只限已核实的已签收部分")
        self.assertEqual(result["amounts"]["released_weight_kg"], 200)
        contract = self.contract()
        self.assert_signed_kept(contract)
        self.assertFalse(contract["已结款"], "付款已核实但未核销前不算已结款")
        second = self.client.post("/api/settlement/contract/6/consume-receipt").json()
        self.assertTrue(second["ok"])
        contract = self.contract()
        self.assertEqual(contract["可结清金额"], 2000.0)
        self.assert_signed_kept(contract)

    def test_consume_receipt_does_not_change_payment_fact(self):
        self.client.post("/api/settlement/recover", json={"batch": BATCH})
        consumed = self.client.post("/api/settlement/contract/6/consume-receipt").json()
        self.assertTrue(consumed["ok"])
        self.assertIn("RCPT-S17-001", consumed["message"])
        contract = self.contract()
        self.assertEqual(contract["待核金额"], 2000.0)
        self.assertEqual(contract["可结清金额"], 0.0)
        self.assertFalse(contract["已结款"])
        self.assert_signed_kept(contract)


if __name__ == "__main__":
    unittest.main()
