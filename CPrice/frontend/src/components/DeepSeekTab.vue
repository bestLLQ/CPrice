<template>
  <div class="grid-2">
    <div>
      <section class="card">
        <h3>DeepSeek 识图设置（485 验证码）</h3>
        <p class="hint">
          每次请求遇到 485 设备验证时会自动过码并重试，<b>固定最多 3 次</b>。
          滑块 / 旋转题走本地识别；<b>识图选择题（顺序点选）与识图拖动题</b>在本地识别不确定时调用
          DeepSeek 多模态兜底。启用后请在下方填写 API Key。
        </p>
        <div class="field">
          <label class="row" style="gap: 6px; cursor: pointer">
            <input v-model="cfg.enabled" type="checkbox" />
            启用 DeepSeek 识图兜底
          </label>
        </div>
        <div class="field">
          <label>API Key</label>
          <input v-model="cfg.api_key" type="password" placeholder="sk-..." autocomplete="off" />
        </div>
        <div class="field">
          <label>Base URL</label>
          <input v-model="cfg.base_url" type="text" placeholder="https://api.deepseek.com" />
        </div>
        <div class="row">
          <div class="field" style="flex: 1">
            <label>模型（需支持图片输入）</label>
            <input v-model="cfg.model" type="text" placeholder="deepseek-flash" />
          </div>
          <div class="field" style="width: 130px">
            <label>超时(秒)</label>
            <input v-model.number="cfg.timeout" type="number" min="5" max="120" />
          </div>
        </div>
        <div class="row">
          <button class="btn primary" style="flex: 1" :disabled="busy" @click="save">
            {{ busy ? '保存中...' : '保存设置' }}
          </button>
          <button class="btn" :disabled="testing" @click="test">
            {{ testing ? '测试中...' : '测试连通' }}
          </button>
        </div>
        <div v-if="msg" class="msg" :class="ok ? 'ok' : 'err'">{{ msg }}</div>
      </section>
    </div>
    <div>
      <section class="card">
        <h3>自动过码说明</h3>
        <ul class="hint-list">
          <li>登录发短信 / 提交登录遇到 485：自动过码后重发，最多 3 次。</li>
          <li>检索、核价、选品等所有业务请求遇到 485：自动过码后重放原请求，每个请求最多 3 次，仍失败则报错，不会无限重试。</li>
          <li>滑块（type 0/1）、旋转（type 2）：本地 CV 识别，不消耗 DeepSeek 额度。</li>
          <li>顺序点选（type 3）：本地 OCR + 分类，不确定时用 DeepSeek 读出提示词并给出点击顺序。</li>
          <li>识别拖动（type 5）：本地 CV 打分，不确定时用 DeepSeek 从候选图中选出目标。</li>
          <li>过码过程与结果会写入运行日志（右上角「诊断日志」可查看），截图保存在数据目录 captcha_runs/。</li>
          <li>需要本机安装 Playwright Chromium：<code>python -m playwright install chromium</code>。</li>
        </ul>
      </section>
      <SourcingRulesCard />
    </div>
  </div>
</template>

<script setup>
import { onMounted, ref } from 'vue'
import SourcingRulesCard from './SourcingRulesCard.vue'

const cfg = ref({
  enabled: false,
  api_key: '',
  base_url: 'https://api.deepseek.com',
  model: 'deepseek-flash',
  timeout: 20,
})
const busy = ref(false)
const testing = ref(false)
const msg = ref('')
const ok = ref(true)

async function api(url, opts = {}) {
  const res = await fetch(url, opts)
  try {
    return await res.json()
  } catch {
    throw new Error(`服务无响应（HTTP ${res.status}）`)
  }
}

function flash(text, good) {
  ok.value = good
  msg.value = text
  setTimeout(() => { msg.value = '' }, 5000)
}

onMounted(async () => {
  try {
    const data = await api('/api/settings')
    if (data.ok && data.settings?.deepseek) {
      cfg.value = { ...cfg.value, ...data.settings.deepseek }
    }
  } catch (e) {
    flash('读取设置失败: ' + String(e), false)
  }
})

async function save() {
  busy.value = true
  msg.value = ''
  try {
    const data = await api('/api/settings', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ deepseek: cfg.value }),
    })
    if (data.ok) {
      if (data.settings?.deepseek) cfg.value = { ...cfg.value, ...data.settings.deepseek }
      flash('DeepSeek 设置已保存', true)
    } else {
      flash(data.msg || '保存失败', false)
    }
  } catch (e) {
    flash('保存失败: ' + String(e), false)
  } finally {
    busy.value = false
  }
}

async function test() {
  testing.value = true
  msg.value = ''
  try {
    const data = await api('/api/deepseek/test', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(cfg.value),
    })
    flash(data.msg || (data.ok ? '连通正常' : '连通失败'), !!data.ok)
  } catch (e) {
    flash('测试失败: ' + String(e), false)
  } finally {
    testing.value = false
  }
}
</script>

<style scoped>
.hint {
  font-size: 12px;
  color: #6b7280;
  line-height: 1.7;
  margin: 0 0 12px;
}
.hint-list {
  font-size: 13px;
  color: #4b5563;
  line-height: 1.9;
  padding-left: 18px;
  margin: 0;
}
.hint-list code {
  background: #f3f4f6;
  padding: 1px 5px;
  border-radius: 4px;
  font-size: 12px;
}
</style>
