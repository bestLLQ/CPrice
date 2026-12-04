<template>
  <div class="modal-mask" @click.self="$emit('close')">
    <div class="modal-box" style="max-width: 760px; max-height: 90vh; overflow-y: auto">
      <div class="row" style="justify-content: space-between; margin-bottom: 12px">
        <strong style="font-size: 15px">购买价与发货渠道 · {{ product.title }}</strong>
        <button class="btn" @click="$emit('close')">关闭</button>
      </div>

      <div v-if="loading" style="text-align: center; padding: 36px; color: #6b7280">
        正在查询尺码规格与购买渠道报价...
      </div>
      <div v-else-if="errMsg" class="msg err">{{ errMsg }}</div>
      <template v-else>
        <div v-if="skus.length" style="margin-bottom: 14px">
          <div style="font-size: 12px; color: #6b7280; margin-bottom: 6px">
            尺码 / 规格（共 {{ skus.length }} 个，点击切换查看对应购买价）
          </div>
          <div class="row-wrap" style="max-height: 150px; overflow-y: auto">
            <button
              v-for="s in skus"
              :key="s.sku_id"
              class="chip"
              :class="{ selected: s.sku_id === selectedSkuId }"
              style="cursor: pointer"
              @click="loadBuyPrices(s.sku_id)"
            >
              {{ s.size }}
              <span v-if="s.price" style="color: #6b7280">¥{{ Number(s.price).toFixed(0) }}</span>
            </button>
          </div>
        </div>

        <div>
          <div style="font-size: 13px; font-weight: 600; margin-bottom: 8px">
            买家购买价渠道（有什么展示什么）
          </div>
          <div v-if="!channels.length" style="text-align: center; padding: 24px; color: #9ca3af; background: #f9fafb; border-radius: 8px">
            当前规格暂无可用购买渠道报价
          </div>
          <div v-else class="table-wrap" style="border: 1px solid #e5e7eb; border-radius: 8px">
            <table>
              <thead>
                <tr>
                  <th>发货渠道 / 类型</th>
                  <th>购买价</th>
                  <th>活动价</th>
                  <th>预计时效</th>
                  <th>说明</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="(c, idx) in channels" :key="idx">
                  <td>
                    <b>{{ c.name }}</b>
                    <span v-if="c.trade_type_text && c.trade_type_text !== c.name" style="font-size: 11px; color: #6b7280; margin-left: 6px">
                      ({{ c.trade_type_text }})
                    </span>
                  </td>
                  <td><b style="color: #111827">{{ fmtPrice(c.price) }}</b></td>
                  <td>{{ fmtPrice(c.active_price) }}</td>
                  <td>{{ c.arrival || '-' }}</td>
                  <td style="font-size: 12px; color: #6b7280">{{ c.additive_desc || '-' }}</td>
                </tr>
              </tbody>
            </table>
          </div>
        </div>
      </template>
    </div>
  </div>
</template>

<script setup>
import { onMounted, ref } from 'vue'

const props = defineProps({ product: { type: Object, required: true } })
defineEmits(['close'])

const loading = ref(true)
const errMsg = ref('')
const skus = ref([])
const selectedSkuId = ref(0)
const channels = ref([])

const fmtPrice = (v) => (v === null || v === undefined ? '-' : `¥${Number(v).toFixed(2)}`)

async function loadBuyPrices(skuId = 0) {
  loading.value = true
  errMsg.value = ''
  try {
    const q = skuId ? `?sku_id=${skuId}` : ''
    const res = await fetch(`/api/products/${props.product.spu_id}/buy-prices${q}`)
    const data = await res.json()
    if (!data.ok) {
      errMsg.value = data.msg || '查询购买价失败'
      return
    }
    skus.value = data.skus || []
    selectedSkuId.value = data.selected_sku_id || 0
    channels.value = data.channels || []
  } catch (e) {
    errMsg.value = String(e)
  } finally {
    loading.value = false
  }
}

onMounted(() => loadBuyPrices(0))
</script>
