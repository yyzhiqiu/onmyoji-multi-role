# Onmyoji Multi-Role Architecture

本文件总结 `onmyoji-multi-role` 的运行时拓扑、模块依赖、SQLite 持久化模型、调度与容错状态机、安全边界以及零构建前端架构，便于维护者与 AI 编程助手快速建立准确上下文。

---

## 1. 容器与进程拓扑

```mermaid
flowchart LR
    U["浏览器 / 手机端"] -->|"HTTPS / HTTP :8080 / :443"| C["Caddy 边缘网关<br/>(edge_net)"]
    C -->|"forward_auth /panel-session<br/>/android/* + /android/ws"| WC["web-control (aiohttp, Py 3.12)<br/>UID 10001 · SessionStore + scrcpy"]
    C -->|"/android/tasks/*<br/>静态文件 + 严格 CSP"| WB["workbench/<br/>零构建原生 ES 模块"]
    C -->|"/android/task-api/*<br/>@oasroute 白名单 + X-Engine-Token"| E["engine (FastAPI, Py 3.10)<br/>UID 10002 · server.py :22288"]

    subgraph EngineProc["engine 容器内进程树"]
        E -->|"Lifespan 监督 (指数退避重启)"| D["module.role_dispatcher<br/>调度主循环 (dispatcher.lock)"]
        D -->|"子进程 (device.lock)"| J["单任务执行器<br/>run_job(pid, cmd, due)"]
        D -->|"空闲退出子进程"| I["module.role_idle"]
        E -->|"后台受监管子进程 + 回收线程"| S["role_store scan / role_reauth"]
    end

    WC -->|"adb_net (ADB :5555)<br/>scrcpy-server.jar H.264"| A["Redroid Android 15 / 外部模拟器<br/>1280x720 · 240dpi"]
    EngineProc -->|"adb_net (ADB :5555)"| A
    EngineProc <-->|"WAL SQLite + FileLock"| DB[("config/rotation/accounts.sqlite<br/>+ config/r*.json")]
```

### 网络隔离与容器权限（`deploy/docker-compose.yml`）
- **`edge_net`**：连接 `caddy` ↔ `web-control`、`engine`（对外仅暴露 `caddy`）。
- **`adb_net`**：连接 `android` ↔ `engine`、`web-control`（`caddy` 不可直连 ADB；`engine` 通过 `.dockerignore` 将代码打入镜像，以非 root `UID 10002` 运行，仅挂载 `data/config` 与 `data/log`，绝不挂载仓库根目录或宿主机密钥）。
- **`web-control`**：以 `UID 10001` 运行，使用命名卷 `web-control-state:/state` 持久化 `sessions.sqlite` 与 ADB 密钥，只读挂载 `deploy/secrets/web-auth.json`。

---

## 2. 多角色编排内核模块地图

| 模块 | 职责与核心不变量 |
|---|---|
| `module/exception.py` | 统一异常层级：`OrchestratorSignalError`（顶号/断线/维护）、`RotationError` → `HardStopError`（`IdentityMismatchError` / `AmbiguousAccountError`）、以及所有任务恢复块绝不可吞噬的 `CRITICAL_TASK_EXCEPTIONS`。 |
| `module/role_clock.py` | 全局统一 `Asia/Shanghai` 时钟源（`TZ` / `now_shanghai` / `now_naive_shanghai` / `to_shanghai`），避免容器 `TZ=UTC` 时区分裂。 |
| `module/role_store.py` | SQLite WAL 持久化（`PRAGMA journal_mode=WAL; synchronous=NORMAL; busy_timeout=8000`）与一次性建表缓存、`device.lock` 排他锁、`verified()` UID 绑定校验（变更抛出 `RoleIdentityMismatch(IdentityMismatchError, Issue)`）、带子进程回收线程的 `start_scan()`。 |
| `module/role_profiles.py` | 角色工作区 `workspace`、二级跳过/硬停通知 `role_notices`、批量读取 `catalog_public()`（单连接消除 N+1）、配置三路合并写入 `save_model()`（`.merge.lock`）、`acknowledge(action='retry')`（`BEGIN IMMEDIATE` + `server=False`）与区分幂等/非幂等任务的 `recover()`。 |
| `module/role_quiet.py` | 角色级免打扰与任务级禁跑窗口（支持跨午夜与同账号继承），提供 `project_task_due()` 顺延投影。 |
| `module/role_board.py` | 全局调度看板 `overview()`（保留 `raw_due` 实时投影免打扰、排除冷却与授权过期角色）、带 mtime 缓存的 `next_upcoming()` 与隐私脱敏 `reason()`。 |
| `module/role_displacement.py` | 顶号/普通断线/停服更新识别，`128×64` 弹窗缓存、`observe()` 冷却期刷新、`prepare()` 在游戏进程已停时自动清理 `pending=0` 避免跨号死锁。 |
| `module/role_handoff.py` | 切号入口恢复与显式 `meta['emulator_needs_relaunch']` 脏画面标记，兼容 `topResumedActivity` / `mResumedActivity` / `mCurrentFocus`。 |
| `module/role_idle.py` | 30 分钟空闲自动退出登录与 5 分钟以上无任务自动 `force-stop`；遇 UID 不一致或未知人工画面抛出 `UnsafeIdleAbort` 绝不强杀；强杀必清 `emulator_login_account` 与 `verified_yard_role`。 |
| `module/role_reauth.py` | 网页扫码重授权状态机：`fcntl.flock` 保护 `state.json` 原子读写、先落盘后拉起子进程、`/proc/<pid>/stat` 僵尸进程识别 + 后台回收线程、刷新延寿与终态清理临时二维码。 |
| `module/role_dispatcher.py` | 核心调度与任务执行：`schedule_plan()` 单角色容错隔离、`run_job()` 非静默任务精确匹配 + 通用 `task_delay` 钩子 + `verified_yard_role` 极速接力、`serve()` 通用超时看门狗与 `try/finally` 子进程必回收。 |
| `module/role_vision.py` + `module/role_vision_parser.py` | 切号视觉动作与纯 Python OCR 文本解析分离；动态 `ANDROID_SERIAL`、模板缺失显式报错、ROI 边界裁剪、等待循环内嵌 `LoginNotices`。 |
| `module/login_notices.py` | 统一单次 OCR 节流与正确工作的 `attempts >= 2` 熔断器（节流帧绝不重置计数）。 |
| `module/ocr/vision_ocr.py` | 纯 Python 友好的安全 OCR 适配层：`OcrToken`、`clamp_roi`、`box_bounds`、`prepare_bgr_crop`（统一 RGB→BGR 转换）。 |
| `tasks/KekkaiUtilize/rules.py` & `tasks/KekkaiActivation/planner.py` | 从重型设备循环中剥离出的纯 Python 决策与数值解析层，无 `cv2`/模拟器即可 100% 单测。 |

---

## 3. SQLite Schema 与锁层级

数据库路径：`config/rotation/accounts.sqlite`（支持环境变量 `OAS_ROTATION_DIR` 覆盖）。

- **核心表**：`acct`、`role`、`role_preferences`、`workspace`、`history`、`schedule_events`、`role_notices`、`role_quiet_windows`、`displaced_account`、`account_auth`、`meta`。
- **关键 `meta` 状态键**：
  - `emulator_login_account`：当前模拟器内已登录的账号 ID。
  - `verified_yard_role`：`pid|uid|timestamp`，仅在庭院洁净收尾时写入，任何重启/切号/重授权/空闲退出/异常均立即清除，作为 10 分钟极速接力的硬前提。
  - `emulator_needs_relaunch`：显式脏画面标记（子进程被强杀、崩溃或收尾异常时设置，交接重启时消费）。
  - `board_plan`：最新调度计划快照 JSON。
- **锁获取顺序（严禁反向嵌套以防死锁）**：
  1. `dispatcher.lock`（仅 `role_dispatcher.serve()` 长期持有）
  2. `device.lock`（单次设备独占操作：`run_job` / `role_idle` / `start_scan` / `start_reauth`）
  3. SQLite `BEGIN IMMEDIATE` 事务（短临界区）
  4. 配置文件 `<pid>.json.merge.lock` 或 `reauth/state.lock`

---

## 4. 调度退出码与容错状态机

```mermaid
stateDiagram-v2
    [*] --> Planning: schedule_plan()
    Planning --> Running: select_job() + spawn run_job
    Planning --> IdleExit: 无 30m 内同账号任务

    Running --> Completed: exit 0 (正常推进 next_run)
    Running --> NoOpBackoff: exit 0 (未推进 next_run，指数退避)
    Running --> FastDefer3s: exit 75 (顶号冷却 / 断线重连)
    Running --> RetryDefer30s: exit 76 (弹窗阻挡 / 切号可恢复重试)
    Running --> GlobalPause: exit 77 (周三维护 / 客户端更新 / 交接等待)
    Running --> HardStop: exit 78 (HardStopError: UID 变更 / 重名歧义 -> 禁用角色 + L2 通知)
    Running --> SoftSkip: exit 1 / 看门狗超时 (保留启用 + L1 跳过通知 + 标记脏画面)

    Completed --> Planning
    NoOpBackoff --> Planning
    FastDefer3s --> Planning
    RetryDefer30s --> Planning
    GlobalPause --> Planning: service_pause 到期
    SoftSkip --> Planning
    HardStop --> Planning: 仅影响该角色，需人工核对恢复
    IdleExit --> Planning
```

- **幂等保护**：停服（`SIGTERM`）、手动暂停或崩溃重启 `recover()` 时，仅对幂等/可复核任务（`KekkaiActivation`、`KekkaiUtilize`、`Delegation`）将当前 `due` 的 `'待核对'` 重置为 `'允许重试'`；非幂等/消耗类任务（`RichMan`、`WeeklyTrifles`、`DailyTrifles`、`AreaBoss`、`DemonEncounter`、`Hunt` 等）标记 `'服务重启中断，待确认'`，防止重复扣资源。

---

## 5. 服务端、Web-Control 与安全边界

1. **认证与会话（`web-control/app.py`）**：
   - `SessionStore`（`/state/sessions.sqlite`，`0600`）仅保存随机不透明 Token 的 SHA-256 哈希；`POST /logout` 立即服务端吊销并同时发送两条 `Set-Cookie` 清理 `Path=/` 与 `Path=/android/`。
   - `/login` 拆分为显式 `GET`/`POST`，仅在来自可信代理网段时读取 `X-Real-IP`，采用有界 LRU `RateLimiter` 与 `asyncio.Semaphore(2)` 限制并行 `scrypt` 内存占用。
   - `/panel-session` 区分请求类型：`/android/task-api/*` 返回 `401 JSON`，HTML 页面返回 `302 /android/login?next=tasks`。
2. **引擎零信任加固（`module/server/app.py`）**：
   - 设置 `ENGINE_INTERNAL_TOKEN` 后，ASGI 中间件对所有 HTTP/WebSocket 请求强制恒定时间校验 `X-Engine-Token`（仅 `/healthz`、`/test` 豁免）。
   - 默认关闭通配符 CORS 与开发路由（`tool_app`、`home_app` 需显式 `OAS_ENABLE_DEV_TOOLS=1` 开启），限制 1 MiB 请求体，屏蔽 `exc.args` 与生产 traceback locals，并对敏感配置键做日志脱敏。
   - 挂载 `/workbench/` 静态工作台；`ConfigManager` 强制白名单正则 + `.resolve().is_relative_to()` 防止 `.json` 路径穿越。
3. **严格 CSP**：
   - `workbench/index.html` 与 `web-control/{index,login}.html` 均为**零内联 `<script>`、零内联 `<style>`、零 `on*=` 句柄**，支持 `script-src 'self'; style-src 'self'`。

---

## 6. Workbench 零构建原生 ES 模块架构

原 5,074 行单文件已拆分为清晰的分层架构，无需打包器即可同时在 Caddy（`/android/tasks/`）与 FastAPI（`/workbench/`）下原生运行：

```text
workbench/
├── index.html                  # 246 行纯语义 HTML 壳，相对路径 ./css & ./js
├── css/
│   ├── tokens.css              # WCAG 2.1 AA 对比度变量（明/暗/门户模式）
│   ├── base.css                # >=1024px 响应式双栏布局 + 移动端单栏
│   ├── components.css          # 抽屉、弹窗、灯箱、日志筛选条、>=36px 触控热区
│   ├── picker.css              # 顶部控制卡、标签页、非嵌套角色行、队列与动态
│   └── roleview.css            # 角色配置目录与任务参数编辑器
└── js/
    ├── theme-boot.js           # <head> 同步防闪烁主题引导
    ├── main.js                 # 启动入口、popstate 路由、全局快捷键与可见性监听
    ├── core/                   # 8 个 100% 无 DOM 纯逻辑模块（Node 22 node --test 覆盖）
    │   ├── api-client.js       # 401/302 登录过期检测、指数退避、JSON PUT
    │   ├── format.js           # HTML/CSS 转义、Asia/Shanghai 时间、roleMetaText
    │   ├── i18n.js             # 去重中文词典与枚举翻译
    │   ├── kekkai-rules.js     # 结界挂卡条件字段显隐规则
    │   ├── log-parser.js       # 容错历史摘要解析与日志分级过滤
    │   ├── quiet-model.js      # 免打扰规则模型与草稿状态管理
    │   ├── selectors.js        # 角色排序、严格 pid 解析、免打扰顺延投影
    │   └── validators.js       # 整数/浮点/时间/角色名/窗口校验
    ├── state/store.js          # 集中状态、请求序号防乱序与脏表单追踪
    ├── services/{cache,poller}.js
    ├── ui/{dom,icons,overlay,toast}.js   # 统一弹窗定时器管理 + 焦点陷阱 + inert
    ├── features/{preview,scan,ctrl-card,roles-pane,queue-pane,activity-pane,tabs-gestures,role-catalog,task-editor}.js
    └── sheets/{check,reauth,copy,quiet,log,rename-modal}.js
```
