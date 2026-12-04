<template>
  <section class="page" data-module="intake">
    <header class="page-head">
      <div>
        <h2>偏差工作台</h2>
        <p class="page-desc">
          观测记录与废液处理的资料核对在此统一受理：按来源领取复核件，凭领取时固化的日期凭证办理偏差确认或退回更正。
        </p>
      </div>
    </header>

    <form class="filter-bar" @submit.prevent="reload">
      <label class="filter-item">
        <span>经办班组</span>
        <input v-model="team" data-testid="filter-team" placeholder="填写负责人班组后领取/办理" />
      </label>
      <label class="filter-item">
        <span>来源</span>
        <select v-model="sourceFilter" data-testid="filter-source">
          <option value="">全部来源</option>
          <option value="observation">观测记录</option>
          <option value="waste">废液处理</option>
        </select>
      </label>
      <label class="filter-item">
        <span>状态</span>
        <select v-model="statusFilter" data-testid="filter-status">
          <option value="">全部状态</option>
          <option v-for="status in statusOptions" :key="status" :value="status">{{ status }}</option>
        </select>
      </label>
      <button class="btn" data-testid="intake-query" type="submit">查询</button>
    </form>

    <div class="stat-row">
      <article class="stat-card">
        <span class="stat-label">待领取</span>
        <strong class="stat-value">{{ countByStatus('待领取') }}</strong>
      </article>
      <article class="stat-card">
        <span class="stat-label">待处理（已领取）</span>
        <strong class="stat-value">{{ countByStatus('待处理') }}</strong>
      </article>
      <article class="stat-card">
        <span class="stat-label">已确认</span>
        <strong class="stat-value">{{ countByStatus('已确认') }}</strong>
      </article>
      <article class="stat-card">
        <span class="stat-label">已退回</span>
        <strong class="stat-value">{{ countByStatus('已退回') }}</strong>
      </article>
    </div>

    <p v-if="errorMessage" class="error-text" data-testid="intake-error">{{ errorMessage }}</p>

    <div class="table-scroll"><table class="data-table">
      <thead>
        <tr>
          <th>复核件</th>
          <th>来源</th>
          <th>原始登记</th>
          <th>偏差描述</th>
          <th>归属班组</th>
          <th>受理状态</th>
          <th>日期凭证</th>
          <th>办理动作</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="item in rows" :key="item.id" :data-testid="`intake-row-${item.id}`" :data-status="item.status">
          <td>#{{ item.id }}</td>
          <td>{{ sourceLabel(item.source) }}</td>
          <td>#{{ item.source_id }}</td>
          <td>{{ item.偏差描述 }}</td>
          <td>{{ item.team }}</td>
          <td>{{ item.status }}</td>
          <td>
            <dl class="evidence-list">
              <template v-for="(value, key) in item.evidence" :key="key">
                <dt>{{ key }}</dt>
                <dd>{{ value ?? '—' }}</dd>
              </template>
            </dl>
          </td>
          <td class="row-actions">
            <button
              v-if="item.status === '待领取'"
              class="link"
              type="button"
              :data-testid="`intake-claim-${item.id}`"
              @click="onClaim(item.id)"
            >
              领取复核件
            </button>
            <template v-if="item.status === '待处理'">
              <button
                class="link"
                type="button"
                :data-testid="`intake-confirm-${item.id}`"
                @click="onConfirm(item.id)"
              >
                偏差确认
              </button>
              <button
                class="link"
                type="button"
                :data-testid="`intake-return-${item.id}`"
                @click="onReturn(item.id)"
              >
                退回更正
              </button>
            </template>
            <button
              class="link"
              type="button"
              :data-testid="`intake-detail-${item.id}`"
              @click="openDetail(item.id)"
            >
              回查凭证
            </button>
          </td>
        </tr>
        <tr v-if="!rows.length">
          <td colspan="8" class="empty-state">暂无符合条件的复核件</td>
        </tr>
      </tbody>
    </table></div>

    <div v-if="detail" class="modal-backdrop" data-testid="intake-detail-modal">
      <div class="modal">
        <h3>复核件 #{{ detail.id }} 受理材料</h3>
        <p><strong>来源：</strong>{{ sourceLabel(detail.source) }} 登记 #{{ detail.source_id }}</p>
        <p><strong>偏差描述：</strong>{{ detail.偏差描述 }}</p>
        <h4>登记时核对凭证（实际用于判断的日期）</h4>
        <dl class="evidence-list">
          <template v-for="(value, key) in detail.evidence" :key="`e-${key}`">
            <dt>{{ key }}</dt>
            <dd>{{ value ?? '—' }}</dd>
          </template>
        </dl>
        <template v-if="detail.claim">
          <h4>领取凭证（{{ detail.claim.claimed_at }} 固化）</h4>
          <dl class="evidence-list">
            <template v-for="(value, key) in detail.claim.voucher" :key="`c-${key}`">
              <dt>{{ key }}</dt>
              <dd>{{ value ?? '—' }}</dd>
            </template>
          </dl>
        </template>
        <template v-if="detail.result">
          <h4>处置结果（{{ detail.result.at }}）</h4>
          <p>{{ detail.result.action }}：{{ detail.result.reason }}</p>
          <p v-if="detail.result.deviation_id">
            正式偏差台账编号：{{ detail.result.deviation_id }}
          </p>
          <h4>处置时当前资料</h4>
          <dl class="evidence-list">
            <template v-for="(value, key) in detail.result.current_evidence" :key="`r-${key}`">
              <dt>{{ key }}</dt>
              <dd>{{ value ?? '—' }}</dd>
            </template>
          </dl>
        </template>
        <h4>原始登记回查</h4>
        <dl class="evidence-list">
          <template v-for="(value, key) in detail.original" :key="`o-${key}`">
            <dt>{{ key }}</dt>
            <dd>{{ value ?? '—' }}</dd>
          </template>
        </dl>
        <div class="page-actions">
          <button class="btn primary" type="button" data-testid="intake-detail-close" @click="detail = null">
            关闭
          </button>
        </div>
      </div>
    </div>

    <footer class="page-foot">
      <span>共 {{ total }} 件复核件</span>
    </footer>
  </section>
</template>

<script setup lang="ts">
import { onMounted, ref } from 'vue'

import {
  claimReview,
  confirmReview,
  getIntakeReview,
  listIntakeReviews,
  returnReview,
  type IntakeReview,
} from '@/api/intake'

const rows = ref<IntakeReview[]>([])
const total = ref(0)
const team = ref('')
const sourceFilter = ref('')
const statusFilter = ref('')
const errorMessage = ref('')
const detail = ref<IntakeReview | null>(null)
const statusOptions = ['待领取', '待处理', '已确认', '已退回']

function sourceLabel(source: string): string {
  return source === 'observation' ? '观测记录' : '废液处理'
}

function countByStatus(status: string): number {
  return rows.value.filter((row) => row.status === status).length
}

async function reload() {
  errorMessage.value = ''
  try {
    const page = await listIntakeReviews({
      source: sourceFilter.value,
      status: statusFilter.value,
    })
    rows.value = page.items
    total.value = page.total
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '偏差工作台读取失败'
  }
}

async function openDetail(id: number) {
  try {
    detail.value = await getIntakeReview(id)
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '复核件回查失败'
  }
}

function requireTeam(): string {
  const value = team.value.trim()
  if (!value) {
    errorMessage.value = '请先填写经办班组，缺少归属不能签领偏差确认'
    return ''
  }
  return value
}

async function onClaim(id: number) {
  const activeTeam = requireTeam()
  if (!activeTeam) return
  const result = await claimReview(id, activeTeam)
  errorMessage.value = result.ok ? '' : result.message
  await reload()
}

async function onConfirm(id: number) {
  const activeTeam = requireTeam()
  if (!activeTeam) return
  const result = await confirmReview(id, activeTeam)
  errorMessage.value = result.ok ? '' : result.message
  await reload()
}

async function onReturn(id: number) {
  const activeTeam = requireTeam()
  if (!activeTeam) return
  const reason = window.prompt('请填写退回更正原因', '资料更正后原判定不再成立，退回重核')
  if (reason === null) return
  const result = await returnReview(id, activeTeam, reason)
  errorMessage.value = result.ok ? '' : result.message
  await reload()
}

onMounted(reload)
</script>

<style scoped>
.evidence-list {
  display: grid;
  grid-template-columns: auto 1fr;
  gap: 2px 8px;
  margin: 0;
  font-size: 12px;
}

.evidence-list dt {
  color: var(--color-text-secondary, #666);
}

.evidence-list dd {
  margin: 0;
}
</style>
