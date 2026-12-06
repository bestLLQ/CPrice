<template>
  <div>
    <!-- 顶部三大模式 + 扫描控制 -->
    <section class="card">
      <div class="row" style="justify-content: space-between; flex-wrap: wrap; gap: 10px; margin-bottom: 12px">
        <div class="tabs" style="margin: 0; width: 420px; max-width: 100%">
          <button class="tab-btn" :class="{ active: mode === 'overseas' }" :disabled="isRunning" @click="mode = 'overseas'">
            1. 海外找货
          </button>
          <button class="tab-btn" :class="{ active: mode === 'domestic' }" :disabled="isRunning" @click="mode = 'domestic'">
            2. 国内找货
          </button>
        </div>
        <div class="row">
          <button class="btn" @click="loadItems">刷新列表</button>
          <button class="btn danger" :disabled="clearing || !rawItems.length" @click="clearData">
            {{ clearing ? '清空中...' : '清空数据' }}
          </button>
        </div>
      </div>

      <fieldset :disabled="isRunning" style="border: 0; padding: 0; margin: 0">
        <div class="row-wrap" style="gap: 10px; align-items: flex-end">
          <div style="flex: 2; min-width: 220px">
            <label style="display: block; font-size: 12px; color: #6b7280; margin-bottom: 4px">
              全站搜索关键词 / 品牌 / 货号
            </label>
            <input v-model="keyword" type="text" placeholder="如：始祖鸟 外套 / DD1391-100（货号只取该款）" @keyup.enter="startScan" />
            <div v-if="isArticleNo" style="font-size: 11px; color: #0f766e; margin-top: 3px">
              货号模式：只精确匹配「{{ keyword.trim() }}」这一款，不受扫描款数限制
            </div>
          </div>
          <div style="width: 110px">
            <label style="display: block; font-size: 12px; color: #6b7280; margin-bottom: 4px">最低价(元)</label>
            <input v-model.number="minPrice" type="number" placeholder="如 2000" />
          </div>
          <div style="width: 110px">
            <label style="display: block; font-size: 12px; color: #6b7280; margin-bottom: 4px">最高价(元)</label>
            <input v-model.number="maxPrice" type="number" placeholder="不限" />
          </div>
          <div style="width: 95px" :title="isArticleNo ? '货号模式下忽略此限制' : ''">
            <label style="display: block; font-size: 12px; color: #6b7280; margin-bottom: 4px">扫描款数</label>
            <input v-model.number="maxSpus" type="number" min="1" max="60" :disabled="isArticleNo" :style="isArticleNo ? 'opacity: 0.45' : ''" />
          </div>
          <div style="width: 95px">
            <label style="display: block; font-size: 12px; color: #6b7280; margin-bottom: 4px">每款尺码数</label>
            <input v-model.number="maxSkus" type="number" min="1" max="15" />
          </div>
          <div style="width: 130px" title="每个上游请求之间的间隔。越小越快，但太小容易触发风控(403)。建议 2~3 秒">
            <label style="display: block; font-size: 12px; color: #6b7280; margin-bottom: 4px">请求间隔(秒)</label>
            <input v-model.number="reqGap" type="number" step="0.5" min="0.5" max="10" />
          </div>
        </div>
      </fieldset>

      <div class="row" style="margin-top: 12px; gap: 8px">
        <button class="btn primary" :disabled="!keyword.trim() || isRunning" @click="startScan">
          {{ isRunning ? '扫描分析中...' : '开始扫描找货' }}
        </button>
        <span style="font-size: 11px; color: #9ca3af; align-self: center">
          间隔 {{ reqGap }}s ≈ 每请求 {{ Math.max(1.2, reqGap * 0.5).toFixed(1) }}s · 调小更快但易触发风控
        </span>
        <button v-if="task && task.status === 'running'" class="btn" @click="pauseScan">暂停</button>
        <button v-if="task && task.status === 'paused'" class="btn accent" @click="resumeScan">继续</button>
        <button v-if="isRunning" class="btn danger" @click="stopScan">停止</button>
        <span v-if="task" style="font-size: 12px; color: #6b7280; margin-left: 8px">
          状态：<b>{{ task.status }}</b> · 已扫 {{ task.done_spus }}/{{ task.total_spus }} 款 · 明细 {{ task.found_rows }} 条
          <template v-if="task.current_title"> · 当前：{{ task.current_title }}</template>
        </span>
      </div>
      <div v-if="task" class="progress-bar">
        <div class="progress-fill" :style="{ width: `${progressPct}%` }"></div>
      </div>
      <div v-if="task && task.error_msg" class="msg err">{{ task.error_msg }}</div>
    </section>

    <!-- 多维即时筛选器 -->
    <section class="card">
      <div class="row" style="justify-content: space-between; margin-bottom: 10px">
        <h3 style="margin: 0">实时组合筛选（已命中 {{ filteredItems.length }} / {{ rawItems.length }} 条）</h3>
        <button class="btn" style="padding: 4px 10px; font-size: 12px" @click="resetFilters">重置筛选</button>
      </div>

      <!-- 海外渠道/国家筛选 -->
      <div v-if="mode === 'overseas'" class="row-wrap" style="margin-bottom: 10px">
        <span style="font-size: 12px; color: #6b7280">海外渠道：</span>
        <button
          v-for="r in regionOptions"
          :key="r"
          class="chip"
          :class="{ selected: fRegions.includes(r) }"
          style="cursor: pointer"
          @click="toggleArr(fRegions, r)"
        >{{ r }}</button>
      </div>

      <!-- 快捷信号按钮 -->
      <div class="row-wrap" style="margin-bottom: 10px">
        <span style="font-size: 12px; color: #6b7280">快捷机会：</span>
        <button class="chip" :class="{ selected: f30dLow }" style="cursor: pointer" @click="f30dLow = !f30dLow">近30天最低价</button>
        <button class="chip" :class="{ selected: f180dLow }" style="cursor: pointer" @click="f180dLow = !f180dLow">近180天最低价</button>
        <button class="chip" :class="{ selected: f24hMatch }" style="cursor: pointer" @click="f24hMatch = !f24hMatch">24小时内匹配成功(还价)</button>
        <button class="chip" :class="{ selected: fLowStock }" style="cursor: pointer" @click="fLowStock = !fLowStock">当前仅剩1-2件</button>
        <button class="chip" :class="{ selected: fLightningGap }" style="cursor: pointer" @click="fLightningGap = !fLightningGap">闪普价差(≥100)</button>
        <button class="chip" :class="{ selected: fSizeDip }" style="cursor: pointer" @click="fSizeDip = !fSizeDip">尺码凹陷断层</button>
        <button class="chip" :class="{ selected: fSold18h }" style="cursor: pointer" @click="fSold18h = !fSold18h">100件≤18小时</button>
      </div>

      <!-- 数值阈值筛选 -->
      <div class="row-wrap" style="gap: 10px">
        <div style="width: 125px">
          <label style="display: block; font-size: 11px; color: #6b7280">海外库存 ≤ (件)</label>
          <input v-model.number="fMaxOverseasStock" type="number" min="0" placeholder="如 3" />
        </div>
        <div style="width: 125px">
          <label style="display: block; font-size: 11px; color: #6b7280">国内库存 ≤ (件)</label>
          <input v-model.number="fMaxDomStock" type="number" min="0" placeholder="如 3" />
        </div>
        <div style="width: 135px">
          <label style="display: block; font-size: 11px; color: #6b7280">100件耗时 ≤ (小时)</label>
          <input v-model.number="fMaxSoldHours" type="number" min="1" placeholder="如 18" />
        </div>
        <div style="width: 125px">
          <label style="display: block; font-size: 11px; color: #6b7280" title="海外(按地区)/闪电/还价任一板块价差达标即通过">最小价差 ≥ (元)</label>
          <input v-model.number="fMinSpread" type="number" placeholder="如 200" />
        </div>
        <div style="width: 125px">
          <label style="display: block; font-size: 11px; color: #6b7280" title="海外(按地区)/闪电/还价任一板块利润率达标即通过">最小利润率 ≥ (%)</label>
          <input v-model.number="fMinProfitPct" type="number" placeholder="如 10" />
        </div>
        <div style="width: 135px">
          <label style="display: block; font-size: 11px; color: #6b7280">售完涨价 ≥ (元)</label>
          <input v-model.number="fMinJump" type="number" placeholder="如 50" />
        </div>
      </div>
    </section>

    <!-- 选品结果表 -->
    <section class="card">
      <div class="row" style="justify-content: space-between; flex-wrap: wrap; gap: 8px; margin-bottom: 10px">
        <div style="font-weight: 600">
          选品结果
          <span style="font-size: 12px; color: #6b7280; font-weight: 400">
            共 {{ filteredItems.length }} 条（筛选前 {{ rawItems.length }} 条，{{ uniqueSpus }} 个 SPU）
          </span>
        </div>
        <div class="row">
          <button
            class="btn primary"
            :disabled="refreshingHistory || !rawItems.length"
            :title="`一键获取当前列表全部 ${uniqueSpus} 个 SPU 的近100件销量与历史价格`"
            @click="refreshHistory()"
          >
            {{ refreshingHistory ? '获取销量/历史价中...' : `获取全部销量/历史价（${uniqueSpus} 个SPU）` }}
          </button>
          <a class="btn" :href="exportUrl" target="_blank">导出找货 Excel</a>
        </div>
      </div>
      <StickyHScroll>
        <table class="sourcing-table">
          <thead>
            <tr>
              <th class="col-img">图片</th>
              <th class="col-product">商品 / 尺码 / 机会信号</th>
              <th class="col-overseas">海外渠道 & 1/2/3名排位</th>
              <th class="col-domestic">国内普通 / 闪电 / 立即变现</th>
              <th class="col-ranks">国内1/2/3名 & 库存</th>
              <th class="col-bargain">
                <div>推荐还价 & 快速匹配</div>
                <select
                  v-model="fMatchWindow"
                  title="按预计匹配时长筛选；「24小时内匹配成功」= 官方文案明确24小时内（含预计1天）匹配成功"
                  :style="'margin-top: 4px; font-size: 11px; font-weight: normal; padding: 2px 4px; max-width: 130px;' + (fMatchWindow !== 'all' ? 'border-color: #15803d; color: #15803d; font-weight: 600;' : '')"
                >
                  <option value="all">匹配时长：全部</option>
                  <option value="le24">✅ 24小时内匹配成功</option>
                  <option value="gt24">超过24小时</option>
                  <option value="unknown">无匹配信息</option>
                </select>
              </th>
              <th class="col-spread" title="卖出基准统一为闪电到手价，购买价与到手价的价差越高越好">价差 / 利润率（vs闪电到手）/ 售完涨</th>
              <th class="col-sales">100件销量 & 历史高低</th>
              <th class="col-actions">操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-if="!filteredItems.length">
              <td colspan="9" style="text-align: center; color: #9ca3af; padding: 36px">
                暂无符合当前筛选条件的商品，请输入关键词开始扫描或放宽筛选条件
              </td>
            </tr>
            <tr v-for="r in filteredItems" :key="`${r.spu_id}-${r.sku_id}`">
              <td class="col-img">
                <img
                  v-if="r.image_url"
                  class="thumb"
                  :src="`/api/image?url=${encodeURIComponent(r.image_url)}`"
                  loading="lazy"
                />
                <div class="article-box">
                  <div>主货号：<b>{{ r.article_number || '-' }}</b></div>
                  <div v-for="(a, i) in (r.article_numbers || [])" :key="i" class="aux-no">辅{{ i + 1 }}：{{ a }}</div>
                </div>
              </td>
              <td class="col-product">
                <div style="font-weight: 600">{{ r.title }}</div>
                <div style="font-size: 12px; color: #4b5563; margin-top: 2px">
                  尺码：<b>{{ r.size }}</b> · SPU: {{ r.spu_id }}
                </div>
                <div class="row-wrap" style="margin-top: 4px; gap: 4px">
                  <span v-for="sig in (r.signals || [])" :key="sig" class="badge" style="font-size: 11px">{{ sig }}</span>
                </div>
              </td>
              <td class="col-overseas nw">
                <div v-if="r.overseas_price">
                  <span class="badge" style="background: #eff6ff; color: #1d4ed8">{{ r.overseas_channel || (r.overseas_regions || []).join('/') }}</span>
                  <div style="margin-top: 3px">
                    最低 <b>{{ fmtPrice(r.overseas_price) }}</b>
                    <span v-if="r.overseas_2nd" style="font-size: 11px; color: #6b7280">
                      · 次低 {{ fmtPrice(r.overseas_2nd) }} (+{{ (r.overseas_2nd - r.overseas_price).toFixed(0) }})
                    </span>
                  </div>
                  <div v-if="r.overseas_3rd" style="font-size: 11px; color: #6b7280">
                    第3名 {{ fmtPrice(r.overseas_3rd) }} (+{{ (r.overseas_3rd - r.overseas_price).toFixed(0) }})
                  </div>
                  <div style="font-size: 11px; color: #b91c1c">
                    海外库存：<b>{{ r.overseas_stock !== null && r.overseas_stock !== undefined ? `${r.overseas_stock}件` : '充足/未知' }}</b>
                  </div>
                </div>
                <span v-else style="color: #9ca3af; font-size: 12px">无海外渠道 / 库存0</span>
              </td>
              <td class="col-domestic nw" style="font-size: 12px; line-height: 1.6">
                <div>普通：{{ fmtPrice(r.dom_normal_price) }} · 到手 <b>{{ fmtPrice(r.dom_normal_income) }}</b></div>
                <div style="color: #0f766e">闪电：{{ fmtPrice(r.dom_lightning_price) }} · 到手 <b>{{ fmtPrice(r.dom_lightning_income) }}</b></div>
                <div style="color: #6b7280">立即变现到手：<b>{{ fmtPrice(r.dom_instant_income) }}</b></div>
              </td>
              <td class="col-ranks nw" style="font-size: 12px; line-height: 1.6">
                <div>
                  第1件 <b>{{ fmtPrice(r.dom_buy_1st) }}</b>
                  <span v-if="r.dom_buy_2nd"> / 第2件 {{ fmtPrice(r.dom_buy_2nd) }}</span>
                  <span v-if="r.dom_buy_3rd"> / 第3件 {{ fmtPrice(r.dom_buy_3rd) }}</span>
                </div>
                <div style="color: #b91c1c">
                  国内库存：<b>{{ r.domestic_stock !== null && r.domestic_stock !== undefined ? `${r.domestic_stock}件` : '充足/未知' }}</b>
                </div>
                <div v-if="r.lightning_normal_gap" style="color: #0f766e">闪普价差：¥{{ r.lightning_normal_gap }}</div>
                <div v-if="r.size_dip_gap" style="color: #d97706">尺码凹陷：-¥{{ r.size_dip_gap }}</div>
              </td>
              <td class="col-bargain" style="font-size: 12px; line-height: 1.6">
                <div v-if="r.bargain_suggest">
                  推荐还价：<b class="trend-up">{{ fmtPrice(r.bargain_suggest) }}</b>
                </div>
                <div v-if="r.bargain_suggest && r.dom_buy_1st" style="color: #0f766e">
                  较第1件省 ¥{{ (r.dom_buy_1st - r.bargain_suggest).toFixed(0) }}
                </div>
                <div v-if="r.is_24h_match">
                  <span class="badge" style="background: #dcfce7; color: #15803d" :title="r.bargain_estimate || ''">✅ 24小时内匹配成功</span>
                </div>
                <div v-else-if="r.match_hours !== null && r.match_hours !== undefined">
                  <span class="badge off" :title="r.bargain_estimate || ''">
                    预计 {{ r.match_hours }} 小时匹配
                  </span>
                </div>
                <div v-else-if="r.bargain_estimate">
                  <span class="badge off">{{ r.bargain_estimate }}</span>
                </div>
                <div v-if="!r.bargain_suggest" style="color: #9ca3af">-</div>
              </td>
              <td class="col-spread nw" style="font-size: 12px; line-height: 1.6" title="卖出基准=闪电到手价，价差越高越好">
                <div v-if="r.eu_spread !== null && r.eu_spread !== undefined" :title="`${r.overseas_region_label || '海外'}购买价 ${fmtPrice(r.eu_buy_price)}${r.overseas_channel ? '（' + r.overseas_channel + '）' : ''} vs 闪电到手 ${fmtPrice(r.dom_lightning_income)}`">
                  {{ r.overseas_region_label || '海外' }}：<b :class="r.eu_spread > 0 ? 'trend-up' : 'trend-down'">{{ r.eu_spread > 0 ? '+' : '' }}¥{{ r.eu_spread }}</b>
                  <span style="color: #6b7280">({{ r.eu_profit_pct }}%)</span>
                </div>
                <div v-else style="color: #9ca3af">海外：-</div>
                <div v-if="r.lightning_spread !== null && r.lightning_spread !== undefined" :title="`闪电购买价 ${fmtPrice(r.dom_lightning_buy_price)} vs 闪电到手 ${fmtPrice(r.dom_lightning_income)}`">
                  闪电：<b :class="r.lightning_spread > 0 ? 'trend-up' : 'trend-down'">{{ r.lightning_spread > 0 ? '+' : '' }}¥{{ r.lightning_spread }}</b>
                  <span style="color: #6b7280">({{ r.lightning_profit_pct }}%)</span>
                </div>
                <div v-else style="color: #9ca3af">闪电：-</div>
                <div v-if="r.bargain_spread !== null && r.bargain_spread !== undefined" :title="`推荐还价 ${fmtPrice(r.bargain_suggest)} vs 闪电到手 ${fmtPrice(r.dom_lightning_income)}`">
                  还价：<b :class="r.bargain_spread > 0 ? 'trend-up' : 'trend-down'">{{ r.bargain_spread > 0 ? '+' : '' }}¥{{ r.bargain_spread }}</b>
                  <span style="color: #6b7280">({{ r.bargain_profit_pct }}%)</span>
                </div>
                <div v-else style="color: #9ca3af">还价：-</div>
                <div v-if="r.next_price_jump" style="color: #b91c1c" :title="`同渠道第1件卖完后第2件的涨幅${r.overseas_region_label ? '（' + r.overseas_region_label + '渠道）' : ''}`">
                  售完涨：<b>+¥{{ r.next_price_jump }}</b>
                </div>
              </td>
              <td class="col-sales nw" style="font-size: 12px; line-height: 1.6">
                <div>近{{ r.sold_count || 0 }}件：<b>{{ r.sold_100_text || '-' }}</b></div>
                <div v-if="r.sold_100_hours !== null" style="color: #6b7280">约 {{ r.sold_100_hours }} 小时</div>
                <div>历史最高：<b>{{ fmtPrice(r.hist_max) }}</b></div>
                <div style="color: #6b7280">历史最低：{{ fmtPrice(r.hist_min) }}</div>
                <div style="color: #6b7280">历史均价：{{ fmtPrice(r.hist_avg) }}</div>
              </td>
              <td class="col-actions">
                <div class="row" style="gap: 4px; flex-wrap: nowrap">
                  <button
                    class="btn mini"
                    :disabled="refreshingHistory"
                    title="刷新该商品的近100件销量与历史价格"
                    @click="refreshHistory(r.spu_id)"
                  >↻</button>
                  <button class="btn mini primary" title="查看近100件成交明细" @click="openSoldModal(r)">查看</button>
                </div>
              </td>

            </tr>
          </tbody>
        </table>
      </StickyHScroll>
    </section>

    <!-- 近100件成交明细弹窗 -->
    <div v-if="soldModal.open" class="modal-mask" @click.self="closeSoldModal">
      <div class="modal">
        <div class="modal-head">
          <div style="min-width: 0">
            <div style="font-weight: 600; font-size: 15px">
              近{{ soldModal.records.length || 100 }}件成交明细
              <span style="color: #6b7280; font-weight: 400; font-size: 12px">
                SPU {{ soldModal.spuId }}<template v-if="soldModal.skuId"> · 尺码 {{ soldModal.size || soldModal.skuId }}</template>
              </span>
            </div>
            <div style="font-size: 12px; color: #6b7280; margin-top: 2px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap">
              {{ soldModal.title }}
            </div>
          </div>
          <button class="btn mini" title="关闭" @click="closeSoldModal">✕</button>
        </div>

        <div v-if="soldModal.loading" class="modal-body" style="text-align: center; color: #9ca3af; padding: 48px">
          正在获取近100件成交数据...
        </div>
        <div v-else-if="soldModal.error" class="modal-body" style="text-align: center; color: #b91c1c; padding: 48px">
          {{ soldModal.error }}
        </div>
        <template v-else>
          <div class="row-wrap" style="padding: 12px 16px; border-bottom: 1px solid #e5e7eb; gap: 8px">
            <span class="badge">共 {{ soldModal.records.length }} 件</span>
            <span class="badge">第100件：{{ soldModal.sold_100_text || '-' }}</span>
            <span v-if="soldModal.sold_100_hours !== null" class="badge">约 {{ soldModal.sold_100_hours }} 小时</span>
            <span class="badge">历史最高 {{ fmtPrice(soldModal.hist_max) }}</span>
            <span class="badge">历史最低 {{ fmtPrice(soldModal.hist_min) }}</span>
            <span class="badge">历史均价 {{ fmtPrice(soldModal.hist_avg) }}</span>
            <span class="badge">近30天最低 {{ fmtPrice(soldModal.low_30d) }}</span>
          </div>

          <div style="padding: 10px 16px 0">
            <div style="display: flex; justify-content: space-between; font-size: 12px; color: #6b7280; margin-bottom: 4px">
              <span>近180天价格趋势（{{ soldModal.trend.length }} 个点）</span>
              <span>
                区间 {{ fmtPrice(trendMin) }} ~ {{ fmtPrice(trendMax) }}
              </span>
            </div>
            <svg v-if="soldModal.trend.length" viewBox="0 0 600 80" preserveAspectRatio="none" style="width: 100%; height: 80px; display: block">
              <polyline :points="trendPoints" fill="none" stroke="#2563eb" stroke-width="1.5" stroke-linejoin="round" />
            </svg>
            <div v-else style="color: #9ca3af; font-size: 12px; padding: 8px 0">无价格趋势数据</div>
          </div>

          <div class="modal-body">
            <table style="min-width: 640px">
              <thead>
                <tr>
                  <th style="width: 44px">#</th>
                  <th style="width: 100px">成交价</th>
                  <th>规格</th>
                  <th style="width: 150px">成交时间</th>
                  <th style="width: 90px">订单类型</th>
                  <th style="width: 120px">买家</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="rec in soldModal.records" :key="rec.idx">
                  <td style="color: #6b7280">{{ rec.idx }}</td>
                  <td><b>{{ fmtPrice(rec.price) }}</b></td>
                  <td style="max-width: 280px">{{ rec.spec || rec.size }}</td>
                  <td>
                    {{ rec.time_text || '-' }}
                    <div style="font-size: 11px; color: #9ca3af">{{ rec.create_time }}</div>
                  </td>
                  <td>{{ rec.order_type }}</td>
                  <td>
                    <div class="row" style="gap: 6px; flex-wrap: nowrap">
                      <img
                        v-if="rec.avatar"
                        class="avatar"
                        :src="`/api/image?url=${encodeURIComponent(rec.avatar)}`"
                        loading="lazy"
                        @error="rec.avatar = ''"
                      />
                      <span v-else class="avatar-fallback">{{ (rec.user || '?').slice(0, 1) }}</span>
                      <span>{{ rec.user }}</span>
                    </div>
                  </td>
                </tr>
                <tr v-if="!soldModal.records.length">
                  <td colspan="6" style="text-align: center; color: #9ca3af; padding: 24px">
                    该规格暂无成交明细
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
        </template>
      </div>
    </div>
  </div>
</template>

<script setup>
import { computed, onMounted, onUnmounted, ref } from 'vue'
import StickyHScroll from './StickyHScroll.vue'

const mode = ref('overseas')
const keyword = ref('')
// 与后端 looks_like_article_number 同规则：单词、无中文、含数字的字母数字串(≥4位)。
const isArticleNo = computed(() => /^(?=.*\d)[A-Za-z0-9][A-Za-z0-9._/-]{3,}$/.test(keyword.value.trim()))
const minPrice = ref(null)
const maxPrice = ref(null)
const maxSpus = ref(10)
const maxSkus = ref(5)
const reqGap = ref(3)

const task = ref(null)
const rawItems = ref([])
const refreshingHistory = ref(false)
const clearing = ref(false)
const soldModal = ref({ open: false, loading: false, error: '', spuId: 0, skuId: 0, size: '', title: '', records: [], trend: [] })
let pollTimer = null

// Filters
const regionOptions = ['欧洲', '香港', '韩国', '日本', '加拿大', '美国', '保税直发', '全球购']
const fRegions = ref([])
const f30dLow = ref(false)
const f180dLow = ref(false)
const f24hMatch = ref(false)
// 「推荐还价 & 快速匹配」列内筛选：all / le24(24小时内匹配成功) / gt24 / unknown
const fMatchWindow = ref('all')
const fLowStock = ref(false)
const fLightningGap = ref(false)
const fSizeDip = ref(false)
const fSold18h = ref(false)
const fMaxOverseasStock = ref(null)
const fMaxDomStock = ref(null)
const fMaxSoldHours = ref(null)
const fMinSpread = ref(null)
const fMinProfitPct = ref(null)
const fMinJump = ref(null)

const isRunning = computed(() => task.value && (task.value.status === 'running' || task.value.status === 'paused'))
const progressPct = computed(() => {
  if (!task.value || !task.value.total_spus) return 0
  return Math.min(100, Math.round((task.value.done_spus / task.value.total_spus) * 100))
})
const exportUrl = computed(() => (task.value?.id ? `/api/sourcing/export?task_id=${task.value.id}` : '/api/sourcing/export'))
const uniqueSpus = computed(() => new Set(rawItems.value.map((r) => r.spu_id).filter(Boolean)).size)
const trendMin = computed(() => (soldModal.value.trend.length ? Math.min(...soldModal.value.trend.map((p) => p.price)) : null))
const trendMax = computed(() => (soldModal.value.trend.length ? Math.max(...soldModal.value.trend.map((p) => p.price)) : null))
const trendPoints = computed(() => {
  const pts = soldModal.value.trend
  if (!pts.length) return ''
  const prices = pts.map((p) => p.price)
  const min = Math.min(...prices)
  const max = Math.max(...prices)
  const span = max - min || 1
  return pts
    .map((p, i) => {
      const x = pts.length > 1 ? (i / (pts.length - 1)) * 600 : 300
      const y = 72 - ((p.price - min) / span) * 64
      return `${x.toFixed(1)},${y.toFixed(1)}`
    })
    .join(' ')
})
const fmtPrice = (v) => (v === null || v === undefined ? '-' : `¥${Number(v).toFixed(2)}`)

function toggleArr(arr, val) {
  const i = arr.indexOf(val)
  if (i >= 0) arr.splice(i, 1)
  else arr.push(val)
}

function resetFilters() {
  fRegions.value = []
  f30dLow.value = false
  f180dLow.value = false
  f24hMatch.value = false
  fMatchWindow.value = 'all'
  fLowStock.value = false
  fLightningGap.value = false
  fSizeDip.value = false
  fSold18h.value = false
  fMaxOverseasStock.value = null
  fMaxDomStock.value = null
  fMaxSoldHours.value = null
  fMinSpread.value = null
  fMinProfitPct.value = null
  fMinJump.value = null
}

const filteredItems = computed(() => {
  return rawItems.value.filter((r) => {
    if (fRegions.value.length) {
      const regs = r.overseas_regions || []
      if (!fRegions.value.some((fr) => regs.includes(fr))) return false
    }
    if (f30dLow.value && !r.is_30d_low) return false
    if (f180dLow.value && !r.is_180d_low) return false
    if (f24hMatch.value && !r.is_24h_match) return false
    if (fMatchWindow.value === 'le24' && !r.is_24h_match) return false
    if (fMatchWindow.value === 'gt24' && !(r.match_hours !== null && r.match_hours !== undefined && r.match_hours > 24)) return false
    if (fMatchWindow.value === 'unknown' && !(r.match_hours === null || r.match_hours === undefined)) return false
    if (fLowStock.value) {
      const ds = r.domestic_stock
      const os = r.overseas_stock
      const hitDom = ds !== null && ds !== undefined && ds <= 2
      const hitOs = os !== null && os !== undefined && os <= 2
      if (!hitDom && !hitOs) return false
    }
    if (fLightningGap.value && !(r.lightning_normal_gap && r.lightning_normal_gap >= 100)) return false
    if (fSizeDip.value && !(r.size_dip_gap && r.size_dip_gap >= 100)) return false
    if (fSold18h.value && !(r.sold_100_hours !== null && r.sold_100_hours <= 18)) return false

    if (fMaxOverseasStock.value !== null && fMaxOverseasStock.value !== '') {
      if (r.overseas_stock === null || r.overseas_stock === undefined || r.overseas_stock > Number(fMaxOverseasStock.value)) return false
    }
    if (fMaxDomStock.value !== null && fMaxDomStock.value !== '') {
      if (r.domestic_stock === null || r.domestic_stock === undefined || r.domestic_stock > Number(fMaxDomStock.value)) return false
    }
    if (fMaxSoldHours.value !== null && fMaxSoldHours.value !== '') {
      if (r.sold_100_hours === null || r.sold_100_hours > Number(fMaxSoldHours.value)) return false
    }
    if (fMinSpread.value !== null && fMinSpread.value !== '') {
      if (r.spread === null || r.spread < Number(fMinSpread.value)) return false
    }
    if (fMinProfitPct.value !== null && fMinProfitPct.value !== '') {
      if (r.profit_pct === null || r.profit_pct < Number(fMinProfitPct.value)) return false
    }
    if (fMinJump.value !== null && fMinJump.value !== '') {
      if (r.next_price_jump === null || r.next_price_jump < Number(fMinJump.value)) return false
    }
    return true
  })
})

async function api(url, opts = {}) {
  const res = await fetch(url, opts)
  return res.json()
}

async function startScan() {
  const data = await api('/api/sourcing/start', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      mode: mode.value,
      keyword: keyword.value.trim(),
      max_spus: maxSpus.value,
      max_skus_per_spu: maxSkus.value,
      min_price: minPrice.value === '' ? null : minPrice.value,
      max_price: maxPrice.value === '' ? null : maxPrice.value,
      request_gap_seconds: Number(reqGap.value) > 0 ? Number(reqGap.value) : null,
    }),
  })
  if (data.ok) {
    // 新扫描会清空旧数据：本地列表/任务同步重置，只显示本次结果。
    rawItems.value = []
    task.value = data.task
    startPolling()
  } else {
    alert(data.msg || '启动找货失败')
  }
}

async function clearData() {
  if (clearing.value) return
  if (!confirm('确定清空全部找货数据吗？（历史明细和任务记录都会删除，运行中的扫描会停止）')) return
  clearing.value = true
  try {
    const res = await api('/api/sourcing/clear', { method: 'POST' })
    if (res.ok) {
      clearInterval(pollTimer)
      task.value = null
      rawItems.value = []
    } else {
      alert(res.msg || '清空失败')
    }
  } catch (e) {
    alert('清空失败：' + e.message)
  } finally {
    clearing.value = false
  }
}

async function pauseScan() {
  if (!task.value) return
  const res = await api(`/api/sourcing/tasks/${task.value.id}/pause`, { method: 'POST' })
  if (res.ok && res.task) task.value = res.task
}
async function resumeScan() {
  if (!task.value) return
  const res = await api(`/api/sourcing/tasks/${task.value.id}/resume`, { method: 'POST' })
  if (res.ok && res.task) task.value = res.task
}
async function stopScan() {
  if (!task.value) return
  const res = await api(`/api/sourcing/tasks/${task.value.id}/stop`, { method: 'POST' })
  if (res.ok && res.task) task.value = res.task
  clearInterval(pollTimer)
}

function startPolling() {
  clearInterval(pollTimer)
  pollTimer = setInterval(async () => {
    if (!task.value) return
    const res = await api(`/api/sourcing/tasks/${task.value.id}`)
    if (res.ok) {
      task.value = res.task
      await loadItems()
      if (!['running', 'paused'].includes(res.task.status)) clearInterval(pollTimer)
    }
  }, 2000)
}

async function refreshHistory(spuId = null) {
  if (refreshingHistory.value) return
  refreshingHistory.value = true
  try {
    const params = new URLSearchParams()
    if (task.value?.id) params.set('task_id', task.value.id)
    if (spuId) params.set('spu_id', spuId)
    const q = params.toString() ? `?${params}` : ''
    const res = await api(`/api/sourcing/items/refresh-history${q}`, { method: 'POST' })
    if (res.ok) {
      const updated = res.items || []
      if (updated.length) {
        const key = (r) => `${r.task_id || ''}-${r.spu_id}-${r.sku_id}`
        const map = new Map(updated.map((r) => [key(r), r]))
        rawItems.value = rawItems.value.map((r) => map.get(key(r)) || r)
      }
      alert(spuId
        ? `已获取 SPU ${spuId} 的销量/历史价（更新 ${res.updated || 0} 条）`
        : `已获取全部数据：${res.updated || 0} 条记录（${res.spus || 0} 个 SPU）`)
    } else {
      alert(res.msg || '获取失败')
    }
  } catch (e) {
    alert('获取失败：' + e.message)
  } finally {
    refreshingHistory.value = false
  }
}

async function openSoldModal(r) {
  const skuId = Number(r.sku_id || 0)
  soldModal.value = {
    open: true, loading: true, error: '', spuId: r.spu_id, skuId, size: r.size || '',
    title: r.title || '', records: [], trend: [],
  }
  try {
    const res = await api(`/api/sourcing/sold-history?spu_id=${r.spu_id}&sku_id=${skuId}`)
    if (!res.ok) throw new Error(res.msg || '获取失败')
    soldModal.value = {
      open: true, loading: false, error: '',
      spuId: r.spu_id, skuId, size: r.size || '', title: r.title || '',
      records: res.records || [], trend: res.trend || [],
      sold_100_text: res.sold_100_text, sold_100_hours: res.sold_100_hours,
      hist_max: res.hist_max, hist_min: res.hist_min, hist_avg: res.hist_avg,
      low_30d: res.low_30d,
    }
  } catch (e) {
    soldModal.value.loading = false
    soldModal.value.error = '获取成交明细失败：' + e.message
  }
}

function closeSoldModal() {
  soldModal.value.open = false
}

function onEsc(e) {
  if (e.key === 'Escape' && soldModal.value.open) closeSoldModal()
}

async function loadItems() {
  const q = task.value?.id ? `?task_id=${task.value.id}` : ''
  const res = await api(`/api/sourcing/items${q}`)
  if (res.ok) rawItems.value = res.items || []
}

function onFocus() {
  // 窗口重新获得焦点时刷新列表，避免显示补全前的旧数据（如推荐还价为空）
  if (!isRunning.value && !refreshingHistory.value) loadItems()
}

onMounted(async () => {
  loadItems()
  window.addEventListener('keydown', onEsc)
  window.addEventListener('focus', onFocus)
  try {
    const res = await api('/api/settings')
    if (res.ok && res.settings?.request_gap_seconds) reqGap.value = Number(res.settings.request_gap_seconds)
  } catch { /* 用默认值 */ }
})
onUnmounted(() => {
  clearInterval(pollTimer)
  window.removeEventListener('keydown', onEsc)
  window.removeEventListener('focus', onFocus)
})
</script>
