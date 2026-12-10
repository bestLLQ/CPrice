<template>
  <div class="app-shell">
    <header class="topbar">
      <div class="brand-title">
        <span>CPrice</span>
        <div class="tabs" style="margin: 0 0 0 12px; width: 420px">
          <button class="tab-btn" :class="{ active: activeTab === 'login' }" @click="activeTab = 'login'">用户登录</button>
          <button class="tab-btn" :class="{ active: activeTab === 'sourcing' }" @click="activeTab = 'sourcing'">全站选品找货</button>
          <button class="tab-btn" :class="{ active: activeTab === 'deepseek' }" @click="activeTab = 'deepseek'">验证码 / DeepSeek</button>
        </div>
      </div>
      <div class="row">
        <button
          class="btn mini"
          :class="{ accent: !!savedProxy }"
          title="配置 HTTP / SOCKS5 网络代理"
          @click="openProxyModal"
        >
          {{ savedProxy ? '代理: 已开启' : '代理设置' }}
        </button>
        <button class="btn mini" title="查看运行日志与 PRF 加速状态" @click="openDiagModal">诊断日志</button>
        <span v-if="auth.logged_in" class="badge">
          已登录：{{ auth.phone || auth.user_id }} (UID: {{ auth.user_id }})
        </span>
        <span v-else class="badge off" style="cursor: pointer" @click="activeTab = 'login'">未登录</span>
        <button v-if="auth.logged_in" class="btn" @click="handleLogout">退出登录</button>
      </div>
    </header>

    <!-- 用户登录独立页 -->
    <section v-if="activeTab === 'login'" class="card" style="max-width: 520px; margin: 16px auto">
      <h3>用户登录</h3>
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

      <template v-if="auth.logged_in">
        <div class="msg ok" style="margin-top: 12px">
          当前已登录：<b>{{ auth.phone || auth.user_id }}</b>（UID: {{ auth.user_id }}）
        </div>
        <div class="row" style="margin-top: 12px; gap: 8px">
          <button class="btn primary" style="flex: 1" @click="activeTab = 'sourcing'">前往全站选品找货</button>
          <button class="btn" @click="handleLogout">退出登录</button>
        </div>
      </template>

      <template v-else>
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
      </template>
      <div v-if="authMsg" class="msg" :class="authOk ? 'ok' : 'err'">{{ authMsg }}</div>
    </section>

    <SourcingTab v-if="activeTab === 'sourcing'" />
    <DeepSeekTab v-if="activeTab === 'deepseek'" />

    <!-- 代理配置弹窗 -->
    <div v-if="proxyModal.open" class="modal-mask" @click.self="proxyModal.open = false">
      <div class="modal" style="width: 560px">
        <div class="modal-head">
          <div>
            <div style="font-weight: 600; font-size: 15px">网络代理设置</div>
            <div style="font-size: 12px; color: #6b7280; margin-top: 2px">
              留空则直连；支持 http:// / https:// / socks5:// / socks5h://（可带账号密码）
            </div>
          </div>
          <button class="btn mini" @click="proxyModal.open = false">✕</button>
        </div>
        <div class="modal-body" style="padding: 16px">
          <div class="field">
            <label>代理地址</label>
            <input
              v-model="proxyModal.input"
              type="text"
              placeholder="例如：http://127.0.0.1:7890 或 socks5h://user:pass@1.2.3.4:1080"
            />
          </div>
          <div class="row" style="gap: 8px; margin-top: 12px">
            <button class="btn primary" :disabled="proxyModal.saving" @click="saveProxySetting">
              {{ proxyModal.saving ? '保存中...' : '保存设置' }}
            </button>
            <button class="btn" :disabled="proxyModal.testing" @click="testProxySetting">
              {{ proxyModal.testing ? '测试中...' : '测试连通' }}
            </button>
            <button class="btn" :disabled="proxyModal.saving" @click="clearProxySetting">清空直连</button>
          </div>
          <div v-if="proxyModal.msg" class="msg" :class="proxyModal.ok ? 'ok' : 'err'" style="margin-top: 12px">
            {{ proxyModal.msg }}
          </div>
        </div>
      </div>
    </div>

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
import SourcingTab from './components/SourcingTab.vue'
import DeepSeekTab from './components/DeepSeekTab.vue'

const activeTab = ref('sourcing')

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

let smsTimer = null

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

const savedProxy = ref('')
const proxyModal = ref({
  open: false,
  input: '',
  saving: false,
  testing: false,
  msg: '',
  ok: true,
})

async function loadProxySetting() {
  try {
    const res = await api('/api/settings')
    if (res.ok && res.settings) {
      savedProxy.value = String(res.settings.proxy || '').trim()
    }
  } catch {
    // ignore startup fetch error
  }
}

async function openProxyModal() {
  await loadProxySetting()
  proxyModal.value.input = savedProxy.value
  proxyModal.value.msg = ''
  proxyModal.value.open = true
}

async function saveProxySetting() {
  proxyModal.value.saving = true
  proxyModal.value.msg = ''
  try {
    const val = proxyModal.value.input.trim()
    const res = await api('/api/settings', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ proxy: val }),
    })
    if (res.ok) {
      savedProxy.value = String(res.settings?.proxy || '').trim()
      proxyModal.value.ok = true
      proxyModal.value.msg = savedProxy.value ? `已保存代理：${savedProxy.value}` : '已切换为直连'
    } else {
      proxyModal.value.ok = false
      proxyModal.value.msg = res.msg || '保存失败'
    }
  } catch (e) {
    proxyModal.value.ok = false
    proxyModal.value.msg = `保存失败：${e?.message || e}`
  } finally {
    proxyModal.value.saving = false
  }
}

async function clearProxySetting() {
  proxyModal.value.input = ''
  await saveProxySetting()
}

async function testProxySetting() {
  proxyModal.value.testing = true
  proxyModal.value.msg = ''
  try {
    const res = await api('/api/settings/proxy/test', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ proxy: proxyModal.value.input.trim() }),
    })
    proxyModal.value.ok = !!res.ok
    proxyModal.value.msg = res.msg || (res.ok ? '连通成功' : '连通失败')
  } catch (e) {
    proxyModal.value.ok = false
    proxyModal.value.msg = `测试失败：${e?.message || e}`
  } finally {
    proxyModal.value.testing = false
  }
}

onMounted(async () => {
  await Promise.all([refreshAuth(), loadProxySetting()])
})

onUnmounted(() => {
  clearInterval(smsTimer)
})
</script>
