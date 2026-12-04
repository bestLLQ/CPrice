<template>
  <div class="modal-mask" @click.self="$emit('close')">
    <div class="modal-box" style="max-width: 820px; max-height: 90vh; overflow-y: auto">
      <div class="row" style="justify-content: space-between; margin-bottom: 12px">
        <strong style="font-size: 15px">销售趋势与渠道价格 · {{ product.title }}</strong>
        <button class="btn" @click="$emit('close')">关闭</button>
      </div>

      <div class="row" style="gap: 16px; margin-bottom: 14px; align-items: flex-start">
        <img
          v-if="product.image_url"
          :src="`/api/image?url=${encodeURIComponent(product.image_url)}`"
          style="width: 100px; height: 100px; object-fit: cover; border-radius: 10px; border: 1px solid #e5e7eb"
        />
        <div style="flex: 1; font-size: 13px; line-height: 1.75">
          <div><b>品牌 / 分类：</b>{{ product.brand }} / {{ product.category }}</div>
          <div><b>SPU / 货号：</b>{{ product.spu_id }} / {{ product.article_number || '-' }}</div>
          <div><b>商品价格(买家售价)：</b>{{ fmtPrice(product.sale_price ?? product.product_price) }}</div>
          <div>
            <b>卖家渠道与到手价：</b>
            <span style="margin-right: 10px">普通发货 <b>{{ fmtPrice(ch.normal_price) }}</b>（到手 <b>{{ fmtPrice(ch.normal_income) }}</b>）</span>
            <span style="margin-right: 10px; color: #0f766e">闪电发货 <b>{{ fmtPrice(ch.lightning_price) }}</b>（到手 <b>{{ fmtPrice(ch.lightning_income) }}</b>）</span>
            <span v-if="ch.instant_price || ch.instant_income" style="color: #6b7280">立即变现 {{ fmtPrice(ch.instant_price) }}（到手 {{ fmtPrice(ch.instant_income) }}）</span>
          </div>
        </div>
      </div>

      <!-- 按日期交互式销售趋势折线图 -->
      <div style="background: #f9fafb; border: 1px solid #e5e7eb; border-radius: 10px; padding: 14px; margin-bottom: 14px; position: relative">
        <div class="row" style="justify-content: space-between; margin-bottom: 8px; font-size: 12px; color: #6b7280; flex-wrap: wrap; gap: 6px">
          <span><b>{{ chartTitle }}</b></span>
          <span v-if="product.trend_avg">
            均价 {{ fmtPrice(product.trend_avg) }} · 最低 {{ fmtPrice(product.trend_min) }} · 最高 {{ fmtPrice(product.trend_max) }}
            <span v-if="product.trend_change_pct !== null" :class="`trend-${product.trend_direction}`">
              ({{ product.trend_change_pct > 0 ? '+' : '' }}{{ product.trend_change_pct }}%)
            </span>
          </span>
        </div>

        <!-- 悬停日期与价格提示条 -->
        <div style="height: 24px; margin-bottom: 4px; font-size: 12px; color: #111827">
          <template v-if="hoverPoint">
            <span style="background: #e6fffb; border: 1px solid #00b8a9; color: #0f766e; padding: 2px 10px; border-radius: 999px; font-weight: 600">
              日期：{{ hoverPoint.date || '-' }} &nbsp;|&nbsp; 价格：{{ fmtPrice(hoverPoint.price) }}
            </span>
          </template>
          <span v-else style="color: #9ca3af">将鼠标移到曲线上可按日期查看具体价格</span>
        </div>

        <svg
          v-if="chartPointsList.length >= 2"
          ref="svgRef"
          width="100%"
          height="230"
          viewBox="0 0 720 230"
          style="display: block; cursor: crosshair"
          @mousemove="onMouseMove"
          @mouseleave="hoverIdx = -1"
        >
          <defs>
            <linearGradient id="cpriceArea" x1="0" y1="0" x2="0" y2="1">
              <stop offset="0%" stop-color="#00b8a9" stop-opacity="0.28" />
              <stop offset="100%" stop-color="#00b8a9" stop-opacity="0.02" />
            </linearGradient>
          </defs>
          <!-- Y 轴网格线 -->
          <line v-for="g in yGrid" :key="g.y" x1="64" :y1="g.y" x2="696" :y2="g.y" stroke="#e5e7eb" stroke-dasharray="4 3" />
          <text v-for="g in yGrid" :key="`t-${g.y}`" x="56" :y="g.y + 4" text-anchor="end" font-size="11" fill="#6b7280">¥{{ g.label }}</text>

          <!-- 阴影 + 折线 -->
          <polygon fill="url(#cpriceArea)" :points="areaPoly" />
          <polyline fill="none" stroke="#00b8a9" stroke-width="2.5" stroke-linejoin="round" stroke-linecap="round" :points="linePoly" />

          <!-- 悬停十字准星 -->
          <line
            v-if="hoverCoord"
            :x1="hoverCoord.x"
            y1="20"
            :x2="hoverCoord.x"
            y2="190"
            stroke="#9ca3af"
            stroke-dasharray="3 3"
          />

          <!-- 数据点与 X 轴日期刻度 -->
          <g v-for="(pt, idx) in coords" :key="idx">
            <circle
              :cx="pt.x"
              :cy="pt.y"
              :r="hoverIdx === idx ? 6 : 3.2"
              :fill="hoverIdx === idx ? '#00b8a9' : '#111827'"
              stroke="#fff"
              stroke-width="1.5"
            />
            <text
              v-if="xTickIndices.has(idx)"
              :x="pt.x"
              y="214"
              text-anchor="middle"
              font-size="10.5"
              fill="#4b5563"
            >{{ shortLabel(pt.date) }}</text>
          </g>
        </svg>
        <div v-else style="text-align: center; padding: 28px; color: #9ca3af">暂无足够价格点位绘制折线图</div>
      </div>

      <!-- 规格/渠道到手价明细表 -->
      <div v-if="skuTable.length">
        <div style="font-size: 13px; font-weight: 600; margin-bottom: 6px">各规格卖家发货渠道与到手价明细</div>
        <div class="table-wrap" style="max-height: 220px; overflow-y: auto; border: 1px solid #e5e7eb; border-radius: 8px">
          <table style="min-width: 600px">
            <thead>
              <tr>
                <th>规格</th>
                <th>普通发货价</th>
                <th>普通到手价</th>
                <th>闪电发货价</th>
                <th>闪电到手价</th>
                <th>立即变现</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="s in skuTable" :key="s.sku_id">
                <td>{{ s.size || s.sku_id }}</td>
                <td>{{ fmtPrice(s.normal_price) }}</td>
                <td><b>{{ fmtPrice(s.normal_income) }}</b></td>
                <td>{{ fmtPrice(s.lightning_price) }}</td>
                <td style="color: #0f766e"><b>{{ fmtPrice(s.lightning_income) }}</b></td>
                <td>{{ fmtPrice(s.instant_price) }} <span v-if="s.instant_income" style="color: #6b7280">({{ fmtPrice(s.instant_income) }})</span></td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup>
import { computed, ref } from 'vue'

const props = defineProps({ product: { type: Object, required: true } })
defineEmits(['close'])

const svgRef = ref(null)
const hoverIdx = ref(-1)

const ch = computed(() => props.product.channels || {})
const skuTable = computed(() => ch.value.sku_table || [])
const fmtPrice = (v) => (v === null || v === undefined ? '-' : `¥${Number(v).toFixed(2)}`)

const chartPointsList = computed(() => {
  const sold = props.product.trend_points || []
  if (sold.length >= 2) return sold
  const fallback = []
  if (props.product.product_price) fallback.push({ date: '参考价', price: props.product.product_price })
  if (props.product.sale_price) fallback.push({ date: '买家售价', price: props.product.sale_price })
  if (ch.value.normal_price) fallback.push({ date: '普通发货', price: ch.value.normal_price })
  if (ch.value.normal_income) fallback.push({ date: '普通到手', price: ch.value.normal_income })
  if (ch.value.lightning_price) fallback.push({ date: '闪电发货', price: ch.value.lightning_price })
  if (ch.value.lightning_income) fallback.push({ date: '闪电到手', price: ch.value.lightning_income })
  return fallback
})

const chartTitle = computed(() => {
  const sold = props.product.trend_points || []
  return sold.length >= 2
    ? `按日期价格趋势折线图（共 ${sold.length} 个点位）`
    : '价格结构折线图（该款暂无近期成交记录，展示当前各价格对比）'
})

const bounds = computed(() => {
  const vals = chartPointsList.value.map((p) => Number(p.price))
  if (!vals.length) return { min: 0, max: 100 }
  const min = Math.min(...vals)
  const max = Math.max(...vals)
  const pad = (max - min) * 0.1 || Math.max(1, min * 0.05)
  return { min: Math.max(0, min - pad), max: max + pad }
})

const yGrid = computed(() => {
  const { min, max } = bounds.value
  const step = (max - min) / 3
  return [0, 1, 2, 3].map((i) => ({
    y: 190 - (i / 3) * 170,
    label: Math.round(min + step * i),
  }))
})

const coords = computed(() => {
  const arr = chartPointsList.value
  if (arr.length < 2) return []
  const { min, max } = bounds.value
  const span = max - min || 1
  return arr.map((p, i) => ({
    ...p,
    x: 68 + (i / (arr.length - 1)) * 622,
    y: 190 - ((Number(p.price) - min) / span) * 170,
  }))
})

const linePoly = computed(() => coords.value.map((c) => `${c.x.toFixed(1)},${c.y.toFixed(1)}`).join(' '))
const areaPoly = computed(() => {
  if (!coords.value.length) return ''
  const first = coords.value[0]
  const last = coords.value[coords.value.length - 1]
  return `${first.x.toFixed(1)},190 ${linePoly.value} ${last.x.toFixed(1)},190`
})

const xTickIndices = computed(() => {
  const n = coords.value.length
  const set = new Set()
  if (n <= 6) {
    for (let i = 0; i < n; i++) set.add(i)
    return set
  }
  const ticks = 6
  for (let i = 0; i < ticks; i++) {
    set.add(Math.round((i / (ticks - 1)) * (n - 1)))
  }
  return set
})

const hoverCoord = computed(() => (hoverIdx.value >= 0 ? coords.value[hoverIdx.value] : null))
const hoverPoint = computed(() => (hoverIdx.value >= 0 ? chartPointsList.value[hoverIdx.value] : null))

function onMouseMove(e) {
  if (!svgRef.value || !coords.value.length) return
  const rect = svgRef.value.getBoundingClientRect()
  const relX = ((e.clientX - rect.left) / rect.width) * 720
  let best = 0
  let bestDist = Infinity
  for (let i = 0; i < coords.value.length; i++) {
    const d = Math.abs(coords.value[i].x - relX)
    if (d < bestDist) {
      bestDist = d
      best = i
    }
  }
  hoverIdx.value = best
}

const shortLabel = (s) => {
  const text = String(s || '')
  return text.length > 10 ? text.slice(0, 10) : text
}
</script>
