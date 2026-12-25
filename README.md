# Onmyoji Multi-Role（阴阳师多角色云端自动化套件）

基于开源项目 `OnmyojiAutoScript`（OAS）深度扩展的**私有自托管多角色阴阳师自动化与运维套件**。

支持在**单台安卓模拟器 / 云端 Redroid Android 15 容器**上 24 小时安全轮跑多个账号与多个区服角色，提供零构建原生 ES 模块响应式 Web 运维工作台、轻量 `scrcpy` 实时画面操控，以及免 Root、不收集游戏密码的网页扫码重授权闭环。

> 架构全景、SQLite Schema 与状态机详见 [ARCHITECTURE.md](ARCHITECTURE.md)；面向贡献者与 AI 编程助手的工程不变量详见 [AGENTS.md](AGENTS.md)。

---

## 核心特性

### 1. 多账号 / 多角色安全调度内核
- **零密码、零 Root 读写游戏文件**：不读取或上传任何游戏登录态文件；通过视觉识别模拟网易官方 SDK 切换账号 → 区服/角色名消歧 → 二次选角 → 进庭院双帧 UID 核验。
- **同区双角色精确消歧 & 显式硬停保护**：同一通行证在同一区服存在多个角色卡时，按「区服 + 卡片角色名」唯一锁定目标；UID 变更或跨页重名统一触发 `HardStopError` 熔断保护。
- **高并发 SQLite WAL + 统一北京时间**：消除高频 DDL 写锁竞争，跨 `UTC` / `Asia/Shanghai` 容器时区行为完全一致；重启与停服恢复区分幂等与非幂等任务，防止重复扣资源。
- **网页端扫码重新授权**：检测到 QQ / 微信等第三方登录态过期时，自动暂停同账号角色，支持在网页工作台内实时截取授权二维码直接手机扫码恢复。
- **顶号保护与异常分级**：识别“其他设备登录”自动进入账号冷却；可恢复切号异常与导航卡顿自动延后重试，保留异常现场帧与结构化日志，所有循环均具备硬超时边界。
- **角色级免打扰 & 任务级禁跑时段**：支持每日免打扰窗口（含同账号联动）与单任务禁跑窗口（原生支持跨午夜），命中时段自动顺延且不触发受限告警。

### 2. 深度精修的日常任务策略
- **结界挂卡（`KekkaiActivation`）**：纯 Python 规划层（`planner.py`）+ 精准识别 6★ / 5★ 星级图标与收益数值，支持仅挂单类或主类无卡自动降级。
- **结界蹭卡（`KekkaiUtilize`）**：纯 Python 规则与解析层（`rules.py`），按实际收益精确分档，支持同档优先斗鱼或优先太鼓、每日庭院事务自动签到与安全弹窗拦截。
- **魅力商店自动补魅力 & 千物宝库自动化**：在 `RichMan` → `[杂货铺]魅力值购买` 中支持「阵容助手赠送晴明扇」（4 层防误耗勾玉安全锁，按缺口赠送金币晴明扇至本周上限后自动买空 2 片黑蛋碎片与 1 张蓝票）；在 `RichMan` → `千物宝库` 中支持「获取樱灯饰」（珍旅居→唤妖借处自动替换/借出式神领每周 500 樱灯饰，本周已领自动快退）与蓝票/黑碎/体力自动购买（正确校验 `O_TT_TOTOL` 余额、售罄防死循环与弹窗标题二次核验）。
- **式神委派 / 地域鬼王 / 狩猎战 / 逢魔之时 / 杂货铺 / 每周琐事**：全链路统一 RGB→BGR OCR 色彩修正、`CRITICAL_TASK_EXCEPTIONS` 信号透传、委派「顺利达成 / 点击屏幕继续」结算页兜底、长战斗帧变化感知防卡死守护（`BattleStuckGuard`），以及 2026 逢魔密信新题库与 CSV 缓存。

### 3. 零构建原生 ES 模块工作台 + 零信任安全部署栈
- **`workbench/`**：零打包器原生 ES 模块 + 独立 CSS（支持严格 CSP `script-src 'self'; style-src 'self'`），支持手机单栏与 `>=1024px` 桌面双栏、WCAG 2.1 AA 键盘无障碍、登录过期提示、日志搜索/过滤与跨角色参数复制；同时支持 Caddy（`/android/tasks/`）与 FastAPI 直出（`/workbench/`）。
- **`web-control/`**：基于 `aiohttp` + `scrcpy-server.jar`（H.264 WebCodecs）的实时投屏与触控网关，内置 SQLite 服务端可吊销会话、可信代理 IP + LRU 限流、可抢占投屏会话管理及严格 CSP。
- **`deploy/`**：非 root 容器（`engine` UID `10002`、`web-control` UID `10001`）、镜像内置代码（不挂载宿主机源码与密钥）、`edge_net` / `adb_net` 网络隔离、`X-Engine-Token` 内部鉴权与 Caddy 白名单路由。

---

## 目录结构

```text
.
├── module/               # OAS 核心 + 多角色编排内核（role_* / role_clock / login_notices / sdk_accounts）
├── tasks/                # OAS 任务模块 + 实战精修任务与纯 Python 决策规则层
├── assets/               # 游戏视觉模板与中文译文
├── rotation_reference/   # 纯 UI 切号与登录状态参考模板
├── workbench/            # 零构建原生 ES 模块运维工作台（index.html + css/ + js/）
├── web-control/          # scrcpy 实时画面与可吊销会话认证网关（app.py + static/）
├── deploy/               # 生产 Docker / Redroid / Caddy 编排（请勿使用仓库根目录旧版 docker-compose.yaml）
│   ├── Dockerfile.engine
│   ├── docker-compose.yml
│   ├── Caddyfile.example
│   ├── .env.example
│   └── init-auth.py
├── tests/                # 28 套纯 Python 单元测试 + 7 套 Node 20+ 前端单测 + 容器视觉测试
├── ARCHITECTURE.md       # 架构全景、Schema、锁层级与状态机文档
└── AGENTS.md             # 贡献者与 AI 编程助手工程规范
```

> **版本说明**：`engine` 容器运行 **Python 3.10**，`web-control` 容器运行 **Python 3.12**。仓库根目录下的 `docker-compose.yaml`、`gui.py`、`fluentui/`、`module/gui/` 为上游遗留桌面组件，云端部署请始终在 `deploy/` 目录执行。

---

## 5 分钟快速部署（Docker Compose）

### 前置准备
- Docker 24+ 与 Docker Compose v2
- Python 3.10+（用于运行一次性初始化脚本）
- 安卓执行环境二选一：
  - **模式 A（推荐云端 Linux）**：内置 `redroid` Profile 容器（宿主机内核需支持 `binder_linux`）；
  - **模式 B（本地模拟器 / 真机）**：MuMu 12 / 雷电 9 / 真机（`1280×720`、`240 dpi`），开启 ADB 调试。

### 第一步：生成配置、内部令牌与管理账号
```bash
cd deploy
cp .env.example .env
cp Caddyfile.example Caddyfile
mkdir -p data/config data/log data/android data/caddy-data data/caddy-config

# 生成管理员登录凭据（原子 0600 写入、scrypt N=65536）与 ENGINE_INTERNAL_TOKEN
# Linux 宿主机如与容器 UID 10001 不同，请以 sudo/root 指定 --uid 10001 --gid 10001，或手动 chown 10001:10001 secrets/web-auth.json
python3 init-auth.py --username admin
```

将脚本生成的 `ENGINE_INTERNAL_TOKEN` 填入 `deploy/.env`，并按环境调整：
- 本地试用：`PUBLIC_ORIGIN=http://localhost:8080`、`SITE_ADDRESS=:8080`；
- 公网 HTTPS：`PUBLIC_ORIGIN=https://your-domain.example.com`、`SITE_ADDRESS=your-domain.example.com`（开放 `80`/`443` 供 Caddy 自动签发证书）；
- 外部模拟器：设置 `ANDROID_SERIAL=host.docker.internal:16384`。

### 第二步：构建并启动服务
```bash
# 模式 A：连同云端 Redroid Android 15 容器一起启动
docker compose --profile redroid up -d --build

# 模式 B：连接外部/本地已启动的模拟器
docker compose up -d --build
```

### 第三步：登录游戏并扫描角色
1. 访问 `http://localhost:8080/android/`，用管理员账号登录；
2. 在实时画面中打开《阴阳师》客户端，在网易 SDK 中登录并记住托管账号；
3. 访问 `http://localhost:8080/android/tasks/` 进入运维工作台，点击「管理角色 → 扫描识别角色」完成初始化。

---

## 本地运行测试

无需 GPU、模拟器或重型 CV/ML 依赖，直接使用系统 Python 3.10+ 与 Node 20+ 即可运行全量 28 套纯 Python 测试（205 个用例）与 7 套前端单测（32 个用例）：

```bash
# 1. 前端原生 ES 模块语法与单元测试（零 npm 依赖）
for f in $(find workbench/js web-control/static -name '*.js' | sort); do node --check "$f"; done
node --test tests/workbench/*.test.mjs

# 2. 全量 28 套纯 Python 单元测试（单进程无污染，支持 UTC / Asia/Shanghai）
TZ=UTC python3 -m unittest \
  tests/test_activation_rule.py tests/test_core_orchestrator_hardening.py \
  tests/test_courtyard_hud_night.py tests/test_delegation_dialogue.py \
  tests/test_delegation_reward_recovery.py tests/test_delegation_stuck.py \
  tests/test_deploy_and_route_contracts.py tests/test_foster_fallback.py \
  tests/test_handoff_update.py tests/test_idle_recheck.py \
  tests/test_launch_and_handoff_timeouts.py tests/test_log_scan_fixes.py \
  tests/test_notice_and_skip.py tests/test_p0_recovery.py \
  tests/test_reauth.py tests/test_role_idle_stop_game.py \
  tests/test_role_quiet.py tests/test_role_routes_workbench.py \
  tests/test_role_vision_timeouts.py tests/test_room_and_hunt_fixes.py \
  tests/test_server_security_and_logs.py tests/test_skip_switch.py \
  tests/test_title_16plus_crop.py tests/test_utilize_rule.py \
  tests/test_vision_and_tasks_hardening.py tests/test_web_control_security.py \
  tests/test_weekly_and_richman.py tests/test_workbench_enhancements.py
```

---

## 同步上游任务 / 活动更新

本仓库基准快照标记在 `upstream-base` 分支（对应上游 `d1881b8`）。后续同步社区的新活动或切图更新建议按需 `cherry-pick`：

```bash
git remote add upstream <社区维护的上游 OAS 仓库地址>
git fetch upstream
git cherry-pick <commit-sha>
```

---

## 开源协议与免责声明

- 本项目遵循 **GNU General Public License v3.0（GPL-3.0）** 开源，详见 [LICENSE](LICENSE) 与上游致谢 [NOTICE.md](NOTICE.md)。
- 本项目仅供个人学习自动化测试、视觉识别与容器编排技术使用，请遵守游戏服务条款，切勿用于任何商业代练或违反公平原则的用途。
