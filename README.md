# 海洋牧场监测管理平台

养殖企业登记养殖区、记录水质检测与投喂数据，追踪鱼苗投放到收获的全周期。

界面使用 Vue 3 + Vite + TypeScript，服务使用 FastAPI（Python）。
两边各自独立启动，前端 dev server 已关掉自动打开页面，启动后按终端打印的地址手工打开。

## 目录结构

```text
.
├── frontend/                 Vue 3 + Vite + TypeScript 前端
│   ├── src/views/WorkbenchView.vue|tsx  全部模块共享工作台
│   ├── src/data/modules.ts              18个业务模块配置
│   ├── src/api/              统一请求封装
│   └── vite.config.ts        dev server 配置（open: false）
├── backend/                  FastAPI（Python） 后端
│   ├── app/routers/resource.py  通用查询/导出/登记/动作接口
│   ├── app/services/<key>.py    每个模块独立领域逻辑
│   ├── app/services/base.py     共享服务骨架
│   └── app/store.py          内存数据仓库与示例数据
├── .gitignore
└── docker-compose.yml
```

## 启动

### 后端

```bash
cd backend
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
./run.sh
```

健康检查：`curl http://127.0.0.1:8000/api/health`

### 前端

```bash
cd frontend
npm ci
npm run dev
```

前端默认监听 `http://127.0.0.1:5173/`，dev server 不会自动打开浏览器，
需要自己访问。`/api` 由 vite 代理到后端 `http://127.0.0.1:8000`。

## 业务模块

| 模块 | 目录 | 业务对象 | 主要字段 |
| --- | --- | --- | --- |
| 养殖区登记 | `aquafarm` | 养殖区 | 海域编号、养殖品种、投放密度 |
| 水质检测 | `water_test` | 水质记录 | 监测点位、pH值、溶解氧 |
| 投喂记录 | `feed_log` | 投喂批次 | 饲料类型、投喂量、投喂时间 |
| 鱼苗投放 | `fry_batch` | 鱼苗批次 | 鱼苗品种、投放数量、来源苗场 |
| 收获批次 | `harvest` | 收获批次 | 收获日期、养殖区、出塘规格 |
| 设备维护 | `equip_maint` | 养殖设备 | 设备名称、安装位置、型号 |
| 疫病防治 | `disease_ctrl` | 防治记录 | 养殖区、病症描述、用药名称 |
| 环境观测 | `env_observe` | 环境数据 | 观测日期、气温、海风等级 |
| 人员排班 | `schedule` | 值班记录 | 值班日期、值班人员、负责区域 |
| 销售合同 | `sale_contract` | 销售合同 | 合同编号、收购商、品种 |
| 船只调度 | `ship_schedule` | 作业船只 | 船名、船号、作业类型 |
| 环境评估 | `env_assess` | 评估报告 | 评估日期、评估区域、评估指标 |
| 溯源链 | `trace_link` | 溯源码 | 产品批次、溯源码、养殖区 |
| 巡塘记录 | `patrol` | 巡塘日志 | 巡塘日期、巡塘区域、异常现象 |
| 饲料采购 | `feed_purchase` | 采购记录 | 采购日期、供应商、饲料类型 |
| 质量检测 | `quality` | 质检报告 | 检测日期、检测批次、检测项目 |
| 证照管理 | `certificate` | 资质证照 | 证照名称、发证机关、有效期 |
| 亲本管理 | `parent_fish` | 亲本档案 | 亲本编号、品种、来源 |
| 成本核算 | `cost_calc` | 成本科目 | 科目名称、费用类型、金额 |
| 合规检查 | `audit_check` | 检查记录 | 检查日期、检查部门、检查内容 |

## 约定

- 全部模块共享`frontend/src/views/WorkbenchView.vue|tsx`和一套资源路由。
- 各模块的校验和状态流转位于对应的服务文件中。
- 列表接口统一返回 `{ items, total, page, size }`，动作接口统一返回 `{ ok, message }`。
- 状态流转只允许在 `app/services` 里改，路由层不做业务判断。

## 销售结算恢复（S17）

S17 已签收 800kg、费用 2000 元，付款请求已交银行但扣款结果未返回。
成本核算和销售合同页面都带同一块「结算恢复」面板，链路如下：

| 环节 | 入口 | 说明 |
| --- | --- | --- |
| 恢复中断结算 | `成本核算` 行内「恢复中断结算」/ `POST /api/settlement/recover` | 先查付款是否已持久记录；找原单后出具结算恢复回执（幂等，只出一份） |
| 合同确认（回执未到） | `销售合同` 行内「提交销售合同」 | 回出待核金额，保留实收 800kg，不显示已结款 |
| 合同消费结算恢复回执 | `销售合同` 行内「消费结算恢复回执」 | 把回执的待核/可结清金额同步到合同待办 |
| 接收银行流水回执 | `成本核算` 行内 / `POST /api/settlement/bank-receipt` | 合同员接收银行之后送来的流水；金额对不上则保持待核 |
| 核实原付款 | `成本核算` 行内 / `POST /api/settlement/verify` | 财务拿原请求号向银行查证，未核实金额不能作为付款事实 |
| 核销结算金额 | `成本核算` 行内 / `POST /api/settlement/write-off` | 实际扣款确认后从同一入口核销；重复请求不再记账 |
| 末批撤销 | `销售合同` 行内「撤销末批」 | 只释放未交量 200kg，已签收 800kg 与付款事实保留 |

内部分账存在 `_payment_request`（付款请求）和 `_settlement_receipt`（结算恢复回执）
两个模块里，只在结算面板展示，不进运营概览；同一批次新发付款会被拒绝。
状态查询：`GET /api/settlement/status?batch=S17`，返回各环节是否已办成、待核/可结清金额及下一步责任人。
