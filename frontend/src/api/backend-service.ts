import { request } from './client'
import { moduleMeta } from '@/data/modules'
import type {
  ActionResult, EntryRow, OverviewResult, PageResult, SettlementResult,
} from '@/data/types'

export { moduleMeta }

export async function listEntries(
  key: string,
  filters: Record<string, string> = {},
): Promise<PageResult> {
  const query = new URLSearchParams(filters)
  query.set('size', '200')
  const items: EntryRow[] = []
  for (let page = 1; ; page++) {
    query.set('page', String(page))
    const response = await request(`/api/${key}?${query}`)
    if (!response.ok) throw new Error('业务数据读取失败')
    const result: PageResult = await response.json()
    items.push(...result.items)
    if (!result.items.length || items.length >= result.total) {
      return { ...result, items, total: items.length }
    }
  }
}

export async function createEntry(
  key: string,
  values: Record<string, string>,
): Promise<ActionResult> {
  const response = await request(`/api/${key}`, {
    method: 'POST',
    body: JSON.stringify({ values }),
  })
  return await response.json()
}

export async function runAction(
  key: string,
  id: number,
  action: string,
): Promise<ActionResult> {
  const response = await request(`/api/${key}/${id}/actions`, {
    method: 'POST',
    body: JSON.stringify({ action }),
  })
  return await response.json()
}

export async function downloadEntries(
  key: string,
  filters: Record<string, string> = {},
): Promise<void> {
  const query = new URLSearchParams(filters).toString()
  const response = await request(`/api/${key}/export?${query}`)
  if (!response.ok) throw new Error('业务数据导出失败')
  const url = URL.createObjectURL(await response.blob())
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = `${key}.csv`
  document.body.appendChild(anchor)
  anchor.click()
  document.body.removeChild(anchor)
  URL.revokeObjectURL(url)
}

// ------------------------------------------------------------------ 销售结算恢复
export async function loadSettlement(
  context: { batch?: string; contract_no?: string; request_no?: string } = {},
): Promise<SettlementResult> {
  const query = new URLSearchParams(
    Object.fromEntries(Object.entries(context).filter(([, value]) => value)),
  )
  const response = await request(`/api/settlement/status?${query}`)
  if (!response.ok) throw new Error('结算恢复状态读取失败')
  return await response.json()
}

export async function postSettlement(
  path: string,
  payload: Record<string, unknown> = {},
): Promise<SettlementResult> {
  const response = await request(`/api/settlement/${path}`, {
    method: 'POST',
    body: JSON.stringify(payload),
  })
  if (!response.ok) throw new Error('结算恢复操作失败')
  return await response.json()
}

export async function loadOverview(): Promise<OverviewResult> {
  const response = await request('/api/overview')
  if (!response.ok) throw new Error('运营概览读取失败')
  return await response.json()
}
