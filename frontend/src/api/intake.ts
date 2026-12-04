import { request } from './client'

/** 偏差工作台复核件：观测与废液两条来源线共用同一受理结构。 */
export type IntakeReview = {
  id: number
  source: 'observation' | 'waste'
  source_id: number
  status: string
  pending: boolean
  abnormal: boolean
  team: string
  偏差描述: string
  发现时间: string
  影响评估: string
  纠正措施: string
  evidence: Record<string, string | number | null>
  original: Record<string, string | number | null>
  claim: {
    team: string
    claimed_at: string
    voucher: Record<string, string | number | null>
  } | null
  result: {
    action: string
    team: string
    at: string
    reason: string
    deviation_id?: number
    voucher: Record<string, string | number | null>
    current_evidence: Record<string, string | number | null>
  } | null
  原始登记?: Record<string, string | number | boolean>
}

export type IntakePage = {
  items: IntakeReview[]
  total: number
  page: number
  size: number
}

export type IntakeActionResult = {
  ok: boolean
  message: string
  entry: IntakeReview | null
}

async function postAction(
  path: string,
  body: { team: string; reason?: string },
): Promise<IntakeActionResult> {
  const response = await request(path, {
    method: 'POST',
    body: JSON.stringify(body),
  })
  return (await response.json()) as IntakeActionResult
}

export async function listIntakeReviews(filters: {
  source?: string
  status?: string
  team?: string
}): Promise<IntakePage> {
  const query = new URLSearchParams()
  query.set('size', '200')
  Object.entries(filters).forEach(([key, value]) => {
    if (value) query.set(key, value)
  })
  const response = await request(`/api/intake/reviews?${query.toString()}`)
  if (!response.ok) throw new Error('偏差工作台读取失败')
  return (await response.json()) as IntakePage
}

export async function getIntakeReview(id: number): Promise<IntakeReview> {
  return fetchJson(`/api/intake/reviews/${id}`)
}

export async function claimReview(id: number, team: string): Promise<IntakeActionResult> {
  return postAction(`/api/intake/reviews/${id}/claim`, { team })
}

export async function confirmReview(id: number, team: string): Promise<IntakeActionResult> {
  return postAction(`/api/intake/reviews/${id}/confirm`, { team })
}

export async function returnReview(
  id: number,
  team: string,
  reason: string,
): Promise<IntakeActionResult> {
  return postAction(`/api/intake/reviews/${id}/return`, { team, reason })
}

async function fetchJson<T>(path: string): Promise<T> {
  const response = await request(path)
  if (!response.ok) throw new Error(`接口返回 ${response.status}，数据未更新`)
  return (await response.json()) as T
}
