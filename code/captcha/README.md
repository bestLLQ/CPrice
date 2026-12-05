# 得物验证码独立模块

本目录把验证码相关能力从 `得物/` 中拆出来，支持：

| `type` | 题目 | 处理方式 |
| --- | --- | --- |
| `0` / `1` | 横向滑块 | OpenCV/Pillow 求缺口，真实 Chromium 页面拖动，用页面载荷重封同源 `d` |
| `2` | 旋转题 | 环/盘色度剖面求相对角，真实页面拖动，用页面载荷重封同源 `d` |
| `3` | 顺序点选题 | Vision OCR 提示词，Vision 分类六宫格 + EfficientNet 兜底，真实页面点击出 `d/token/pts` |
| `5` | 识别拖动题 | 提示图与候选图 CV 匹配，低置信可选多模态兜底，真实页面拖出 `d` 并提交 `pc/pn` |

`--type` 只是 `app_call` 的请求提示，实际题型由服务端 485 会话决定；服务端
可能把 `--type 5` 降成其他题型。显式传空 `--session` 会直接报错，不会回退去
发送短信。

纯 Python 负责识别和坐标计算；拖动由
`https://davstatic.dewu.com/captcha.html` 的真实页面完成。滑块/旋转题默认用页面
捕获的 `xys/data/trace/x/width` 重封同源 `d`：页面 VM 的 `d` 在无头 Chromium 下
会因环境探针不足被判“请求已过期/请求异常”，而同源离线 `d` 已在两个号码上实弹
返回 `code=1`。`--d-source page` 可强制使用页面 `d`，`offline` 可强制离线重封。

## 快速开始

推荐解释器（已装 `cv2/numpy/Pillow/playwright/Crypto/unicorn`）：

```bash
PY=/Users/llq/开发/Miniconda/miniconda3/envs/get-money/bin/python3
```

有 `sk`、设备画像，并希望自动完成 `sendCaptcha -> app_call -> 识别 -> app_verify`：

```bash
$PY -m captcha \
  --sk "$DEWU_SK" \
  --phone 13284546646 \
  --device device.json \
  --attempts 1 \
  --workdir captcha_runs
```

已经有 485 返回的 `sessionId` 时，不要再发短信：

```bash
$PY -m captcha --session '<485 sessionId>' --sk "$DEWU_SK" --device device.json
```

已有一次 `app_call` 响应文件时，可完全离线只生成并检查 `d`/明文：

```bash
$PY -m captcha \
  --response app_call.json \
  --sk "$DEWU_SK" \
  --no-submit --json --out captcha_runs/offline.json
```

默认 JSON 会把明文 `d` 替换成 `<N chars>`。确实要调试原始 `d` 时加 `--full-d`。

默认使用页面内合成触摸（比 CDP 逐点注入更接近真机）。滑块默认约 117 个
`sld` 点、2 秒左右；旋转题与页面 `xys` 同源，约 20 点、0.5 秒左右、
`k=111ms`、抬手 74ms、`dgyro` 首个时间等于 `sld` 起点；识别拖动题约
185 点、2 秒左右。
滑块默认走两段轨迹（先拖约 66%，停 236ms，再从滑块原位拖到终点）；单段
用 `--one-stage` 调试，但实弹中单段更容易被风控判“请求异常，请重新校验”。
滑块起手等待 55~90ms、终点停留 80~150ms；旋转起手约 100~120ms、终点约 74ms。
排障时可改回原生触摸，或调整采样密度：

```bash
$PY -m captcha --response app_call.json --sk "$DEWU_SK" --native-drag --no-submit
$PY -m captcha --response app_call.json --sk "$DEWU_SK" \
  --drag-steps 100 --synth-interval-ms 10 --no-submit --json
```

`--drag-steps` 默认值：滑块 `44`、旋转 `36`、识别拖动 `180`；
`--synth-interval-ms` 默认值：滑块 `18ms`、旋转 `6ms`、识别拖动 `9ms`。
滑块会把页面合并后的 `xys` 上采样到 115 个移动点（加 `d/k` 共 117 点），
旋转题直接使用页面 `xys`；若 Chromium 合并触摸事件导致不足 17 个移动点，
只补齐到 17 个（加 `d/k/u` 共 20 点），不再像旧版那样上采样到 36 个。

`captcha/_assets` 内置与线上字节一致的 `captcha.html` / `nyuntu.js`，页面
默认从本地加载这两个固定资源，避免 `davstatic` CDN 偶发断连；需要强制走
线上时设置 `DEWU_CAPTCHA_LOCAL_ASSETS=0`。

## 默认手机号与 485

默认号码是：

```text
13284546646
```

它是最容易稳定触发 HTTP `485` 的历史号码，但 **485 不是手机号单独决定的**。同一号码
是否返回 485 还取决于：

- `sk` 是否仍然有效、是否与当前设备画像匹配；
- `uuid / oaid / iaid / shumeiid` 等设备字段是否来自同一台设备；
- 该号码和该 `sk` 是否处于发送冷却或风控窗口；
- `sendCaptcha` 的 `newSign`、业务信封和请求头是否完整。

因此不要把它理解成“任意 sk 配这个号码必然 485”。最稳的调试顺序是：先用已有
`--response` 跑通识别和 `d` 生成，再用 `--session` 跑 `app_call -> app_verify`，最后才测试
`sendCaptcha`。

## 常见题型的细节

### 横向滑块

- 缺口坐标以 260px 设计图为准，页面缩放后换算成 CSS 像素。
- 拖动距离按 `(gap - piece_alpha_x) * scale` 计算，不再扣 `slideBlock` 初始
  `left=2px`；第一次 `touchmove` 会把它覆盖成相对位移，扣掉反而会短 2px。
- 默认在页面内合成 `TouchEvent`，终点会重复发送几次 `touchmove` 再结束，
  避免 Chromium 合并事件后 `d.xys` 末点偏短。
- `sld` 与页面 `xys` 同源、总时长严格一致；只把合并后的移动点上采样到 115 个，
  保留首个 `touchmove` 的真实起手延迟，不另造另一条轨迹。
- 单段拖动的 `sld` 事件顺序对齐真机：`d -> s -> s -> k -> s ...`，`k` 的
  2~4ms 从后一个 `s` 的时间片里借出，不会额外拉长总时长。
- 缺口坐标用 260px 设计图坐标，页面位移是 `gap * scale`（再减拼图透明边
  `piece_alpha_x`）。真机成功样本里如果出现“先短拖、再重拖”，服务端以最后
  一段拖动为准，不能用整段首尾差反推缺口。
- `c` 字段默认值对齐已知成功样本（`opt=t0-2760`、`reqt=1477`、`rest=115`、
  `vreqt=6`、`vrest=236`、`sqt=1723`），并保证 `sqt > reqt + rest`。
  `dbs/mf/dsb` 默认画像也使用该成功样本；设备 JSON 可逐项覆盖。

### 旋转题

- 底图外环与中心盘在边界处连续，用三通道色度剖面互相关求粗角。
- 页面会让 `rotateBlock` 与 `rotateImg` 反向各转 `x` 度，所以服务端相对角是
  `2*x`；多组半径色度带做圆相关后取圆形中位数，最后按页面语义取最近偶数角，
  降低单条带纹理造成的 1~2° 漂移。`--no-submit --json` 的 `solution.peak`
  可用于判断估角是否可信，偏低时用 `--rel` 覆盖。
- 页面语义是 `rel = 2 * d.x`，拖动距离 = `travel * rel / 360`。
- 视口 `360px` 时页面 `d.width=304`，实际 `travel = 304 - 40 = 264px`；
  `412px` 视口对应 `travel = 316px`。
- 可通过 `--rel` 手动覆盖相对角。识别结果和 `page.xys` 末点应分别落在
  `rel_deg` 与 `dist_css` 附近，可用 `--no-submit --json` 检查。
- `sld` 对齐真机成功样本：`d -> k -> 页面 xys 的 s... -> u`，约 20 点、
  总时长约 `0.5s`，其中 `k=111ms`、`u=74ms`；`k` 可从后续多个移动点按比例
  借时，不会拉长总时长。页面合并事件后不足 17 个移动点时只补齐到 17 个，
  不要上采样到 36 个，否则 `sld` 会明显偏离页面 `d.xys` 的点数。
- 旋转题明文与真机成功样本一致：保留 `d/c`，**不带** `type`；`dgyro` 首个
  时间戳等于 `sld` 首点时间，45 段、总跨度约 0.5 秒。

### 顺序点选题

- 提示条是 `data.image`（页面 `#clickTokenImg`），六宫格是 `data.bgImage`
  （页面 `#clickImg`），格子顺序从左上到右下为 `0..5`。
- 提示文字优先用 macOS Vision OCR；六宫格先用 macOS Vision 分类，再用
  torchvision EfficientNet-B0 的 ImageNet 标签补足，最后按提示词顺序求一个
  “每格最多用一次”的最优分配。Vision 对插画风格图片明显更稳。
- 页面点击后必须把 `token / pts / xys / x / width / data` 一起提交；这类题
  **不带** `sld / dgyro / c`。真实验证返回已到 `code=1 验证成功`。
- OCR 或分类不确定时会要求手动指定。可以跳过 OCR 和模型：

```bash
$PY -m captcha \
  --response app_call_t3.json \
  --sk "$DEWU_SK" \
  --prompt-words 火车,汽车,自行车,马 \
  --click-order 5,2,3,1 \
  --no-submit --json
```

`--click-order` 也可以单独使用；给定提示词时，即使本机没有分类模型权重也能完成点击。

### 识别拖动题

- 提示图是 `data.image`（页面 `#t5TokenImg`）。
- 候选图来自 `data.bgList`。`bgList` 中第一个空值或
  `https://davstatic...` 项是 blank，页面会跳过它渲染候选。
- 提示图/候选图支持裸 base64、`data:` URL、本地路径和 `PIL.Image`；
  页面生成 `d` 时使用真实 DOM 的中心点坐标和合成触摸轨迹。
- 候选 DOM 顺序对应 `Challenge.candidates`，原始 `bgList` 下标保存在
  `Challenge.candidate_source_indices`，结果里的 `bg_index` 可用于排查映射。
- 页面按九宫格中心生成 `pn/pc`，候选拖动到 `#blank` 后由真实 VM 生成 `d`；
  `app_verify` 明文会同时带 `sld/dgyro/c/d` 和 `pc/pn`。
- 识别拖动默认 180 步、9ms 间隔，斜向拖动会生成约 185 个 `sld` 点；
  与滑块共用 `dgyro`、`c`、`dbs` 修正。
- 自动识别不确定时会报 `ImageRecognitionError`，此时用 `--target-index 0-4` 指定候选。

例如：

```bash
$PY -m captcha \
  --response app_call_t5.json \
  --sk "$DEWU_SK" \
  --target-index 2 \
  --no-submit --json
```

### 识别拖动题的多模态兜底

传统 CV 先打分；只有分数不够、候选之间差距太小，才调用多模态模型。默认
`--vlm auto`，CV 置信时完全不发起网络请求。也可以显式控制：

```bash
# 关闭兜底
$PY -m captcha --response app_call_t5.json --sk "$DEWU_SK" --vlm off

# 强制先问多模态（调试/难样本）
$PY -m captcha --response app_call_t5.json --sk "$DEWU_SK" --vlm force
```

配置走环境变量，不要把密钥写进代码或命令行历史：

```bash
export DEEPSEEK_API_KEY='你的 DeepSeek key'
export DEWU_VLM_TIMEOUT=20
```

CLI 也会自动读取本机配置 `~/.config/dewu-captcha/vlm.json`（建议权限
`600`，不要放进项目目录）。可用 `DEWU_VLM_CONFIG` 指向其他本地文件。

DeepSeek 是默认预设，不需要再写地址和模型名，实际请求为
`https://api.deepseek.com/chat/completions`，模型 `deepseek-flash`。它与
普通 CV 一样只在 type5 低置信或 `--vlm force` 时调用。默认关闭 DeepSeek
思考模式，减少延迟和 JSON 被截断的风险；需要时可用
`DEWU_VLM_THINKING=enabled` 打开。先做一次真实冒烟：

```bash
$PY -m captcha --response app_call_t5.json --sk "$DEWU_SK" --vlm force
```

如需自定义 OpenAI 兼容端点，用 `DEWU_VLM_*` 覆盖，或显式传
`--vlm-provider custom`。`base_url` 需包含版本段：

| 服务 | `DEWU_VLM_BASE_URL` 示例 |
| --- | --- |
| 火山 Ark | `https://ark.cn-beijing.volces.com/api/v3` |
| OpenAI | `https://api.openai.com/v1` |
| DashScope 兼容模式 | `https://dashscope.aliyuncs.com/compatible-mode/v1` |
| 本地 Ollama | `http://127.0.0.1:11434/v1` |

DeepSeek 如需换模型或代理地址，也可以设置：

```bash
export DEEPSEEK_BASE_URL='https://api.deepseek.com'
export DEEPSEEK_MODEL='deepseek-flash'
```

`DEWU_VLM_BASE_URL` / `DEWU_VLM_MODEL` 的优先级高于上面的 DeepSeek 预设；
只想覆盖地址或模型时，建议同时传 `--vlm-provider deepseek`。

也可以用 `--vlm-config` 指向 JSON：

```json
{
  "base_url": "https://ark.cn-beijing.volces.com/api/v3",
  "model": "ep-你的endpoint",
  "timeout": 20
}
```

API key 仍建议放 `DEWU_VLM_API_KEY`。Azure 风格端点可设
`DEWU_VLM_AUTH_HEADER=api-key`、`DEWU_VLM_AUTH_SCHEME=`（空值）。
自定义请求头可用 `DEWU_VLM_EXTRA_HEADERS='{"X-Foo":"bar"}'`。

请求只包含提示图和候选图（压缩成 JPEG data URL），不会带 `sk`、`sessionID`、
手机号或 cookie。模型被要求只返回：

```json
{"index": 2, "confidence": 0.88, "reason": "same object"}
```

结果里的 `solution.recognizer` 会标明 `cv` / `vlm` / `manual`，
`solution.reason` 是模型给的简短理由，`solution.vlm_model` 是实际模型名，
`solution.vlm_provider` 是 `deepseek` 或 `custom`。
接口失败时自动回退到原来的手动 `--target-index` 提示，不会静默选错。

## 设备画像

`--device` 是 JSON。至少建议包含与本次 `sk` 对应的字段：

```json
{
  "uuid": "...",
  "oaid": "...",
  "shumeiid_fingerprint": "...",
  "device_trait": "KB2000",
  "device_brand": "OnePlus",
  "android_version": "14",
  "build_id": "UKQ1.230924.001",
  "dss": "1080,2400,3.0",
  "bcv": "1.3.1.250613",
  "iaid": "...",
  "userid": "..."
}
```

`dss` 同时决定无头页面视口和 `device_scale_factor`。不要把不同设备的 `sk` 与指纹混用，
否则容易出现 `app_call` 403、485 丢失或 `app_verify` 直接失败。

设备 JSON 里可以同时放 `uuid/oaid/app_ua/device_trait/build_id` 等业务字段；构造
`app_verify` 时只会保留协议认可的字段，不会把这些业务字段原样提交给服务端。

## 测试

测试不访问网络，也不需要短信：

```bash
$PY -m unittest discover -s captcha/tests -v
```

覆盖内容包括：滑块缺口、旋转角、type3 OCR/六宫格定序、type5 候选匹配与 blank 下标、
多模态请求/JSON 解析/auto-off-force 策略、拖动距离公式、`sld` 点数、X32 已知向量，
以及 `d` 脱敏输出。

## 实弹注意事项

- 不要循环调用 `sendCaptcha`；同一号码高频请求会触发 403/风控。
- 若返回 `789 请求过于频繁，请24小时后再试`，立即停止发送；这是号码级冷却，
  继续重试不会恢复，换业务请求也无意义。
- 调试优先用 `--response` 和 `--session`，一次 485 只发一次短信。
- `--attempts` 默认 2；失败后如果响应里带新题，会直接复用新题，不会重新发短信。
- 无头页面默认加载 `captcha/_assets` 内的 `captcha.html` / `nyuntu.js` /
  `html2canvas.js`，不再依赖 `davstatic`；页面结构变化时优先看
  `captcha_runs/<时间>/challenge.json` 与错误信息中的 DOM 状态。

## 验证状态

- 横向滑块：页面 `d` + 两段拖动已实弹确认可被服务端接受（返回“校验失败”，
  说明进入位置校验）；默认路径改为重封最终段 `d` 并把 `d.xys` 压缩到 17 点，
  待下一次滑块样本复验位置。
- 旋转题：2026-11-02 已实弹通过两个号码（`+1 5647847451` / `+1 6746867582`），
  均为 20 点、离线 `d` + `d/c`、无 `type`、`dgyro` 与 `sld` 同起点，返回
  `{"code":1,"msg":"验证成功"}`。
- 识别拖动题：离线全链路已通过（185 点、`pc/pn` 与页面 `d` 同时提交）；
  同样等待下一次 485 窗口做实弹确认。

## 目录

```text
captcha/
  api.py          app_call / app_verify 信封请求
  business.py     sendCaptcha 签名、请求头、485 session 提取
  flow.py         多题型统一调度
  page.py         真实验证码页 + 拖动/点选 + d 捕获
  slide.py        横向滑块缺口检测
  rotate.py       旋转题求角
  images.py       图片解码、type5 候选匹配
  vlm.py          type5 多模态兜底（OpenAI 兼容）
  type3.py        顺序点选题 OCR、六宫格分类与定序
  models.py       响应解析、bgList/blank 映射
  track.py        sld / dgyro / c 构造
  cli.py          命令行入口
  _vendor/        d8f0、PRF、IV、X32、信封与运行资源
  tests/          离线回归测试
```
