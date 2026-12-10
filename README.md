# CPrice · 得物全站比价 / 找货 / 还价助手

基于 `5.72.0` 协议底座（`dewu572` / `login572` / `captcha_pass`）的跨平台桌面应用（Windows `.exe` + macOS `.app`）。
纯接口实现，不依赖 App 点击：搜索 → 选品 → 近 100 件成交与历史价 → 海外找货 → 推荐还价 / 24h 匹配 → Excel 导出。

## 功能

- **全站搜索**：按品牌 / 分类批量抓取商品，自动过滤私人订制、手绘等定制款，带价格趋势点
- **近 100 件成交**：每件成交的用户头像、成交价、尺码、时间、成交后小时数，附 180 天价格趋势
- **海外找货**：海外渠道最低价 / 次低价 / 第 3 名、库存、地区，毛利与价差
- **推荐还价**：给出建议还价、预计匹配时长、24h 内能否成交、当前队列位置
- **货号展示**：主货号 + 辅助货号，图片下方直接展示
- **历史补全**：一键为已有记录补齐近 100 件销量与历史价（30d/180d 低点标记）
- **导出**：商品表 / 找货表导出 xlsx / csv

## 485 验证码自动通过 + DeepSeek 识图

- **全链路自动过码**：登录（发短信 / 短信登录 / 密码登录）与所有业务请求（搜索、核价、找货、还价）遇到 `485` 时自动 `app_call → 识题 → app_verify → 重放原请求`，**每次请求固定最多 3 次**，仍失败则明确报错，不会无限重试。
- **题型策略**：滑块（0/1）、旋转（2）走本地 CV；顺序点选（3）本地 OCR+分类失败或不确定时用 DeepSeek 读提示词并给出点击顺序；识别拖动（5）本地 CV 不确定时用 DeepSeek 选目标候选图。
- **设置页**：顶栏新增「验证码 / DeepSeek」tab，可配置启用开关、API Key、Base URL（默认 `https://api.deepseek.com`）、模型（默认 `deepseek-flash`）、超时，并提供「测试连通」按钮（`POST /api/deepseek/test`）。未配置时兼容旧的 `~/.config/dewu-captcha/vlm.json` / `DEEPSEEK_API_KEY` 环境变量。
- **日志**：过码触发、题型、识别方式、verify 结果、重试次数、最终成败写入 `cprice.log`（诊断日志弹窗可看）；题目截图落盘在数据目录 `captcha_runs/`。
- **依赖**：`code/captcha/` 已随仓库自带；需要 `numpy`、`playwright`（已加入 requirements），并执行 `python -m playwright install chromium` 下载浏览器内核。

回归测试：`CPrice/tests/test_captcha_485.py`（485 钩子、3 次上限、DeepSeek 配置与识图解析，全部 mock 不出网）。

## BANNED 自毁保护

- 所有 `dewu572` / `login572` 响应都会经过统一检测：纯文本 `BANNED`，或 `code / msg / error / status` 等状态字段中出现 `BANNED`，立即触发自毁
- 打包版（`.app` / `.exe`）：随机覆写并删除本机数据目录（session、device_profile、SQLite、图片缓存），随后删除程序自身并直接退出
- 源码模式：只退出进程，**不会**删除仓库或本地数据目录，避免开发时误删
- 只扫描状态类字段，商品标题里出现 “BANNED” 不会误触发

### 远程配置看门狗

- 打包版启动时**立即校验**配置接口，之后每 **5 分钟**轮询一次
- 仅当 `HTTP 200` 且 JSON 为 `{"ok": true, "content": "OK"}` 才允许继续运行
- 返回 `BANNED` / 其他 content、404/500、断网、超时、坏 JSON 均按拒绝处理，立即自毁
- 默认配置：`http://www.arch7.top:7788/api/config`
- 可覆盖环境变量：`CPRICE_CONFIG_URL`、`CPRICE_WATCHDOG_INTERVAL`（秒）、`CPRICE_WATCHDOG_TIMEOUT`（秒）
- 源码模式默认**不启用**看门狗，避免开发和 CI 被误杀；需要时设置 `CPRICE_WATCHDOG=1` 强制开启，`CPRICE_WATCHDOG=0` 强制关闭

回归测试：`pytest -q`（`CPrice/tests/test_selfdestruct.py` 覆盖检测、去重、源码模式与打包模式）。

## 目录结构

```
CPrice/                 # 桌面应用（FastAPI + Vue3 + PyInstaller）
├── backend/
│   ├── app.py          # HTTP 接口
│   ├── dewu_bridge.py  # 业务桥接（搜索 / 比价 / 成交 / 登录态）
│   ├── sourcing.py     # 找货、还价、历史价补全
│   ├── identity.py     # 首次运行设备身份 + SK 铸造
│   ├── db.py           # SQLite
│   └── sk_mint/        # SK 铸造（纯离线 emulation）
├── frontend/           # Vue3 + Vite
├── tests/
├── build.spec          # PyInstaller 打包配置
└── run.py
code/                   # 协议底座（dewu572、login572、captcha_pass 等）
```

## 快速开始（开发）

```bash
cd CPrice
python -m venv .venv && source .venv/bin/activate    # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cd frontend && npm ci && npm run build && cd ..
python run.py
```

浏览器/窗口默认打开 `http://127.0.0.1:8788`（端口被占用会自动顺延）。

## 首次运行：设备身份与 SK

- 首次启动自动生成**全新设备身份**：`uuid`、`oaid`、`shumeiid` 指纹、完整机型规格
- 通过 `backend/sk_mint` 联网铸造**全新 92 位 SK**（`sk_source=mint`），并派生 `skc / adi / ltk_suffix / edk`
- 铸造不可用或 Windows 原生仿真子进程异常时，不读取任何历史本地设备数据，直接使用程序内置的 bootstrap SK（`sk_source=template`）完成首次初始化
- 已有完整 profile 会复用，不会破坏已登录状态；旧版本 profile 自动补齐字段
- 登录卡片可查看脱敏设备信息；「重建设备身份」按钮会保留手机号、清除 token、换一套全新设备与 SK

数据目录（session / device_profile / sqlite / 图片缓存）：

- macOS：`~/Library/Application Support/CPrice`
- Windows：`%LOCALAPPDATA%\CPrice`
- 可用环境变量 `CPRICE_DATA_DIR` 指定（测试/多开时建议使用）

运行日志位于数据目录下的 `logs/`：

- `cprice.log`：启动信息、接口异常与常规错误
- `crash.log`：未捕获异常和原生崩溃的堆栈信息（Windows 闪退时优先查看）

## 403 / skc / SK 风控结论（2026-12-10 实测定性，改协议前必读）

以下结论全部来自真机抓包复核 + 正常会话上的低频 A/B 对照实验（每组只改一个变量），
是 `code/dewu572/client.py` 相关逻辑的依据，**不要凭直觉推翻**：

### 1. 403「请求已拒绝」= 新设备身份无信誉的敏感端点风控，不是参数错误

2026-12-10 交叉实验闭环后的最终定性（推翻早先「冷却 30~60 分钟 / 换网络」的说法）：

- 同一会话、同一套 headers：新身份 `search/list` 稳定 403，而 `screen / count /
  skuSelector / last-sold-list / querySkuPriceList / buy-layer` 等全部 200。
- 逐项变体（skc 21/36 位、±ipvx、±skt、±Cookie、真机 5.83 body 形状、极简 body、
  换 `ice/search/list` 路径……）对 `search/list` 的 403 **全部无效**。
- **同代码、同加密引擎、同 Mac 网络下的身份对照**：
  - KB2000 老身份（2026-11-21 铸 SK+登录）：`search/list` **200 n=21**、detailV5 200；
  - Mac 新账号（SM-S921B）：`search/list` **403**；
  - 用户 Windows 新身份（OPPO PJH110，17:17 重建→17:20 短信登录成功→17:22 首搜）：
    在 Windows 本机 403，**把它的 session+profile 拿到 Mac 网络（完全不同 IP）发
    也是 403×2** → 排除 IP 因素，403 跟着身份走。
- SK 铸造方式无差异：KB2000 的 SK 同样是 sk_mint 空 records 铸的
  （`5.72.0/参数分析.md`），与 CPrice `mint_sk_inprocess()` 完全同路。
- 历史印证：KB2000 当年 11-21 全新铸出+登录后 search/detailV5/querySkuPriceList
  **同样全 403**，换 SOCKS5 家宽 IP 无效（`参数分析.md` §10.4）；11-23 用 Recommand
  项目做过社区搜索/主页/动态/关注/Sensors 埋点等真实浏览「养号」
  （`Recommand/runtime/journey_ryoma_*.jsonl`，全部 200），19 天后敏感接口放行。
- **结论：新 mint 身份的敏感端点默认 403，与协议参数无关；放行需要
  「社区行为养号 + 天级时间」积累身份信誉。等待 30~60 分钟或换网络都无效，
  反复重试更无益。可行路径：①用已养熟的老身份；②对新身份做社区浏览预热；
  ③正常使用等待天级放行。**

### 1.1 CPrice 已内置社区预热（2026-12-10）

- 登录成功或应用启动后，只要登录态存在，后台会低频执行最小浏览链路：
  搜索用户 -> 访问用户主页 -> 浏览主页内容。
- 只做可见浏览，不关注、不点赞、不评论；也绝不重建/轮换设备身份或 SK。
- 预热状态写入 `<数据目录>/community_warmup.json`；`GET
  /api/diagnostics/warmup` 可查看最近一次结果。
- 预热只是提升身份信誉，**不是立刻解除 403 的开关**；新身份仍可能需要
  天级时间。403 后程序只会按现行策略冷却重试一次，不会反复打敏感接口。
- 本机实测（用户 Windows 新身份复制到 Mac 网络）：5.72 头/明文通道下
  `search/user-list`、`profile-visit`、`uhomepage/contents` 均 200，
  说明这条预热链路对 5.72 会话可用；同一时刻业务 `search/list` 仍 403，
  继续印证两者风控不同。

### 2. skc 是「会话绑定的常量」，绝不能每请求换新

- 真机规律：`sks=0,adw2` 明文通道配 **21 位**（进程内固定）；`sks=1,adwx`
  加密通道配 **36 位**（真机每请求不同——那是 VMP 派生、服务端可校验的值）。
- 我们的 skc 是离线随机值，服务端**记录首次值并绑定会话**。A/B 实测
  （KB2000 会话，detailV5，间隔 5s）：
  固定会话 skc → **200**；每请求换新 36 位 skc → **403**；换回原值 → 立刻 **200**。
- 因此：**21/36 位都合法且必须原样复用**；发送层不做任何现生成；
  只有缺失或 42 位等旧副本坏格式才修复为 21 位。
  （逆向手册 2026-10「skc 只做格式校验」的旧结论已被本实验推翻。）

### 3. SK 必须与登录 JWT 内嵌 SK 一致，403 不重铸

- 真机全程 header SK == JWT.SK。历史上「403→refresh_sk」会把 header SK 换成
  新铸值而 JWT 不变，造成永久失配。
- 现行策略：普通 403 只冷却重试一次，**绝不重铸 SK**；只有服务端明说
  「设备环境异常」（device_rejected）才走恢复钩子。
- 加载会话时若发现画像 SK ≠ JWT.SK（历史重铸副作用），自动回退为 JWT.SK
  并回写画像/会话（`sk_source=jwt`），无需手动删文件。

### 4. 排错入口

- 403 时 `cprice.log` 会记录服务端 msg 与端点级风控提示；
- 设备身份**永不自动轮换**；「重建设备身份」是唯一换身份的入口（会丢登录态）。

## PRF 加解密后端（Windows 请求慢的根因）

请求体加密（`0xe268`）+ 响应解密的 PRF 有两套实现：

| 后端 | 1 KB 加解密 | 说明 |
|---|---:|---|
| `unicorn` | ~6 ms | macOS/Linux 默认，进程内 Unicorn 仿真 |
| `unicorn-worker` | ~7 ms | **Windows 默认**，Unicorn 跑在隔离子进程 |
| `python` | ~2.3 s | 纯 Python 通用解释器，仅作兜底 |

Windows 的 PyInstaller 构建里 Unicorn 可能触发原生访问冲突（access violation），Python 捕获不到会直接闪退，所以旧版本强制退回纯 Python —— 而纯 Python 比 Unicorn 慢 **200~500 倍**，一个 1 KB 请求光加解密就要 4~5 秒，100 条商品补全自然是「巨慢」。

现在的做法：Windows 默认把 Unicorn 放进**独立子进程**（`CPrice.exe --prf-worker`），通过管道加解密。子进程崩了只会关闭管道，主程序自动重启它或退回纯 Python，**不会再闪退**。

- 启动时后台预热 worker，首次搜索不用等它启动
- 查看当前后端：`curl http://127.0.0.1:8788/api/health` → `"prf": {"backend": "unicorn-worker", "healthy": true}`
- 一键自检：浏览器打开 `http://127.0.0.1:8788/api/diagnostics/prf`，返回后端、1 KB 加解密往返毫秒数与错误原因
- 分阶段耗时日志：设置 `CPRICE_DEBUG_TIMING=1` 后，`cprice.log` 会输出 `encrypt= / curl= / decrypt= / total=`
- 手动指定后端：`CPRICE_PRF_BACKEND=worker|unicorn|python`；关闭隔离 worker：`CPRICE_PRF_WORKER=0`；进程内直连 Unicorn：`DEWU_USE_UNICORN=1`（不稳定，仅调试用）

请求节流也统一到一处：UI 的「请求间隔」直接设置 PACER 间隔 `max(1.2s, gap/2)`，不再出现「后端 sleep + PACER 等待」双重叠加。近 100 件成交明细有 5 分钟缓存，反复点「查看」不会重复请求上游。

## 打包

```bash
cd CPrice/frontend && npm ci && npm run build && cd ..
pip install "setuptools<80" "backports.tarfile" -r requirements.txt "pyinstaller>=6.10"
pyinstaller build.spec --noconfirm --clean
# macOS: dist/CPrice.app   Windows: dist/CPrice.exe
```

### GitHub Actions

`.github/workflows/build-cprice.yml` 提供 Windows + macOS 双平台构建，产物以 artifact 形式上传（保留 14 天）：

- 触发：手动 `Run workflow`，或 push 修改 `CPrice/**`、`code/**`
- macOS 产物为 ad-hoc 签名、未公证，首次打开需右键 →「打开」

## 测试

```bash
cd CPrice
python -m pytest -q
```

## 安全说明

- 仓库**不包含**账号、设备指纹、登录 token、抓包原始数据；`.gitignore` 已排除 `account.json`、`device/`、`**/*session*.json`、`http/`、`captcha_runs/`
- 登录态、设备身份仅保存在本机数据目录
- 仅供个人学习与自用，请遵守平台服务条款
