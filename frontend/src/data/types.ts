/** 工作台的记录、分页结果与操作回执。 */

export type EntryRow = {
  id: number
  status: string
  pending: boolean
  abnormal: boolean
  [field: string]: string | number | boolean
}

export type ModuleMeta = {
  key: string
  name: string
  entity: string
  desc: string
  fields: string[]
  statuses: string[]
  actions: string[]
  actionTargets: Record<string, string>
  hold?: { action: string; source: string; match_field: string; source_status: string; message: string } | null
  metrics: string[]
}

export type PageResult = {
  items: EntryRow[]
  total: number
  page: number
  size: number
}

export type ActionResult = {
  ok: boolean
  message: string
}

/** 销售结算恢复：付款请求、回执、合同待办和成本科目的合并视图。 */
export type SettlementResult = {
  ok: boolean
  message?: string
  request_found?: boolean
  receipt_found?: boolean
  payment_persisted?: boolean
  sides_match?: boolean | null
  request?: EntryRow | null
  receipt?: EntryRow | null
  contract?: EntryRow | null
  cost_entry?: EntryRow | null
  amounts?: {
    signed_weight_kg: number | null
    fee: number
    pending_verify: number
    settleable: number
    settled: number
    released_weight_kg: number
    released_amount: number
  }
  checks?: Record<string, boolean>
  next_step?: { owner: string; action: string; note?: string }
  conflict?: string
  settle_scope?: string
  entry?: EntryRow | null
}

export type OverviewResult = {
  cards: { label: string; value: number }[]
  modules: { name: string; created: number; pending: number; abnormal: number }[]
}
