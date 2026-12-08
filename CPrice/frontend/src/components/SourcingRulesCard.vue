<template>
  <section class="card">
    <h3>找货车型规则 & 综合评分权重</h3>
    <p class="hint">三种车型的判定阈值（全站选品找货页生效，改完保存后下次扫描按新规则打标）。</p>
    <div class="rule-group">
      <div class="rule-title">🚗 车1 断层车：国内库存少 + 卖得快</div>
      <div class="row">
        <div class="field" style="flex: 1">
          <label>国内(普通/闪电任一)库存 ≤ (件)</label>
          <input v-model.number="rules.break_stock_max" type="number" min="0" />
        </div>
        <div class="field" style="flex: 1">
          <label>近100件成交耗时 ≤ (小时)</label>
          <input v-model.number="rules.break_sold_hours_max" type="number" min="0" />
        </div>
      </div>
    </div>
    <div class="rule-group">
      <div class="rule-title">🚗 车2 闪普价差车：闪电/普通购买价差大且高价侧有成交</div>
      <div class="row">
        <div class="field" style="flex: 1">
          <label>闪普价差 ≥ (%)</label>
          <input v-model.number="rules.lightning_gap_pct_min" type="number" min="0" max="95" />
        </div>
        <div class="field" style="flex: 1">
          <label>高价侧近 N 天内有成交</label>
          <input v-model.number="rules.lightning_deal_days" type="number" min="0" />
        </div>
      </div>
    </div>
    <div class="rule-group">
      <div class="rule-title">🚗 车3 码数断层车：目标码比相邻码便宜且库存少</div>
      <div class="row">
        <div class="field" style="flex: 1">
          <label>低于相邻码均价 ≥ (%)</label>
          <input v-model.number="rules.size_dip_pct_min" type="number" min="0" max="95" />
        </div>
        <div class="field" style="flex: 1">
          <label>国内库存 ≤ (件)</label>
          <input v-model.number="rules.size_dip_stock_max" type="number" min="0" />
        </div>
      </div>
    </div>
    <div class="rule-group">
      <div class="rule-title">综合评分权重（价差 / 销量 / 库存稀缺 / 安全边际）</div>
      <div class="row">
        <div class="field" style="flex: 1">
          <label>价差</label>
          <input v-model.number="weights.spread" type="number" min="0" max="100" />
        </div>
        <div class="field" style="flex: 1">
          <label>销量</label>
          <input v-model.number="weights.sales" type="number" min="0" max="100" />
        </div>
        <div class="field" style="flex: 1">
          <label>库存</label>
          <input v-model.number="weights.stock" type="number" min="0" max="100" />
        </div>
        <div class="field" style="flex: 1">
          <label>安全边际</label>
          <input v-model.number="weights.safety" type="number" min="0" max="100" />
        </div>
      </div>
      <p class="hint" style="margin: 4px 0 0">按比例加权（不必凑100）。安全边际 = 近100件最低成交价 − 当前扫货价。</p>
    </div>
    <button class="btn primary" style="width: 100%" :disabled="busy" @click="save">
      {{ busy ? '保存中...' : '保存找货规则' }}
    </button>
    <div v-if="msg" class="msg" :class="ok ? 'ok' : 'err'">{{ msg }}</div>
  </section>
</template>

<script setup>
import { onMounted, ref } from 'vue'

const rules = ref({
  break_stock_max: 1,
  break_sold_hours_max: 720,
  lightning_gap_pct_min: 20,
  lightning_deal_days: 7,
  size_dip_pct_min: 20,
  size_dip_stock_max: 4,
})
const weights = ref({ spread: 40, sales: 30, stock: 20, safety: 10 })
const busy = ref(false)
const msg = ref('')
const ok = ref(true)

function flash(text, good) {
  ok.value = good
  msg.value = text
  setTimeout(() => { msg.value = '' }, 5000)
}

onMounted(async () => {
  try {
    const res = await fetch('/api/settings')
    const data = await res.json()
    if (data.ok && data.settings?.sourcing_rules) rules.value = { ...rules.value, ...data.settings.sourcing_rules }
    if (data.ok && data.settings?.sourcing_score_weights) weights.value = { ...weights.value, ...data.settings.sourcing_score_weights }
  } catch { /* 用默认值 */ }
})

async function save() {
  busy.value = true
  msg.value = ''
  try {
    const res = await fetch('/api/settings', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ sourcing_rules: rules.value, sourcing_score_weights: weights.value }),
    })
    const data = await res.json()
    if (data.ok) {
      if (data.settings?.sourcing_rules) rules.value = { ...rules.value, ...data.settings.sourcing_rules }
      if (data.settings?.sourcing_score_weights) weights.value = { ...weights.value, ...data.settings.sourcing_score_weights }
      flash('找货规则已保存，下次扫描生效', true)
    } else {
      flash(data.msg || '保存失败', false)
    }
  } catch (e) {
    flash('保存失败: ' + String(e), false)
  } finally {
    busy.value = false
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
.rule-group {
  border: 1px solid #e5e7eb;
  border-radius: 8px;
  padding: 10px 12px;
  margin-bottom: 10px;
}
.rule-title {
  font-size: 13px;
  font-weight: 600;
  margin-bottom: 8px;
}
</style>
