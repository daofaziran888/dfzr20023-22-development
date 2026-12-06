<template>
  <section class="settlement-panel" data-testid="settlement-panel">
    <header class="settlement-head">
      <div>
        <h3>{{ title }}</h3>
        <p class="settlement-desc">{{ desc }}</p>
      </div>
      <div class="page-actions">
        <button class="btn" data-testid="settlement-refresh" type="button" @click="reload">
          刷新结算现状
        </button>
      </div>
    </header>

    <p v-if="errorMessage" class="error-text" data-testid="settlement-error">{{ errorMessage }}</p>

    <p v-if="!state.ok && !state.request_found" class="settlement-empty">
      还没有可接回的付款原单。下一步由财务补齐原请求号或银行受理凭据，不得新发付款。
    </p>

    <div class="stat-row settlement-stats">
      <article class="stat-card">
        <span class="stat-label">已签收量</span>
        <strong class="stat-value">{{ state.amounts?.signed_weight_kg ?? '—' }} kg</strong>
      </article>
      <article class="stat-card">
        <span class="stat-label">费用 / 付款</span>
        <strong class="stat-value">{{ money(state.amounts?.fee) }} 元</strong>
      </article>
      <article class="stat-card">
        <span class="stat-label">待核金额</span>
        <strong class="stat-value" data-testid="settlement-pending">{{ money(state.amounts?.pending_verify) }} 元</strong>
      </article>
      <article class="stat-card">
        <span class="stat-label">可结清金额</span>
        <strong class="stat-value" data-testid="settlement-settleable">{{ money(state.amounts?.settleable) }} 元</strong>
      </article>
      <article class="stat-card">
        <span class="stat-label">已核销 / 已结款</span>
        <strong class="stat-value">{{ money(state.amounts?.settled) }} 元</strong>
      </article>
    </div>

    <div class="settlement-checked">
      <span class="settlement-caption">办公室核实——哪些环节已办成：</span>
      <span
        v-for="(done, label) in state.checks || {}"
        :key="label"
        class="check-chip"
        :class="{ done }"
        :data-testid="`check-${label}`"
      >{{ done ? '✓' : '○' }} {{ label }}</span>
    </div>

    <p v-if="state.conflict" class="settlement-alert" data-testid="settlement-conflict">
      {{ state.conflict }}
    </p>
    <p v-if="state.settle_scope" class="settlement-scope" data-testid="settlement-scope">
      结清范围：{{ state.settle_scope }}
    </p>

    <div v-if="state.request || state.receipt || state.contract" class="settlement-grid">
      <article class="settlement-card">
        <h4>原付款请求</h4>
        <dl>
          <dt>请求号</dt><dd>{{ state.request?.['请求号'] || '—' }}</dd>
          <dt>扣款状态</dt><dd data-testid="settlement-pay-state">{{ state.request?.['扣款状态'] || '—' }}</dd>
          <dt>银行流水号</dt><dd>{{ state.request?.['银行流水号'] || '—' }}</dd>
          <dt>付款持久记录</dt><dd>{{ state.payment_persisted ? '已持久记录' : '未持久记录' }}</dd>
        </dl>
      </article>
      <article class="settlement-card">
        <h4>结算恢复回执</h4>
        <dl>
          <dt>回执号</dt><dd data-testid="settlement-receipt-no">{{ state.receipt?.['回执号'] || '—' }}</dd>
          <dt>结算状态</dt><dd data-testid="settlement-state">{{ state.receipt?.['结算状态'] || '—' }}</dd>
          <dt>已核销</dt><dd>{{ money(state.receipt?.['已核销金额']) }} 元</dd>
          <dt>核实环节</dt><dd>{{ state.receipt?.['核实环节'] || '—' }}</dd>
        </dl>
      </article>
      <article class="settlement-card">
        <h4>销售合同待办</h4>
        <dl>
          <dt>合同编号</dt><dd>{{ state.contract?.['合同编号'] || '—' }}</dd>
          <dt>合同状态</dt><dd>{{ state.contract?.['status'] || '—' }}</dd>
          <dt>已签收量</dt><dd data-testid="settlement-signed">{{ state.contract?.['已签收量'] ?? '—' }} kg</dd>
          <dt>待办</dt><dd data-testid="settlement-todo">{{ state.contract?.['合同待办'] || '—' }}</dd>
        </dl>
      </article>
    </div>

    <div class="settlement-actions">
      <button class="btn primary" data-testid="settlement-recover" type="button" @click="run('recover')">
        按已付批次恢复中断结算
      </button>
      <button class="btn" data-testid="settlement-bank-receipt" type="button" @click="run('bank-receipt')">
        接收银行流水回执
      </button>
      <button class="btn" data-testid="settlement-verify" type="button" @click="run('verify')">
        核实原付款
      </button>
      <button class="btn" data-testid="settlement-write-off" type="button" @click="run('write-off')">
        核销已核实金额
      </button>
      <button class="btn" data-testid="settlement-consume" type="button" @click="run('consume-receipt')">
        合同消费结算恢复回执
      </button>
      <button class="btn" data-testid="settlement-cancel-last" type="button" @click="run('cancel-last-batch')">
        末批撤销（只释放未交量）
      </button>
    </div>

    <p v-if="state.next_step" class="settlement-next" data-testid="settlement-next">
      下一步：{{ state.next_step.owner }} — {{ state.next_step.action }}
    </p>
    <p v-if="lastMessage" class="settlement-receipt" data-testid="settlement-receipt-message">{{ lastMessage }}</p>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'

import { loadSettlement, postSettlement } from '@/api/backend-service'
import type { SettlementResult } from '@/data/types'

const props = defineProps<{ moduleKey: string }>()

const context = computed(() =>
  props.moduleKey === 'sale_contract'
    ? { contract_no: 'SALE-S17-20261201', batch: 'S17' }
    : { batch: 'S17' },
)
const title = computed(() =>
  props.moduleKey === 'sale_contract' ? 'S17 合同结算恢复' : 'S17 结算恢复与核销',
)
const desc = computed(() =>
  props.moduleKey === 'sale_contract'
    ? '回执未到时办理合同确认，回出待核金额并保留已签收 800kg；末批撤销只释放未交量。'
    : '按已付批次恢复中断结算，出具结算恢复回执；实际扣款确认后才能从同一入口核销。',
)

const state = ref<SettlementResult>({ ok: false })
const lastMessage = ref('')
const errorMessage = ref('')
const targetId = ref<number | null>(null)

const money = (value: unknown) => Number(value ?? 0).toFixed(2)

async function reload() {
  errorMessage.value = ''
  try {
    state.value = await loadSettlement(context.value)
    targetId.value = Number(state.value.contract?.id ?? state.value.cost_entry?.id ?? 6)
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '结算恢复状态读取失败'
  }
}

async function run(kind: string) {
  errorMessage.value = ''
  try {
    let result: SettlementResult
    if (kind === 'recover' || kind === 'bank-receipt' || kind === 'verify' || kind === 'write-off') {
      const payload: Record<string, unknown> = { ...context.value, operator: '办公室' }
      if (kind === 'bank-receipt') {
        payload.bank_flow_no = 'BANK-S17-AUTO'
        payload.result = '成功'
      }
      if (kind === 'verify') {
        payload.conclusion = '已扣款'
        payload.verifier = '财务'
      }
      result = await postSettlement(kind, payload)
    } else {
      const id = targetId.value ?? 6
      result = await postSettlement(`contract/${id}/${kind}`, { operator: '合同员' })
    }
    lastMessage.value = result.message || ''
    await reload()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '结算恢复操作失败'
  }
}

// 合同页的表格动作也走结算入口时，面板跟着刷新，始终显示同一份事实。
function onAction(event: Event) {
  const detail = (event as CustomEvent<string>).detail
  if (typeof detail === 'string' && detail.includes('结算')) void reload()
}

onMounted(() => {
  window.addEventListener('settlement:changed', onAction as EventListener)
  void reload()
})
</script>
