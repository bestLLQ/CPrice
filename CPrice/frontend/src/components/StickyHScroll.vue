<template>
  <div class="sticky-hscroll-host">
    <div ref="contentRef" class="table-wrap" @scroll="onContentScroll">
      <slot />
    </div>
    <div
      v-show="overflowing"
      ref="barRef"
      class="sticky-xbar"
      title="横向拖动查看表格更多列"
      @scroll="onBarScroll"
    >
      <div class="sticky-xbar-inner" :style="{ width: `${scrollWidth}px` }"></div>
    </div>
  </div>
</template>

<script setup>
import { nextTick, onMounted, onUnmounted, onUpdated, ref } from 'vue'

const contentRef = ref(null)
const barRef = ref(null)
const scrollWidth = ref(0)
const overflowing = ref(false)

let syncingFrom = ''
let ro = null

function measure() {
  const el = contentRef.value
  if (!el) return
  scrollWidth.value = el.scrollWidth
  overflowing.value = el.scrollWidth > el.clientWidth + 2
  if (barRef.value && barRef.value.scrollLeft !== el.scrollLeft) {
    barRef.value.scrollLeft = el.scrollLeft
  }
}

function onContentScroll() {
  if (syncingFrom === 'bar') return
  const el = contentRef.value
  const bar = barRef.value
  if (!el || !bar) return
  syncingFrom = 'content'
  bar.scrollLeft = el.scrollLeft
  requestAnimationFrame(() => {
    syncingFrom = ''
  })
}

function onBarScroll() {
  if (syncingFrom === 'content') return
  const el = contentRef.value
  const bar = barRef.value
  if (!el || !bar) return
  syncingFrom = 'bar'
  el.scrollLeft = bar.scrollLeft
  requestAnimationFrame(() => {
    syncingFrom = ''
  })
}

onMounted(() => {
  nextTick(measure)
  if (typeof ResizeObserver !== 'undefined' && contentRef.value) {
    ro = new ResizeObserver(measure)
    ro.observe(contentRef.value)
    if (contentRef.value.firstElementChild) {
      ro.observe(contentRef.value.firstElementChild)
    }
  }
  window.addEventListener('resize', measure)
})

onUpdated(() => {
  nextTick(measure)
})

onUnmounted(() => {
  if (ro) ro.disconnect()
  window.removeEventListener('resize', measure)
})
</script>
