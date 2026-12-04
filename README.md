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

Windows 默认使用纯 Python PRF，避免 Unicorn 原生仿真导致闪退。仅在确认环境稳定时可用环境变量 `DEWU_USE_UNICORN=1` 重新启用。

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
