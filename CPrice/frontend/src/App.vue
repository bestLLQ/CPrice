<template>
  <div class="app-shell">
    <header class="topbar">
      <div class="brand-title">
        <span>CPrice</span>
        <div class="tabs" style="margin: 0 0 0 12px; width: 420px">
          <button class="tab-btn" :class="{ active: activeTab === 'brand' }" @click="activeTab = 'brand'">品牌核价</button>
          <button class="tab-btn" :class="{ active: activeTab === 'sourcing' }" @click="activeTab = 'sourcing'">全站选品找货</button>
          <button class="tab-btn" :class="{ active: activeTab === 'deepseek' }" @click="activeTab = 'deepseek'">验证码 / DeepSeek</button>
        </div>
      </div>
      <div class="row">
        <button class="btn mini" title="查看运行日志与 PRF 加速状态" @click="openDiagModal">诊断日志</button>
        <span v-if="auth.logged_in" class="badge">
          已登录：{{ auth.phone || auth.user_id }} (UID: {{ auth.user_id }})
        </span>
        <span v-else class="badge off">未登录</span>
        <button v-if="auth.logged_in" class="btn" @click="handleLogout">退出登录</button>
      </div>
    </header>

    <SourcingTab v-if="activeTab === 'sourcing'" />
    <DeepSeekTab v-if="activeTab === 'deepseek'" />

    <div v-show="activeTab === 'brand'" class="grid-2">
      <!-- 左侧控制台 -->
      <div>
        <!-- 1. 登录卡片（已登录时隐藏） -->
        <section v-if="!auth.logged_in" class="card">
          <h3>1. 账号登录</h3>
          <div class="device-info">
            <div class="row" style="justify-content: space-between">
              <span>当前设备：<b>{{ deviceLabel }}</b></span>
              <span v-if="auth.device_ready" class="badge">{{ skSourceLabel }}</span>
            </div>
            <div v-if="auth.device_ready" class="device-meta">
              UUID {{ auth.uuid_prefix }}… · SK {{ auth.sk_prefix }}…（每台设备独立）
            </div>
            <div v-else class="device-meta">
              首次登录时会自动生成全新设备身份（uuid/oaid/指纹）并在线铸造新 SK。
            </div>
            <button class="btn mini" style="margin-top: 6px" :disabled="deviceBusy" @click="resetDevice">
              {{ deviceBusy ? '正在生成...' : '重建设备身份' }}
            </button>
          </div>
          <div class="tabs">
            <button class="tab-btn" :class="{ active: loginMode === 'sms' }" @click="loginMode = 'sms'">SMS 短信登录</button>
            <button class="tab-btn" :class="{ active: loginMode === 'pwd' }" @click="loginMode = 'pwd'">密码登录</button>
          </div>
          <div class="field">
            <label>手机号</label>
            <input v-model="phone" type="text" placeholder="请输入 11 位手机号" />
          </div>
          <template v-if="loginMode === 'sms'">
            <div class="field">
              <label>短信验证码</label>
              <div class="row">
                <input v-model="smsCode" type="text" placeholder="输入验证码" />
                <button class="btn" :disabled="smsBusy || smsCooldown > 0 || !phone" @click="sendSms">
                  {{ smsBusy ? '发送中...' : (smsCooldown > 0 ? `${smsCooldown}s` : '发送验证码') }}
                </button>
              </div>
            </div>
            <button class="btn primary" style="width: 100%" :disabled="authBusy || !phone || !smsCode" @click="doSmsLogin">
              {{ authBusy ? '登录中...' : 'SMS 登录' }}
            </button>
          </template>
          <template v-else>
            <div class="field">
              <label>密码</label>
              <input v-model="password" type="password" placeholder="请输入登录密码" />
            </div>
            <button class="btn primary" style="width: 100%" :disabled="authBusy || !phone || !password" @click="doPwdLogin">
              {{ authBusy ? '登录中...' : '密码登录' }}
            </button>
          </template>
          <div v-if="authMsg" class="msg" :class="authOk ? 'ok' : 'err'">{{ authMsg }}</div>
        </section>

        <!-- 2~4. 检索运行期间禁用全部配置操作 -->
        <fieldset :disabled="isRunning" style="border: 0; padding: 0; margin: 0">
        <!-- 2. 品牌输入与导入 -->
        <section class="card">
          <h3>2. 输入或导入品牌</h3>
          <div class="field">
            <label>手动输入品牌（支持换行、逗号分隔）</label>
            <div class="row">
              <input v-model="brandInput" type="text" placeholder="如：Nike, Adidas, New Balance" @keyup.enter="parseBrandText" />
              <button class="btn" :disabled="isRunning" @click="parseBrandText">添加</button>
            </div>
          </div>
          <div class="field">
            <label>批量导入品牌文件（.txt / .csv / .xlsx）</label>
            <label class="file-drop-btn" :class="{ disabled: isRunning }">
              点击选择文件导入品牌（支持 .txt / .csv / .xlsx）
              <input type="file" accept=".txt,.csv,.xlsx" :disabled="isRunning" style="display: none" @change="uploadBrandFile" />
            </label>
          </div>
          <div v-if="brands.length" class="row-wrap" style="margin-top: 8px">
            <span v-for="(b, idx) in brands" :key="b" class="chip">
              {{ b }}
              <button :disabled="isRunning" @click="brands.splice(idx, 1)">×</button>
            </span>
            <button class="btn danger" style="padding: 3px 8px; font-size: 12px" :disabled="isRunning" @click="brands = []">清空</button>
          </div>
        </section>

        <!-- 3. 品牌搜索与筛选分类 -->
        <section class="card">
          <h3>3. 品牌筛选分类</h3>
          <div class="row" style="margin-bottom: 10px">
            <button class="btn accent" style="flex: 1" :disabled="isRunning || catBusy || !brands.length" @click="fetchCategories">
              {{ catBusy ? '查询分类中...' : '搜索品牌并查筛选分类' }}
            </button>
          </div>
          <div v-if="categories.length" class="field">
            <div class="row" style="justify-content: space-between; margin-bottom: 6px">
              <label style="margin: 0">选择分类（已选 {{ selectedCatIds.length }}）</label>
              <div class="row" style="gap: 4px">
                <button class="btn" style="padding: 2px 8px; font-size: 12px" :disabled="isRunning" @click="selectAllCats">全选</button>
                <button class="btn" style="padding: 2px 8px; font-size: 12px" :disabled="isRunning" @click="selectedCatIds = []">清空</button>
              </div>
            </div>
            <div class="row-wrap">
              <button
                v-for="c in categories"
                :key="c.id"
                class="chip"
                :class="{ selected: selectedCatIds.includes(c.id) }"
                :disabled="isRunning"
                style="cursor: pointer"
                @click="toggleCat(c.id)"
              >
                {{ c.name }}<span v-if="c.count">({{ c.count }})</span>
              </button>
            </div>
          </div>
          <div v-if="catMsg" class="msg" :class="catOk ? 'ok' : 'err'">{{ catMsg }}</div>
        </section>

        <!-- 4. 检索参数与定制品过滤规则 -->
        <section class="card">
          <h3>4. 检索与过滤设置</h3>
          <div class="field">
            <label>定制品过滤关键词（逗号分隔，自动剔除）</label>
            <input v-model="customKeywordsText" type="text" />
          </div>
          <div class="row">
            <div class="field" style="flex: 1">
              <label>请求间隔(秒)</label>
              <input v-model.number="settings.request_gap_seconds" type="number" step="0.5" min="0.5" />
            </div>
            <div class="field" style="flex: 1">
              <label>每分类最大页数</label>
              <input v-model.number="settings.max_pages_per_query" type="number" min="1" max="20" />
            </div>
          </div>
          <button class="btn" style="width: 100%" :disabled="isRunning" @click="saveSettings">保存设置</button>
          <div v-if="settingsMsg" class="msg" :class="settingsOk ? 'ok' : 'err'">{{ settingsMsg }}</div>
        </section>
        </fieldset>
      </div>

      <!-- 右侧任务与商品结果区 -->
      <div>
        <section class="card">
          <div class="row" style="justify-content: space-between; flex-wrap: wrap; gap: 10px">
            <div class="row">
              <button class="btn primary" :disabled="!brands.length || isRunning" @click="startTask">
                {{ isRunning ? '检索进行中...' : '开始检索并获取价格趋势' }}
              </button>
              <button v-if="task && task.status === 'running'" class="btn" @click="pauseTask">暂停</button>
              <button v-if="task && task.status === 'paused'" class="btn accent" @click="resumeTask">继续</button>
              <button v-if="isRunning" class="btn danger" @click="stopTask">停止</button>
              <label
                class="row"
                style="font-size: 12px; color: #6b7280; gap: 4px; white-space: nowrap"
                title="每个上游请求之间的间隔。越小越快，但太小容易触发风控(403)。建议 2~3 秒"
              >
                间隔(秒)
                <input
                  v-model.number="settings.request_gap_seconds"
                  type="number" step="0.5" min="0.5" max="10"
                  :disabled="isRunning"
                  style="width: 64px"
                />
              </label>
            </div>
            <div class="row">
              <a class="btn" :href="exportUrl('xlsx')" target="_blank">导出 Excel</a>
              <a class="btn" :href="exportUrl('csv')" target="_blank">导出 CSV</a>
            </div>
          </div>

          <div v-if="task" style="margin-top: 12px">
            <div class="row" style="justify-content: space-between; font-size: 12px; color: #6b7280">
              <span>
                状态：<b>{{ task.status }}</b>
                <template v-if="task.current_brand"> · 当前：{{ task.current_brand }} / {{ task.current_category }}</template>
              </span>
              <span>
                标准品：<b>{{ task.fetched_count }}</b> · 已过滤定制品：<b>{{ task.filtered_custom_count }}</b>
              </span>
            </div>
            <div class="progress-bar">
              <div class="progress-fill" :style="{ width: `${progressPct}%` }"></div>
            </div>
            <div v-if="task.error_msg" class="msg err">{{ task.error_msg }}</div>
          </div>
        </section>

        <!-- 商品展示表格 -->
        <section class="card">
          <div class="row" style="justify-content: space-between; margin-bottom: 12px; flex-wrap: wrap; gap: 8px">
            <h3 style="margin: 0">商品价格与趋势列表（{{ products.length }} 条）</h3>
            <div class="row">
              <input v-model="searchFilter" type="text" placeholder="过滤标题 / 货号 / SPU" style="width: 210px" @keyup.enter="loadProducts" />
              <label class="row" style="font-size: 12px; color: #6b7280; gap: 4px; white-space: nowrap">
                <input v-model="includeCustom" type="checkbox" @change="loadProducts" /> 显示已过滤定制品
              </label>
              <button class="btn" @click="loadProducts">刷新</button>
              <button class="btn danger" :disabled="clearingProducts || !products.length" @click="clearProducts">
                {{ clearingProducts ? '清空中...' : '清空数据' }}
              </button>
            </div>
          </div>

          <StickyHScroll>
            <table>
              <thead>
                <tr>
                  <th>图片</th>
                  <th>品牌 / 分类</th>
                  <th>商品标题 & 货号</th>
                  <th>商品价格</th>
                  <th>出售价格</th>
                  <th class="col-actions">操作</th>
                </tr>
              </thead>
              <tbody>
                <tr v-if="!products.length">
                  <td colspan="6" style="text-align: center; color: #9ca3af; padding: 36px">
                    暂无商品数据，请在左侧配置品牌与分类后点击「开始检索」
                  </td>
                </tr>
                <tr v-for="p in products" :key="p.spu_id">
                  <td>
                    <img
                      v-if="p.image_url"
                      class="thumb"
                      :src="`/api/image?url=${encodeURIComponent(p.image_url)}`"
                      loading="lazy"
                      @click="activeProduct = p"
                    />
                  </td>
                  <td>
                    <div><b>{{ p.brand }}</b></div>
                    <div style="font-size: 12px; color: #6b7280">{{ p.category }}</div>
                  </td>
                  <td style="max-width: 280px">
                    <div style="font-weight: 500">{{ p.title }}</div>
                    <div style="font-size: 12px; color: #6b7280">
                      SPU: {{ p.spu_id }} · 货号: {{ p.article_number || '-' }}
                      <span v-if="p.is_custom" class="badge off" style="margin-left: 6px">{{ p.custom_reason || '定制品' }}</span>
                    </div>
                  </td>
                  <td>
                    <div><b>{{ fmtPrice(p.sale_price ?? p.product_price) }}</b></div>
                    <div v-if="p.product_price && p.sale_price && p.product_price !== p.sale_price" style="font-size: 11px; color: #6b7280">
                      参考 {{ fmtPrice(p.product_price) }}
                    </div>
                  </td>
                  <td>
                    <div v-if="p.channels?.normal_price || p.channels?.normal_income" style="font-size: 12px; color: #4b5563">
                      普通：{{ fmtPrice(p.channels?.normal_price) }} · 到手 <b>{{ fmtPrice(p.channels?.normal_income) }}</b>
                    </div>
                    <div v-if="p.channels?.lightning_price || p.channels?.lightning_income" style="font-size: 12px; color: #0f766e; margin-top: 2px">
                      闪电：{{ fmtPrice(p.channels?.lightning_price) }} · 到手 <b>{{ fmtPrice(p.channels?.lightning_income) }}</b>
                    </div>
                    <div v-if="!p.channels?.normal_price && !p.channels?.lightning_price" style="color: #9ca3af; font-size: 12px">-</div>
                  </td>
                  <td class="col-actions">
                    <div class="row" style="gap: 6px">
                      <button class="btn" style="padding: 4px 10px; font-size: 12px" @click="activeProduct = p">销售趋势</button>
                      <button class="btn accent" style="padding: 4px 10px; font-size: 12px" @click="buyPriceProduct = p">购买价</button>
                    </div>
                  </td>
                </tr>
              </tbody>
            </table>
          </StickyHScroll>
        </section>
      </div>
    </div>

    <TrendModal v-if="activeProduct" :product="activeProduct" @close="activeProduct = null" />
    <BuyPriceModal v-if="buyPriceProduct" :product="buyPriceProduct" @close="buyPriceProduct = null" />

    <!-- 诊断日志弹窗 -->
    <div v-if="diagModal.open" class="modal-mask" @click.self="diagModal.open = false">
      <div class="modal" style="width: 920px">
        <div class="modal-head">
          <div>
            <div style="font-weight: 600; font-size: 15px">运行诊断与日志</div>
            <div style="font-size: 12px; color: #6b7280; margin-top: 2px">
              日志文件：{{ diagModal.logPath || '-' }}
            </div>
          </div>
          <div class="row" style="gap: 6px">
            <button class="btn mini" :disabled="diagModal.testing" @click="runPrfSelfTest">
              {{ diagModal.testing ? '测速中...' : '测速 PRF' }}
            </button>
            <button class="btn mini" :disabled="diagModal.loading" @click="loadDiagLogs">刷新</button>
            <button class="btn mini" @click="copyDiagLogs">{{ diagModal.copied ? '已复制' : '复制日志' }}</button>
            <button class="btn mini" @click="diagModal.open = false">✕</button>
          </div>
        </div>
        <div class="row-wrap" style="padding: 10px 16px; border-bottom: 1px solid #e5e7eb; gap: 8px">
          <span class="badge" :class="{ off: !diagModal.prf?.healthy || diagModal.prf?.backend === 'python' }">
            PRF 后端：{{ diagModal.prf?.backend || 'unknown' }}
            ({{ diagModal.prf?.healthy ? '正常' : '已降级' }})
          </span>
          <span v-if="diagModal.prfTest" class="badge" :class="{ off: !diagModal.prfTest.ok || diagModal.prfTest.roundtrip_ms > 500 }">
            加解密实测：{{ diagModal.prfTest.ok ? `${diagModal.prfTest.roundtrip_ms} ms` : `失败 (${diagModal.prfTest.error})` }}
          </span>
        </div>
        <div class="modal-body" style="padding: 12px 16px">
          <pre class="log-pre">{{ diagModal.lines.length ? diagModal.lines.join('\n') : '暂无日志输出' }}</pre>
          <template v-if="diagModal.crashLines.length">
            <div style="font-size: 12px; font-weight: 600; color: #b91c1c; margin: 12px 0 6px">crash.log（最近记录）</div>
            <pre class="log-pre">{{ diagModal.crashLines.join('\n') }}</pre>
          </template>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup>
import { computed, onMounted, onUnmounted, ref } from 'vue'
import TrendModal from './components/TrendModal.vue'
import BuyPriceModal from './components/BuyPriceModal.vue'
import SourcingTab from './components/SourcingTab.vue'
import DeepSeekTab from './components/DeepSeekTab.vue'
import StickyHScroll from './components/StickyHScroll.vue'

const activeTab = ref('brand')

const auth = ref({ logged_in: false, phone: '', user_id: '' })
const loginMode = ref('sms')
const phone = ref('')
const smsCode = ref('')
const password = ref('')
const smsCooldown = ref(0)
const smsBusy = ref(false)
const authBusy = ref(false)
const authMsg = ref('')
const authOk = ref(true)
const deviceBusy = ref(false)
const deviceLabel = computed(() => {
  const a = auth.value
  if (!a.device_model) return '尚未生成'
  const name = a.device_model_name
  const base = `${a.device_brand || ''} ${name || a.device_model}`.trim()
  const trait = name && name !== a.device_model ? ` (${a.device_model})` : ''
  const ver = a.android_version ? ` · Android ${a.android_version}` : ''
  return `${base}${trait}${ver}`
})

const skSourceLabel = computed(() => ({
  mint: 'SK 已在线铸造',
  none: 'SK 未就绪',
}[auth.value.device_sk_source] || 'SK 已就绪'))

const brandInput = ref('')
const brands = ref([])
const categories = ref([])
const selectedCatIds = ref([])
const catBusy = ref(false)
const catMsg = ref('')
const catOk = ref(true)

const settings = ref({
  custom_keywords: [],
  request_gap_seconds: 3.0,
  max_pages_per_query: 2,
  max_products_per_query: 40,
})
const customKeywordsText = ref('')

const settingsMsg = ref('')
const settingsOk = ref(true)

const task = ref(null)
const products = ref([])
const clearingProducts = ref(false)
const searchFilter = ref('')
const includeCustom = ref(false)
const activeProduct = ref(null)
const buyPriceProduct = ref(null)

let pollTimer = null
let smsTimer = null

const isRunning = computed(() => task.value && (task.value.status === 'running' || task.value.status === 'paused'))
const progressPct = computed(() => {
  if (!task.value || !task.value.total_steps) return 0
  return Math.min(100, Math.round((task.value.done_steps / task.value.total_steps) * 100))
})
const fmtPrice = (v) => (v === null || v === undefined ? '-' : `¥${Number(v).toFixed(2)}`)

function sparkPoints(p) {
  if (p.trend_points && p.trend_points.length >= 2) return p.trend_points
  const ch = p.channels || {}
  const pts = []
  if (p.product_price) pts.push({ price: p.product_price })
  if (p.sale_price) pts.push({ price: p.sale_price })
  if (ch.normal_price) pts.push({ price: ch.normal_price })
  if (ch.normal_income) pts.push({ price: ch.normal_income })
  if (ch.lightning_price) pts.push({ price: ch.lightning_price })
  if (ch.lightning_income) pts.push({ price: ch.lightning_income })
  return pts
}

async function api(url, opts = {}) {
  const res = await fetch(url, opts)
  try {
    return await res.json()
  } catch {
    throw new Error(`服务无响应（HTTP ${res.status}），请查看日志`)
  }
}

async function refreshAuth() {
  auth.value = await api('/api/auth/status')
}

async function sendSms() {
  authMsg.value = ''
  smsBusy.value = true
  try {
    const data = await api('/api/auth/sms/send', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ phone: phone.value }),
    })
    authOk.value = !!data.ok
    authMsg.value = data.msg || (data.ok ? '验证码已发送' : '发送失败')
    if (data.ok) {
      smsCooldown.value = 60
      clearInterval(smsTimer)
      smsTimer = setInterval(() => {
        smsCooldown.value -= 1
        if (smsCooldown.value <= 0) clearInterval(smsTimer)
      }, 1000)
    }
  } catch (e) {
    authOk.value = false
    authMsg.value = `发送验证码失败：${e?.message || e}`
  } finally {
    smsBusy.value = false
  }
}

async function doSmsLogin() {
  authBusy.value = true
  authMsg.value = ''
  try {
    const data = await api('/api/auth/login/sms', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ phone: phone.value, code: smsCode.value }),
    })
    authOk.value = !!data.ok
    authMsg.value = data.msg || ''
    if (data.status) auth.value = data.status
  } catch (e) {
    authOk.value = false
    authMsg.value = `登录请求失败：${e?.message || e}`
  } finally {
    authBusy.value = false
  }
}

async function doPwdLogin() {
  authBusy.value = true
  authMsg.value = ''
  try {
    const data = await api('/api/auth/login/pwd', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ phone: phone.value, password: password.value }),
    })
    authOk.value = !!data.ok
    authMsg.value = data.msg || ''
    if (data.status) auth.value = data.status
  } catch (e) {
    authOk.value = false
    authMsg.value = `登录请求失败：${e?.message || e}`
  } finally {
    authBusy.value = false
  }
}

async function handleLogout() {
  auth.value = await api('/api/auth/logout', { method: 'POST' })
}

async function resetDevice() {
  if (!window.confirm('重建设备身份会退出当前登录，并生成全新的 uuid/oaid/指纹与 SK。确定继续？')) return
  deviceBusy.value = true
  authMsg.value = ''
  try {
    const data = await api('/api/auth/device/reset', { method: 'POST' })
    authOk.value = !!data.ok
    authMsg.value = data.msg || ''
    if (data.ok) auth.value = data
  } catch (e) {
    authOk.value = false
    authMsg.value = String(e)
  } finally {
    deviceBusy.value = false
  }
}

async function parseBrandText() {
  if (!brandInput.value.trim()) return
  const fd = new FormData()
  fd.append('text', brandInput.value)
  const data = await api('/api/brands/parse', { method: 'POST', body: fd })
  if (data.ok) {
    const merged = new Set([...brands.value, ...data.brands])
    brands.value = [...merged]
    brandInput.value = ''
  }
}

async function uploadBrandFile(e) {
  const file = e.target.files?.[0]
  if (!file) return
  const fd = new FormData()
  fd.append('file', file)
  const data = await api('/api/brands/parse', { method: 'POST', body: fd })
  if (data.ok) {
    const merged = new Set([...brands.value, ...data.brands])
    brands.value = [...merged]
  }
  e.target.value = ''
}

async function fetchCategories() {
  if (!brands.value.length) return
  catBusy.value = true
  catMsg.value = ''
  try {
    const data = await api('/api/brands/categories', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ brand: brands.value[0] }),
    })
    if (data.ok) {
      categories.value = data.categories || []
      selectedCatIds.value = categories.value.length ? [categories.value[0].id] : []
      catOk.value = true
      catMsg.value = `已获取 ${categories.value.length} 个筛选分类`
    } else {
      catOk.value = false
      catMsg.value = data.msg || '获取分类失败'
    }
  } finally {
    catBusy.value = false
  }
}

function toggleCat(id) {
  const idx = selectedCatIds.value.indexOf(id)
  if (idx >= 0) selectedCatIds.value.splice(idx, 1)
  else selectedCatIds.value.push(id)
}

function selectAllCats() {
  selectedCatIds.value = categories.value.map((c) => c.id)
}

async function loadSettings() {
  const data = await api('/api/settings')
  if (data.ok && data.settings) {
    settings.value = data.settings
    customKeywordsText.value = (data.settings.custom_keywords || []).join(', ')
  }
}

async function saveSettings() {
  settingsMsg.value = ''
  const kws = customKeywordsText.value.split(/[,，\n]+/).map((s) => s.trim()).filter(Boolean)
  try {
    const data = await api('/api/settings', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ ...settings.value, custom_keywords: kws }),
    })
    if (data.ok) {
      settings.value = data.settings
      settingsOk.value = true
      settingsMsg.value = '设置已保存'
      setTimeout(() => { settingsMsg.value = '' }, 3000)
    } else {
      settingsOk.value = false
      settingsMsg.value = data.msg || '保存失败'
    }
  } catch (e) {
    settingsOk.value = false
    settingsMsg.value = '保存失败: ' + String(e)
  }
}

async function startTask() {
  const cats = categories.value.filter((c) => selectedCatIds.value.includes(c.id))
  const data = await api('/api/tasks/start', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      brands: brands.value,
      categories: cats,
      request_gap_seconds: Number(settings.value.request_gap_seconds) > 0 ? Number(settings.value.request_gap_seconds) : null,
    }),
  })
  if (data.ok) {
    // 新任务会清空旧核价数据：本地列表同步重置，只显示本次结果。
    products.value = []
    task.value = data.task
    startPolling()
  } else {
    alert(data.msg || '启动任务失败')
  }
}

async function clearProducts() {
  if (clearingProducts.value) return
  if (!confirm('确定清空全部品牌核价数据吗？（历史商品和任务记录都会删除，运行中的任务会停止）')) return
  clearingProducts.value = true
  try {
    const res = await api('/api/products/clear', { method: 'POST' })
    if (res.ok) {
      clearInterval(pollTimer)
      task.value = null
      products.value = []
    } else {
      alert(res.msg || '清空失败')
    }
  } catch (e) {
    alert('清空失败：' + String(e))
  } finally {
    clearingProducts.value = false
  }
}

async function pauseTask() {
  if (!task.value) return
  const res = await api(`/api/tasks/${task.value.id}/pause`, { method: 'POST' })
  if (res.ok && res.task) task.value = res.task
}
async function resumeTask() {
  if (!task.value) return
  const res = await api(`/api/tasks/${task.value.id}/resume`, { method: 'POST' })
  if (res.ok && res.task) task.value = res.task
}
async function stopTask() {
  if (!task.value) return
  const res = await api(`/api/tasks/${task.value.id}/stop`, { method: 'POST' })
  if (res.ok && res.task) task.value = res.task
  clearInterval(pollTimer)
}

function startPolling() {
  clearInterval(pollTimer)
  pollTimer = setInterval(async () => {
    if (!task.value) return
    const res = await api(`/api/tasks/${task.value.id}`)
    if (res.ok) {
      task.value = res.task
      await loadProducts()
      if (!['running', 'paused'].includes(res.task.status)) {
        clearInterval(pollTimer)
      }
    }
  }, 2000)
}

async function loadProducts() {
  const params = new URLSearchParams()
  if (task.value?.id) params.set('task_id', task.value.id)
  if (includeCustom.value) params.set('include_custom', 'true')
  if (searchFilter.value.trim()) params.set('search', searchFilter.value.trim())
  const res = await api(`/api/products?${params.toString()}`)
  if (res.ok) products.value = res.items || []
}

function exportUrl(fmt) {
  const params = new URLSearchParams({ fmt })
  if (task.value?.id) params.set('task_id', task.value.id)
  if (includeCustom.value) params.set('include_custom', 'true')
  return `/api/export?${params.toString()}`
}

const diagModal = ref({
  open: false,
  loading: false,
  testing: false,
  copied: false,
  logPath: '',
  prf: null,
  prfTest: null,
  lines: [],
  crashLines: [],
})

async function loadDiagLogs() {
  diagModal.value.loading = true
  try {
    const res = await api('/api/diagnostics/logs?lines=150')
    if (res.ok) {
      diagModal.value.logPath = res.log_path || ''
      diagModal.value.prf = res.prf || null
      diagModal.value.lines = res.lines || []
      diagModal.value.crashLines = res.crash_lines || []
    }
  } finally {
    diagModal.value.loading = false
  }
}

async function runPrfSelfTest() {
  diagModal.value.testing = true
  try {
    const res = await api('/api/diagnostics/prf')
    diagModal.value.prfTest = res
    diagModal.value.prf = { backend: res.backend, healthy: res.healthy }
  } finally {
    diagModal.value.testing = false
  }
}

async function openDiagModal() {
  diagModal.value.open = true
  diagModal.value.copied = false
  await loadDiagLogs()
}

async function copyDiagLogs() {
  const parts = [
    `PRF: ${JSON.stringify(diagModal.value.prf)}`,
    diagModal.value.prfTest ? `PRF_TEST: ${JSON.stringify(diagModal.value.prfTest)}` : '',
    '--- cprice.log ---',
    ...diagModal.value.lines,
    ...(diagModal.value.crashLines.length ? ['--- crash.log ---', ...diagModal.value.crashLines] : []),
  ].filter(Boolean)
  try {
    await navigator.clipboard.writeText(parts.join('\n'))
    diagModal.value.copied = true
    setTimeout(() => { diagModal.value.copied = false }, 2000)
  } catch {
    // Fallback ignored when clipboard API is unavailable
  }
}

onMounted(async () => {
  await refreshAuth()
  await loadSettings()
  await loadProducts()
})

onUnmounted(() => {
  clearInterval(pollTimer)
  clearInterval(smsTimer)
})
</script>
