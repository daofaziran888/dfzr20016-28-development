/** 待转接办理单专用接口封装：对应后端 /api/pending-transfers 与 /api/agent-capacity。 */
import { request } from './client'

export interface TransferRequest {
  请求id: string
  受理编号: string
  咨询编号?: string
  渠道: string
  调度方式?: string
  调度人?: string
  坐席id?: number
  坐席姓名: string
  技能组?: string
  状态: string
  回包状态?: string
  发出时间?: string
  确认时间?: string | null
  到期时间?: string
  超时秒数?: number
  已打开?: boolean
  办理位置?: string
  占用名额?: number
  [key: string]: unknown
}

export interface TransferRevision {
  改判时间: string
  原主题: string
  改判后主题: string
  改判人?: string
  改判原因?: string
  [key: string]: unknown
}

export interface TransferOrder {
  id: number
  受理编号: string
  登记编号?: string
  咨询编号: string
  原主题: string
  所需技能: string
  等候来历: string
  创建人: string
  创建时间: string
  接手坐席?: string
  接手时间?: string
  status: string
  当前请求id?: string | null
  预留坐席?: string | null
  预留名额?: number
  确认请求: TransferRequest[]
  改判记录: TransferRevision[]
  事件日志: { 时间: string; 动作: string; 详情: string }[]
  [key: string]: unknown
}

export interface ReservationDetail {
  受理编号: string
  咨询编号: string
  原主题: string
  请求id: string
  渠道: string
  请求状态: string
  回包状态: string
  发出时间: string
  到期时间: string
  占用名额: number
  办理位置: string
}

export interface AgentCapacity {
  坐席id: number
  坐席姓名: string
  技能组: string
  在线状态: string
  服务上限: number
  在办咨询数: number
  在办咨询: { id: number; 登记编号: string; 用户编号: string; 咨询内容: string; status: string }[]
  暂留转接数: number
  预留名额: number
  已占用名额: number
  剩余名额: number
  名额可用: boolean
  暂留明细: ReservationDetail[]
}

export interface TransferResult<T = TransferOrder> {
  ok: boolean
  code?: string
  message: string
  order?: T
  entry?: T
  request?: TransferRequest
  capacity?: AgentCapacity
  duplicated?: boolean
  location?: string
  count?: number
  items?: AgentCapacity[]
  total?: number
  dispatched?: unknown[]
  skipped?: unknown[]
}

export interface PageResult<T> {
  items: T[]
  total: number
  page: number
  size: number
}

async function postJson<T>(path: string, body: Record<string, unknown> = {}): Promise<T> {
  const response = await request(path, { method: 'POST', body: JSON.stringify(body) })
  return (await response.json()) as T
}

async function getJson<T>(path: string): Promise<T> {
  const response = await request(path)
  if (!response.ok) throw new Error(`接口返回 ${response.status}`)
  return (await response.json()) as T
}

function query(params: Record<string, string | number | undefined>): string {
  const search = new URLSearchParams()
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined && value !== '') search.set(key, String(value))
  }
  const text = search.toString()
  return text ? `?${text}` : ''
}

export const transferApi = {
  list(params: { status?: string; keyword?: string; topic?: string; skill?: string; agent?: string; page?: number; size?: number } = {}) {
    return getJson<PageResult<TransferOrder>>(`/api/pending-transfers${query(params)}`)
  },
  listTransferred(keyword?: string) {
    return getJson<PageResult<Record<string, unknown>>>(`/api/pending-transfers/transferred${query({ keyword, size: 200 })}`)
  },
  create(values: Record<string, string>) {
    return postJson<TransferResult>(`/api/pending-transfers`, values)
  },
  get(ref: string | number) {
    return getJson<TransferOrder>(`/api/pending-transfers/${encodeURIComponent(ref)}`)
  },
  capacityView(ref: string | number) {
    return getJson<{
      受理编号: string
      咨询编号: string
      原主题: string
      order_status: string
      last_request: TransferRequest | null
      last_request_status: string | null
      location: string
      capacity: AgentCapacity | null
    }>(`/api/pending-transfers/${encodeURIComponent(ref)}/capacity`)
  },
  board(skill?: string) {
    return getJson<{ ok: boolean; items: AgentCapacity[]; total: number }>(`/api/agent-capacity${query({ skill })}`)
  },
  agentCapacity(agentRef: string | number) {
    return getJson<{ ok: boolean; capacity: AgentCapacity }>(`/api/agents/${encodeURIComponent(agentRef)}/capacity`)
  },
  dispatch(ref: string | number, body: Record<string, unknown> = {}) {
    return postJson<TransferResult>(`/api/pending-transfers/${encodeURIComponent(ref)}/dispatch`, body)
  },
  autoDispatch(ref: string | number, body: Record<string, unknown> = {}) {
    return postJson<TransferResult>(`/api/pending-transfers/${encodeURIComponent(ref)}/auto-dispatch`, body)
  },
  manualDispatch(ref: string | number, body: Record<string, unknown> = {}) {
    return postJson<TransferResult>(`/api/pending-transfers/${encodeURIComponent(ref)}/manual-dispatch`, body)
  },
  retry(ref: string | number, body: Record<string, unknown> = {}) {
    return postJson<TransferResult>(`/api/pending-transfers/${encodeURIComponent(ref)}/retry`, body)
  },
  confirm(ref: string | number, body: Record<string, unknown> = {}) {
    return postJson<TransferResult>(`/api/pending-transfers/${encodeURIComponent(ref)}/confirm`, body)
  },
  reclaim(ref: string | number, body: Record<string, unknown> = {}) {
    return postJson<TransferResult>(`/api/pending-transfers/${encodeURIComponent(ref)}/reclaim`, body)
  },
  expire(ref: string | number, body: Record<string, unknown> = {}) {
    return postJson<TransferResult & { count?: number }>(`/api/pending-transfers/${encodeURIComponent(ref)}/expire`, body)
  },
  readjudicate(ref: string | number, body: Record<string, unknown>) {
    return postJson<TransferResult>(`/api/pending-transfers/${encodeURIComponent(ref)}/readjudicate`, body)
  },
  cancel(ref: string | number, body: Record<string, unknown> = {}) {
    return postJson<TransferResult>(`/api/pending-transfers/${encodeURIComponent(ref)}/cancel`, body)
  },
  online(agentRef: string | number) {
    return postJson<TransferResult & { dispatched?: unknown[]; skipped?: unknown[] }>(
      `/api/agents/${encodeURIComponent(agentRef)}/online`, {},
    )
  },
}
