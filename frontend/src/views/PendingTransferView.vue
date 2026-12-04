<template>
  <section class="page pt-page" data-testid="pt-view">
    <header class="page-head">
      <div>
        <h2>待转接办理单</h2>
        <p class="page-desc">
          已确认的咨询主题暂时没有符合主题与技能的可用坐席时，先保留办理并记录原主题与等候来历；
          匹配坐席恢复在线或主管人工调度后发出接单通知，由接收坐席实际确认接手，名额占用与释放全程可查。
        </p>
      </div>
      <div class="page-actions">
        <button class="btn" type="button" data-testid="pt-refresh" @click="refreshAll">刷新</button>
        <button class="btn primary" type="button" data-testid="pt-create-btn" @click="openCreate">登记待转接单</button>
      </div>
    </header>

    <div class="stat-row">
      <article class="stat-card">
        <span class="stat-label">办理单总数</span>
        <strong class="stat-value" data-testid="pt-stat-total">{{ total }}</strong>
      </article>
      <article class="stat-card">
        <span class="stat-label">待转接（保留中）</span>
        <strong class="stat-value pt-warn" data-testid="pt-stat-waiting">{{ statusCount('待转接') }}</strong>
      </article>
      <article class="stat-card">
        <span class="stat-label">通知中（待坐席确认）</span>
        <strong class="stat-value pt-info" data-testid="pt-stat-notifying">{{ statusCount('通知中') }}</strong>
      </article>
      <article class="stat-card">
        <span class="stat-label">已接手</span>
        <strong class="stat-value pt-ok" data-testid="pt-stat-taken">{{ statusCount('已接手') }}</strong>
      </article>
      <article class="stat-card">
        <span class="stat-label">当前暂留名额</span>
        <strong class="stat-value pt-warn" data-testid="pt-stat-reserved">{{ totalReserved }}</strong>
      </article>
    </div>

    <form class="filter-bar" @submit.prevent="reload">
      <label class="filter-item">
        <span>状态</span>
        <select v-model="filters.status" data-testid="pt-filter-status">
          <option value="">全部</option>
          <option v-for="s in ORDER_STATUSES" :key="s" :value="s">{{ s }}</option>
        </select>
      </label>
      <label class="filter-item grow">
        <span>关键词（受理编号 / 咨询编号 / 主题 / 来历）</span>
        <input v-model="filters.keyword" data-testid="pt-filter-keyword" placeholder="例如 Q6、播放体验" />
      </label>
      <button class="btn" type="submit" data-testid="pt-query">查询</button>
      <button class="btn ghost" type="button" data-testid="pt-reset" @click="resetFilters">重置</button>
    </form>

    <p v-if="errorMessage" class="error-text" data-testid="pt-error">{{ errorMessage }}</p>
    <p v-if="notice" class="pt-notice" data-testid="pt-notice">{{ notice }}</p>

    <div class="table-scroll">
      <table class="data-table" data-testid="pt-table">
        <thead>
          <tr>
            <th>受理编号</th>
            <th>咨询编号</th>
            <th>原主题</th>
            <th>所需技能</th>
            <th>状态</th>
            <th>当前接收坐席</th>
            <th>创建人 / 时间</th>
            <th>操作</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="row in orders" :key="row.id" :data-testid="`pt-row-${row.id}`" :data-status="row.status">
            <td>{{ row.受理编号 }}</td>
            <td>{{ row.咨询编号 || '—' }}</td>
            <td>{{ row.原主题 }}</td>
            <td>{{ row.所需技能 || '—' }}</td>
            <td><span class="pt-badge" :class="statusClass(row.status)">{{ row.status }}</span></td>
            <td>
              <template v-if="row.预留坐席">{{ row.预留坐席 }}<span class="pt-sub">（暂留）</span></template>
              <template v-else-if="row.接手坐席">{{ row.接手坐席 }}<span class="pt-sub">（已接手）</span></template>
              <template v-else>—</template>
            </td>
            <td>
              <div>{{ row.创建人 }}</div>
              <div class="pt-sub">{{ fmt(row.创建时间) }}</div>
            </td>
            <td class="row-actions pt-row-actions">
              <button class="link" type="button" :data-testid="`pt-open-${row.id}`" @click="openDetail(row)">详情 / 容量</button>
              <button class="link" type="button" :data-testid="`pt-retry-${row.id}`" @click="quickRetry(row)">重试</button>
              <button
                v-if="row.status === '通知中'"
                class="link"
                type="button"
                :data-testid="`pt-confirm-${row.id}`"
                @click="quickConfirm(row)"
              >确认接手</button>
              <button
                v-if="row.status === '待转接'"
                class="link"
                type="button"
                :data-testid="`pt-dispatch-${row.id}`"
                @click="quickAuto(row)"
              >发出通知</button>
            </td>
          </tr>
          <tr v-if="!orders.length">
            <td colspan="8" class="empty-state" data-testid="pt-empty">
              暂无待转接办理单：客服选中已确认主题后可先登记保留，等待符合主题与技能的坐席接手
            </td>
          </tr>
        </tbody>
      </table>
    </div>
    <footer class="page-foot">
      <span>共 {{ total }} 条待转接办理单</span>
      <span>工作量按咨询登记中已归属且在办的记录结算；暂留名额单独核算</span>
    </footer>

    <!-- 坐席容量看板 -->
    <section class="pt-board" data-testid="pt-board">
      <header class="pt-board-head">
        <h3>坐席容量与暂留余量</h3>
        <div class="page-actions">
          <select v-model="boardSkill" data-testid="pt-board-skill" @change="reloadBoard">
            <option value="">全部技能组</option>
            <option v-for="g in skillGroups" :key="g" :value="g">{{ g }}</option>
          </select>
          <button class="btn" type="button" data-testid="pt-board-refresh" @click="reloadBoard">刷新容量</button>
        </div>
      </header>
      <div class="table-scroll">
        <table class="data-table">
          <thead>
            <tr>
              <th>坐席</th>
              <th>技能组</th>
              <th>在线状态</th>
              <th>服务上限</th>
              <th>在办咨询</th>
              <th>暂留转接</th>
              <th>已占用</th>
              <th>剩余余量</th>
              <th>已留给未完成转接的名额</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="cap in board" :key="cap.坐席id" :data-testid="`pt-cap-${cap.坐席id}`">
              <td>{{ cap.坐席姓名 }}</td>
              <td>{{ cap.技能组 || '—' }}</td>
              <td><span class="pt-badge" :class="cap.在线状态 === '在线' ? 'badge-ok' : 'badge-muted'">{{ cap.在线状态 }}</span></td>
              <td>{{ cap.服务上限 }}</td>
              <td>{{ cap.在办咨询数 }}</td>
              <td>{{ cap.暂留转接数 }}</td>
              <td>{{ cap.已占用名额 }}</td>
              <td>
                <strong :class="cap.剩余名额 > 0 ? 'pt-ok' : 'pt-warn'">{{ cap.剩余名额 }}</strong>
              </td>
              <td>
                <span v-if="!cap.暂留明细.length" class="pt-sub">无暂留</span>
                <ul v-else class="pt-reserve-list">
                  <li v-for="d in cap.暂留明细" :key="d.请求id">
                    {{ d.咨询编号 || d.受理编号 }} · {{ d.请求id }} ·
                    {{ d.渠道 }} · <span :class="reqStatusClass(d.请求状态)">{{ d.请求状态 }}</span>
                    <span class="pt-sub">（{{ fmt(d.到期时间) }} 到期）</span>
                  </li>
                </ul>
              </td>
            </tr>
            <tr v-if="!board.length">
              <td colspan="9" class="empty-state">暂无坐席档案</td>
            </tr>
          </tbody>
        </table>
      </div>
    </section>

    <!-- 登记弹窗 -->
    <div v-if="showCreate" class="modal-backdrop" data-testid="pt-create-modal">
      <form class="modal" @submit.prevent="submitCreate">
        <h3>登记待转接办理单（先保留办理）</h3>
        <label class="create-field">
          <span>咨询编号（如 Q6）</span>
          <input v-model="createForm.咨询编号" data-testid="pt-create-ref" placeholder="Q6" />
        </label>
        <label class="create-field">
          <span>已经确认的咨询主题 *</span>
          <input v-model="createForm.原主题" required data-testid="pt-create-topic" placeholder="例如 播放体验" />
        </label>
        <label class="create-field">
          <span>所需技能组</span>
          <input v-model="createForm.所需技能" data-testid="pt-create-skill" placeholder="例如 技术支持（留空则按路由/坐席推导）" />
        </label>
        <label class="create-field">
          <span>创建客服 / 发送方</span>
          <input v-model="createForm.创建人" data-testid="pt-create-creator" />
        </label>
        <label class="create-field">
          <span>等候来历（留空自动生成，说明为何暂存）</span>
          <textarea v-model="createForm.等候来历" rows="3" data-testid="pt-create-origin"></textarea>
        </label>
        <p v-if="createError" class="error-text">{{ createError }}</p>
        <div class="page-actions">
          <button class="btn" type="button" @click="showCreate = false">取消</button>
          <button class="btn primary" type="submit" data-testid="pt-create-submit" :disabled="creating">
            {{ creating ? '提交中…' : '保留办理' }}
          </button>
        </div>
      </form>
    </div>

    <!-- 详情抽屉/弹窗 -->
    <div v-if="showDetail && detail" class="modal-backdrop" data-testid="pt-detail-modal" @click.self="closeDetail">
      <div class="modal pt-detail-modal">
        <div class="pt-detail-head">
          <h3>
            {{ detail.受理编号 }}
            <span class="pt-badge" :class="statusClass(detail.status)">{{ detail.status }}</span>
          </h3>
          <button class="btn ghost" type="button" data-testid="pt-detail-close" @click="closeDetail">关闭</button>
        </div>

        <dl class="pt-meta-grid">
          <dt>咨询编号</dt><dd>{{ detail.咨询编号 || '—' }}</dd>
          <dt>原主题（快照）</dt><dd><strong>{{ detail.原主题 }}</strong></dd>
          <dt>所需技能</dt><dd>{{ detail.所需技能 || '—' }}</dd>
          <dt>创建人 / 时间</dt><dd>{{ detail.创建人 }} / {{ fmt(detail.创建时间) }}</dd>
          <dt>接手坐席</dt><dd>{{ detail.接手坐席 || '尚未接手' }}<span v-if="detail.接手时间" class="pt-sub">（{{ fmt(detail.接手时间) }}）</span></dd>
        </dl>
        <div class="pt-origin" data-testid="pt-detail-origin">
          <span class="pt-origin-label">等候来历</span>
          <p>{{ detail.等候来历 }}</p>
        </div>

        <!-- 容量与上次确认请求 -->
        <section v-if="capacityView?.capacity" class="pt-cap-panel" data-testid="pt-detail-capacity">
          <h4>坐席容量与上次确认请求</h4>
          <div class="stat-row pt-cap-stats">
            <article class="stat-card"><span class="stat-label">服务上限</span><strong class="stat-value">{{ capacityView.capacity.服务上限 }}</strong></article>
            <article class="stat-card"><span class="stat-label">已归属在办咨询</span><strong class="stat-value">{{ capacityView.capacity.在办咨询数 }}</strong></article>
            <article class="stat-card"><span class="stat-label">未完成转接暂留</span><strong class="stat-value pt-warn">{{ capacityView.capacity.预留名额 }}</strong></article>
            <article class="stat-card"><span class="stat-label">实际已占用</span><strong class="stat-value">{{ capacityView.capacity.已占用名额 }}</strong></article>
            <article class="stat-card"><span class="stat-label">剩余余量</span><strong class="stat-value" :class="capacityView.capacity.剩余名额 > 0 ? 'pt-ok' : 'pt-warn'">{{ capacityView.capacity.剩余名额 }}</strong></article>
          </div>
          <p class="pt-location" data-testid="pt-detail-location">📍 {{ capacityView.location }}</p>
          <p v-if="capacityView.last_request" class="pt-sub">
            上次确认请求 {{ capacityView.last_request.请求id }}：
            <span :class="reqStatusClass(capacityView.last_request.状态)">{{ capacityView.last_request.状态 }}</span>
            （{{ capacityView.last_request.渠道 }} → {{ capacityView.last_request.坐席姓名 }}，
            回包：{{ capacityView.last_request.回包状态 }}）
          </p>
        </section>

        <!-- 调度动作 -->
        <section class="pt-actions-bar" data-testid="pt-detail-actions">
          <button class="btn primary" type="button" data-testid="pt-act-auto" :disabled="busy" @click="run('auto', () => transferApi.autoDispatch(currentRef()))">
            自动匹配发通知
          </button>
          <label class="pt-inline-field">
            <span>人工调度坐席</span>
            <select v-model="dispatchAgent" data-testid="pt-act-manual-agent">
              <option value="">自动选择 / 不指定</option>
              <option v-for="c in board" :key="c.坐席id" :value="c.坐席姓名"
                :disabled="c.在线状态 !== '在线' || c.剩余名额 < 1">
                {{ c.坐席姓名 }}（{{ c.技能组 }}·{{ c.在线状态 }}·余 {{ c.剩余名额 }}）
              </option>
            </select>
          </label>
          <button class="btn" type="button" data-testid="pt-act-manual" :disabled="busy"
            @click="run('manual', () => transferApi.manualDispatch(currentRef(), { agent_ref: dispatchAgent || undefined }))">
            主管人工调度
          </button>
          <button class="btn" type="button" data-testid="pt-act-retry" :disabled="busy" @click="run('retry', () => transferApi.retry(currentRef()))">
            重试（返回同一次受理）
          </button>
          <label class="pt-inline-field">
            <span>确认坐席</span>
            <input v-model="confirmBy" data-testid="pt-act-confirm-by" placeholder="接收坐席姓名" />
          </label>
          <button class="btn primary" type="button" data-testid="pt-act-confirm" :disabled="busy"
            @click="run('confirm', () => transferApi.confirm(currentRef(), { agent_ref: confirmBy || undefined }))">
            接收坐席确认接手
          </button>
          <button class="btn" type="button" data-testid="pt-act-expire" :disabled="busy" @click="run('expire', () => transferApi.expire(currentRef()))">
            扫描超时释放
          </button>
          <label class="pt-inline-field">
            <span>重领坐席</span>
            <input v-model="reclaimAgent" data-testid="pt-act-reclaim-agent" placeholder="留空沿用原坐席" />
          </label>
          <button class="btn" type="button" data-testid="pt-act-reclaim" :disabled="busy"
            @click="run('reclaim', () => transferApi.reclaim(currentRef(), { agent_ref: reclaimAgent || undefined }))">
            过期后重新领取
          </button>
          <button class="btn ghost pt-danger" type="button" data-testid="pt-act-cancel" :disabled="busy"
            @click="run('cancel', () => transferApi.cancel(currentRef(), { reason: '工作台取消' }))">
            取消办理
          </button>
        </section>
        <p v-if="actionError" class="error-text" data-testid="pt-action-error">{{ actionError }}</p>
        <p v-if="actionNotice" class="pt-notice" data-testid="pt-action-notice">{{ actionNotice }}</p>

        <!-- 确认请求历史 -->
        <section>
          <h4>接单通知 / 确认请求（{{ detail.确认请求.length }}）</h4>
          <div class="table-scroll">
            <table class="data-table">
              <thead>
                <tr>
                  <th>请求id</th><th>渠道</th><th>接收坐席</th><th>状态</th><th>回包</th>
                  <th>发出 / 到期</th><th>确认时间</th><th>办理位置</th><th>操作</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="req in detail.确认请求" :key="req.请求id" :data-testid="`pt-req-${req.请求id}`">
                  <td>{{ req.请求id }}</td>
                  <td>{{ req.渠道 }}<div class="pt-sub">{{ req.调度人 }}</div></td>
                  <td>{{ req.坐席姓名 }}<div class="pt-sub">{{ req.技能组 }}</div></td>
                  <td><span class="pt-badge" :class="reqStatusClass(req.状态)">{{ req.状态 }}</span></td>
                  <td>{{ req.回包状态 || '—' }}</td>
                  <td><div>{{ fmt(req.发出时间) }}</div><div class="pt-sub">{{ fmt(req.到期时间) }}</div></td>
                  <td>{{ req.确认时间 ? fmt(req.确认时间) : '—' }}</td>
                  <td class="pt-location-cell">{{ req.办理位置 }}</td>
                  <td>
                    <button v-if="req.状态 === '待确认'" class="link" type="button"
                      :data-testid="`pt-req-expire-${req.请求id}`" :disabled="busy"
                      @click="run('req-expire', () => transferApi.expire(currentRef(), { request_id: req.请求id }))">
                      判定超时
                    </button>
                    <span v-else class="pt-sub">—</span>
                  </td>
                </tr>
                <tr v-if="!detail.确认请求.length">
                  <td colspan="9" class="empty-state">尚未发出接单通知</td>
                </tr>
              </tbody>
            </table>
          </div>
        </section>

        <!-- 改判留痕 -->
        <section class="pt-revise">
          <h4>改判记录（原主题与原份派单始终保留）</h4>
          <div class="pt-revise-form">
            <input v-model="newTopic" data-testid="pt-revise-topic" placeholder="改判后的主题" />
            <input v-model="reviseReason" data-testid="pt-revise-reason" placeholder="改判原因 / 复核人" />
            <button class="btn" type="button" data-testid="pt-revise-submit" :disabled="busy || !newTopic"
              @click="submitRevise">提交改判</button>
          </div>
          <ul v-if="detail.改判记录.length" class="pt-revision-list">
            <li v-for="(rev, i) in detail.改判记录" :key="i" data-testid="pt-revision-item">
              {{ fmt(rev.改判时间) }}：「{{ rev.原主题 }}」→「{{ rev.改判后主题 }}」
              <span class="pt-sub">（{{ rev.改判人 || '未署名' }} {{ rev.改判原因 }}）</span>
            </li>
          </ul>
        </section>

        <!-- 事件日志 -->
        <section>
          <h4>办理轨迹</h4>
          <ul class="pt-event-list" data-testid="pt-events">
            <li v-for="(ev, i) in detail.事件日志" :key="i">
              <span class="pt-sub">{{ fmt(ev.时间) }}</span>
              <strong>{{ ev.动作 }}</strong>：{{ ev.详情 }}
            </li>
          </ul>
        </section>
      </div>
    </div>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'

import { listEntries } from '@/api/backend-service'
import {
  transferApi,
  type AgentCapacity,
  type TransferOrder,
  type TransferResult,
} from '@/api/transfer'
import type { EntryRow } from '@/data/types'

const ORDER_STATUSES = ['待转接', '通知中', '已接手', '已取消']

const orders = ref<TransferOrder[]>([])
const total = ref(0)
const errorMessage = ref('')
const notice = ref('')
const filters = ref({ status: '', keyword: '' })

const showCreate = ref(false)
const creating = ref(false)
const createError = ref('')
const createForm = ref({ 咨询编号: '', 原主题: '', 所需技能: '', 创建人: '客服工作台', 等候来历: '' })

const showDetail = ref(false)
const detail = ref<TransferOrder | null>(null)
const capacityView = ref<Awaited<ReturnType<typeof transferApi.capacityView>> | null>(null)
const board = ref<AgentCapacity[]>([])
const boardSkill = ref('')
const agents = ref<EntryRow[]>([])

const busy = ref(false)
const actionError = ref('')
const actionNotice = ref('')
const dispatchAgent = ref('')
const confirmBy = ref('')
const reclaimAgent = ref('')
const newTopic = ref('')
const reviseReason = ref('')

const skillGroups = computed(() => {
  const set = new Set<string>()
  for (const cap of board.value) if (cap.技能组) set.add(cap.技能组)
  for (const a of agents.value) {
    const g = String(a['技能组'] ?? '')
    if (g) set.add(g)
  }
  return [...set]
})

const totalReserved = computed(() =>
  orders.value.reduce((sum, o) => sum + (o.确认请求 || []).filter((r) => r.状态 === '待确认').length, 0),
)

function statusCount(status: string): number {
  return orders.value.filter((o) => o.status === status).length
}

function statusClass(status: string): string {
  if (status === '已接手') return 'badge-ok'
  if (status === '通知中') return 'badge-info'
  if (status === '待转接') return 'badge-warn'
  if (status === '已取消') return 'badge-muted'
  return 'badge-muted'
}

function reqStatusClass(status: string): string {
  if (status === '已确认') return 'pt-ok'
  if (status === '待确认') return 'pt-warn'
  return 'pt-muted'
}

function fmt(value: unknown): string {
  if (!value) return '—'
  return String(value).replace('T', ' ').replace(/\+00:00$/, '').replace(/\.\d+$/, '')
}

function currentRef(): string | number {
  if (!detail.value) throw new Error('未选择办理单')
  return detail.value.受理编号 || detail.value.id
}

async function reload(): Promise<void> {
  errorMessage.value = ''
  try {
    const page = await transferApi.list({
      status: filters.value.status || undefined,
      keyword: filters.value.keyword || undefined,
      size: 200,
    })
    orders.value = page.items
    total.value = page.total
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '待转接列表读取失败'
  }
}

async function reloadBoard(): Promise<void> {
  try {
    const result = await transferApi.board(boardSkill.value || undefined)
    board.value = result.items
  } catch {
    board.value = []
  }
}

async function loadAgents(): Promise<void> {
  try {
    const page = await listEntries('agent')
    agents.value = page.items
  } catch {
    agents.value = []
  }
}

function resetFilters(): void {
  filters.value = { status: '', keyword: '' }
  void reload()
}

function openCreate(): void {
  createForm.value = { 咨询编号: '', 原主题: '', 所需技能: '', 创建人: '客服工作台', 等候来历: '' }
  createError.value = ''
  showCreate.value = true
}

async function submitCreate(): Promise<void> {
  if (!createForm.value.原主题.trim()) {
    createError.value = '请填写已经确认的咨询主题'
    return
  }
  creating.value = true
  createError.value = ''
  try {
    const result: TransferResult = await transferApi.create({ ...createForm.value })
    if (!result.ok) throw new Error(result.message)
    showCreate.value = false
    notice.value = result.message
    await Promise.all([reload(), reloadBoard()])
  } catch (error) {
    createError.value = error instanceof Error ? error.message : '登记失败'
  } finally {
    creating.value = false
  }
}

async function loadDetail(row: TransferOrder): Promise<void> {
  const ref = row.受理编号 || row.id
  detail.value = await transferApi.get(ref)
  capacityView.value = await transferApi.capacityView(ref).catch(() => null)
  const last = detail.value.确认请求?.[detail.value.确认请求.length - 1]
  confirmBy.value = last?.坐席姓名 ?? detail.value.预留坐席 ?? detail.value.接手坐席 ?? ''
  dispatchAgent.value = detail.value.预留坐席 ?? ''
  reclaimAgent.value = last?.坐席姓名 ?? ''
  newTopic.value = ''
  reviseReason.value = ''
}

async function openDetail(row: TransferOrder): Promise<void> {
  showDetail.value = true
  actionError.value = ''
  actionNotice.value = ''
  await loadDetail(row)
}

function closeDetail(): void {
  showDetail.value = false
  detail.value = null
  capacityView.value = null
}

async function refreshAll(): Promise<void> {
  await Promise.all([reload(), reloadBoard(), loadAgents()])
  if (showDetail.value && detail.value) {
    await loadDetail(detail.value)
  }
}

async function run(label: string, action: () => Promise<TransferResult>): Promise<void> {
  busy.value = true
  actionError.value = ''
  actionNotice.value = ''
  try {
    const result = await action()
    if (!result.ok) {
      actionError.value = result.message || `操作「${label}」未生效`
      return
    }
    actionNotice.value = result.message || `操作「${label}」已完成`
    notice.value = actionNotice.value
    await Promise.all([reload(), reloadBoard()])
    if (detail.value) await loadDetail(detail.value)
  } catch (error) {
    actionError.value = error instanceof Error ? error.message : `操作「${label}」失败`
  } finally {
    busy.value = false
  }
}

async function quickRetry(row: TransferOrder): Promise<void> {
  await run('重试', () => transferApi.retry(row.受理编号 || row.id))
}

async function quickConfirm(row: TransferOrder): Promise<void> {
  const req = row.确认请求?.[row.确认请求.length - 1]
  await run('确认接手', () => transferApi.confirm(row.受理编号 || row.id, {
    agent_ref: req?.坐席姓名 ?? row.预留坐席,
  }))
}

async function quickAuto(row: TransferOrder): Promise<void> {
  await run('发出通知', () => transferApi.autoDispatch(row.受理编号 || row.id))
}

async function submitRevise(): Promise<void> {
  if (!newTopic.value.trim()) return
  await run('改判', () => transferApi.readjudicate(currentRef(), {
    new_topic: newTopic.value.trim(),
    reason: reviseReason.value.trim(),
    reviewer: createForm.value.创建人 || '工作台',
  }))
}

onMounted(() => {
  void Promise.all([reload(), reloadBoard(), loadAgents()])
})
</script>

<style scoped>
.pt-page { padding-bottom: 24px; }
.pt-notice { color: #067647; background: #ecfdf3; border: 1px solid #abefc6; border-radius: 6px; padding: 8px 12px; font-size: 13px; }
.pt-warn { color: #b54708; }
.pt-ok { color: #067647; }
.pt-info { color: #175cd3; }
.pt-muted { color: #64748b; }
.pt-sub { color: var(--muted); font-size: 12px; font-weight: 400; }
.grow { flex: 1; min-width: 220px; }
.filter-item select, .filter-item input, .pt-board-head select {
  border: 1px solid var(--border); border-radius: 6px; padding: 7px 8px; font-size: 13px; background: #fff; min-width: 140px;
}
.pt-badge { display: inline-block; border-radius: 999px; padding: 2px 10px; font-size: 12px; white-space: nowrap; }
.badge-warn { background: #fffaeb; color: #b54708; border: 1px solid #fedf89; }
.badge-info { background: #eff8ff; color: #175cd3; border: 1px solid #b2ddff; }
.badge-ok { background: #ecfdf3; color: #067647; border: 1px solid #abefc6; }
.badge-muted { background: #f2f4f7; color: #475467; border: 1px solid #e4e7ec; }
.pt-row-actions { white-space: nowrap; gap: 10px; }
.pt-board { margin-top: 20px; background: #fff; border: 1px solid var(--border); border-radius: 10px; padding: 14px 16px; }
.pt-board-head { display: flex; justify-content: space-between; align-items: center; gap: 12px; margin-bottom: 10px; flex-wrap: wrap; }
.pt-board-head h3 { margin: 0; font-size: 15px; }
.pt-reserve-list { margin: 0; padding-left: 16px; }
.pt-reserve-list li { font-size: 12px; line-height: 1.7; }
.pt-detail-modal { width: min(1080px, 100%); }
.pt-detail-head { display: flex; justify-content: space-between; align-items: center; }
.pt-detail-head h3 { margin: 0; display: flex; align-items: center; gap: 10px; font-size: 17px; }
.pt-meta-grid { display: grid; grid-template-columns: 110px 1fr 110px 1fr; gap: 6px 12px; margin: 12px 0; font-size: 13px; }
.pt-meta-grid dt { color: var(--muted); }
.pt-meta-grid dd { margin: 0; }
.pt-origin { background: #f8fafc; border-left: 3px solid var(--brand); border-radius: 6px; padding: 8px 12px; margin: 8px 0 12px; }
.pt-origin-label { font-size: 12px; color: var(--muted); }
.pt-origin p { margin: 4px 0 0; font-size: 13px; line-height: 1.7; }
.pt-cap-panel { border: 1px solid var(--border); border-radius: 8px; padding: 10px 12px; margin-bottom: 12px; background: #fcfdff; }
.pt-cap-panel h4, .pt-detail-modal h4 { margin: 4px 0 8px; font-size: 14px; }
.pt-cap-stats .stat-card { padding: 8px 10px; }
.pt-cap-stats .stat-value { font-size: 18px; }
.pt-location { font-size: 13px; margin: 8px 0 4px; line-height: 1.6; }
.pt-actions-bar { display: flex; flex-wrap: wrap; gap: 8px; align-items: flex-end; border-top: 1px dashed var(--border); border-bottom: 1px dashed var(--border); padding: 12px 0; margin: 12px 0; }
.pt-inline-field { display: flex; flex-direction: column; gap: 4px; font-size: 12px; color: var(--muted); }
.pt-inline-field input, .pt-inline-field select { border: 1px solid var(--border); border-radius: 6px; padding: 6px 8px; font-size: 13px; min-width: 150px; }
.pt-danger { color: #b42318; border-color: #fecdca; }
.pt-location-cell { max-width: 320px; font-size: 12px; color: #344054; line-height: 1.5; }
.pt-revise-form { display: flex; gap: 8px; flex-wrap: wrap; margin-bottom: 8px; }
.pt-revise-form input { border: 1px solid var(--border); border-radius: 6px; padding: 7px 8px; font-size: 13px; flex: 1; min-width: 180px; }
.pt-revision-list, .pt-event-list { margin: 0; padding-left: 20px; font-size: 13px; line-height: 1.9; }
.pt-event-list li { border-bottom: 1px dashed #eef2f6; }
textarea { font-family: inherit; }
</style>
