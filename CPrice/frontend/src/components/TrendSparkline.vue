<template>
  <svg v-if="points && points.length >= 2" :width="w" :height="h" :viewBox="`0 0 ${w} ${h}`">
    <polygon :fill="fillColor" :points="areaPoints" />
    <polyline
      fill="none"
      :stroke="strokeColor"
      stroke-width="2"
      stroke-linecap="round"
      stroke-linejoin="round"
      :points="polyPoints"
    />
  </svg>
  <span v-else style="color: #9ca3af; font-size: 12px">暂无曲线</span>
</template>

<script setup>
import { computed } from 'vue'

const props = defineProps({
  points: { type: Array, default: () => [] },
  direction: { type: String, default: 'flat' },
})

const w = 112
const h = 32

const strokeColor = computed(() => {
  if (props.direction === 'up') return '#ef4444'
  if (props.direction === 'down') return '#10b981'
  return '#00b8a9'
})

const fillColor = computed(() => {
  if (props.direction === 'up') return 'rgba(239, 68, 68, 0.12)'
  if (props.direction === 'down') return 'rgba(16, 185, 129, 0.12)'
  return 'rgba(0, 184, 169, 0.12)'
})

const coords = computed(() => {
  const vals = props.points.map((p) => Number(p.price)).filter((n) => !Number.isNaN(n))
  if (vals.length < 2) return []
  const min = Math.min(...vals)
  const max = Math.max(...vals)
  const span = max - min || 1
  return vals.map((v, i) => ({
    x: (i / (vals.length - 1)) * (w - 4) + 2,
    y: h - 3 - ((v - min) / span) * (h - 6),
  }))
})

const polyPoints = computed(() => coords.value.map((c) => `${c.x.toFixed(1)},${c.y.toFixed(1)}`).join(' '))
const areaPoints = computed(() => {
  if (!coords.value.length) return ''
  const first = coords.value[0]
  const last = coords.value[coords.value.length - 1]
  return `${first.x.toFixed(1)},${h} ${polyPoints.value} ${last.x.toFixed(1)},${h}`
})
</script>
