# Onmyoji Multi-Role（阴阳师多角色云端自动化套件）

基于开源项目 `OnmyojiAutoScript`（OAS）深度扩展的**私有自托管多角色阴阳师自动化与运维套件**。

支持在**单台安卓模拟器 / 云端 Redroid Android 15 容器**上 24 小时安全轮跑多个账号与多个区服角色，提供零构建响应式 Web 运维工作台、轻量 `scrcpy` 实时画面操控，以及免 Root、不收集游戏密码的网页扫码重授权闭环。

---

## 核心特性

### 1. 多账号 / 多角色安全调度内核
- **零密码、零 Root 读写游戏文件**：不读取或上传任何游戏登录态文件；通过视觉识别模拟网易官方 SDK 切换账号 → 区服/角色名消歧 → 二次选角 → 进庭院双帧 UID 核验。
- **同区双角色精确消歧**：同一通行证在同一区服存在多个角色卡时，按「区服 + 卡片角色名」唯一锁定目标，仅在真正歧义时触发硬熔断保护。
- **同账号粘性与 10 分钟极速接力**：刚跑完任务的同账号获得软粘性优先排程，避免反复切号；同角色 10 分钟内在庭院连续执行任务直接复用已核实身份，省去重复打开设置页。
- **网页端扫码重新授权**：检测到 QQ / 微信等第三方登录态过期时，自动暂停同账号角色，支持在网页工作台内实时截取授权二维码直接手机扫码恢复。
- **顶号保护与异常分级**：识别“其他设备登录”自动进入账号冷却；可恢复切号异常与导航卡顿自动延后重试，保留异常现场帧与结构化日志，绝不将未确认状态误报为成功。
- **角色级免打扰 & 任务级禁跑时段**：支持为角色配置每日免打扰窗口（防手动游玩顶号，可选联动暂停同账号其他角色），也支持为单个任务配置禁跑窗口（如 `结界蹭卡` 设定 `01:00–07:00` 后半夜不寄养，原生支持跨午夜区间）；命中时段自动顺延、不触发受限告警，并支持一键同步至其他角色。

### 2. 深度精修的日常任务策略
- **结界挂卡（`KekkaiActivation`）**：精准识别 6★ / 5★ 星级图标与收益数值，支持仅挂单类或主类无卡自动降级（如 `太鼓(先6后5·低收益) → 斗鱼(仅6★·高收益)`）。
- **结界蹭卡（`KekkaiUtilize`）**：按实际收益精确分档（76 太鼓与 151 斗鱼同为满档），支持同档优先斗鱼或优先太鼓、先同区后跨区、每日庭院事务自动签到与按天缓存、万华牌/扩展包弹窗自动取消拦截。
- **式神委派 / 地域鬼王 / 狩猎战 / 逢魔之时**：严格委派标题匹配、低声望鬼王候选位自动兜底、狩猎战（麒麟/阴界之门）变灰准备鼓亮度过滤防连点、周三停服与更新弹窗自动识别与平滑等待。

### 3. 现代零构建 Web 运维工作台 + 实时画面控制
- **`workbench/`**：单文件零构建 HTML/CSS/JS，手机与桌面自适应，支持全局调度看板、角色启停/排序/改名/回收站、核心任务规则摘要、跨角色批量复制参数、一键「立即」排入队列、异常现场帧放大核对与结构化运行日志。
- **`web-control/`**：基于 `aiohttp` + 官方 `scrcpy-server.jar`（H.264 WebCodecs）的极轻量浏览器投屏与触控服务，并作为 Caddy `forward_auth` 会话认证网关。

---

## 目录结构

```text
.
├── module/               # OAS 核心 + 多角色编排内核（role_* / login_notices / sdk_accounts）
├── tasks/                # OAS 任务模块 + 实战精修任务与新增视觉模板
├── assets/               # 游戏视觉模板与中文译文
├── rotation_reference/   # 纯 UI 切号与登录状态参考模板
├── workbench/            # 现代零构建多角色 Web 运维工作台（index.html）
├── web-control/          # scrcpy 实时画面与登录认证服务
├── deploy/               # Docker / Redroid / Caddy 一键编排与初始化脚本
│   ├── Dockerfile.engine
│   ├── docker-compose.yml
│   ├── Caddyfile.example
│   ├── .env.example
│   └── init-auth.py
└── tests/                # 24 套单元测试与回归测试
```

---

## 5 分钟快速部署（Docker Compose）

### 前置准备
- Docker 24+ 与 Docker Compose v2
- Python 3.10+（仅用于运行一次性初始化脚本生成登录密码哈希）
- 安卓执行环境二选一：
  - **模式 A（推荐云端 Linux）**：使用内置 `redroid` Profile 直接在容器里跑无头 Android 15（需宿主机内核支持 `binder`，如 Ubuntu/Debian 安装 `linux-modules-extra`）；
  - **模式 B（本地模拟器 / 真机）**：使用 MuMu 12 / 雷电 9 / 物理安卓机（分辨率设为 `1280×720`、`240 dpi`），开启 ADB 调试并在 `.env` 中指定 `ANDROID_SERIAL`。

### 第一步：生成配置与管理账号
```bash
cd deploy
cp .env.example .env
cp Caddyfile.example Caddyfile
mkdir -p data/config data/log data/android data/web-control-state data/caddy-data data/caddy-config
touch data/deploy-template.lock

# 生成 web-control 与工作台的管理员登录凭据（scrypt 哈希，权限 0600）
python3 init-auth.py --username admin
```

按实际环境编辑 `deploy/.env`：
- 本地试用保持默认 `PUBLIC_ORIGIN=http://localhost:8080` 与 `SITE_ADDRESS=:8080`；
- 公网 HTTPS 域名部署改为 `PUBLIC_ORIGIN=https://your-domain.example.com` 与 `SITE_ADDRESS=your-domain.example.com`（Caddy 会自动签发 Let's Encrypt 证书）；
- 使用外部模拟器时将 `ANDROID_SERIAL` 改为如 `host.docker.internal:16384`。

### 第二步：启动服务
```bash
# 模式 A：连同云端 Redroid Android 15 容器一起启动
docker compose --profile redroid up -d --build

# 模式 B：连接外部/本地已启动的模拟器
docker compose up -d --build
```

### 第三步：登录游戏并扫描角色
1. 浏览器访问 `http://localhost:8080/android/`，使用刚才设置的管理员账号登录；
2. 在实时画面中安装并打开《阴阳师》官方客户端，在网易 SDK 中登录并记住你要托管的账号；
3. 访问 `http://localhost:8080/android/tasks/` 进入运维工作台，点击右上角「管理角色 → 扫描识别角色」，识别完成后按需开启对应角色的任务与调度开关。

---

## 本地运行测试

无需 GPU 或模拟器即可运行核心纯 Python 单元测试与前端语法校验：

```bash
python3 -m unittest discover -s tests -p "test_log_scan_fixes.py" -v
python3 -m unittest discover -s tests -p "test_workbench_enhancements.py" -v
python3 -m unittest discover -s tests -p "test_reauth.py" -v
python3 -m unittest discover -s tests -p "test_activation_rule.py" -v
python3 -m unittest discover -s tests -p "test_utilize_rule.py" -v
```

---

## 同步上游任务 / 活动更新

本仓库保留了 `OnmyojiAutoScript` 完整的原生 `module/`、`tasks/`、`assets/` 目录结构，基准快照标记在 `upstream-base` 分支（对应上游 `d1881b8`）。若后续需要同步社区的新活动爬塔或 UI 切图更新：

```bash
git remote add upstream <社区维护的上游 OAS 仓库地址>
git fetch upstream
# 仅挑取目标活动或切图提交，避免大面积冲突
git cherry-pick <commit-sha>
```

---

## 开源协议与免责声明

- 本项目遵循 **GNU General Public License v3.0（GPL-3.0）** 开源，详见 [LICENSE](LICENSE) 与上游致谢 [NOTICE.md](NOTICE.md)。
- 本项目仅供个人学习自动化测试、视觉识别与容器编排技术使用，请遵守游戏服务条款，切勿用于任何商业代练或违反公平原则的用途。
