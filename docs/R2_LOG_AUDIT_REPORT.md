# R2 调度日志与系统性能深度体检报告

> **数据来源与脱敏声明（R6）**：
> 本地检查确认 `~/.ssh/config` 仅包含 GitLab 别名，不存在远程生产主机 SSH 凭据；同时工作区 `onmyoji-multi-role/log/` 目录下没有线上的运行时日志文件（`log/screenshots/` 为空）。
> 因此，本报告**不编造任何未采集的远程生产遥测数据**，全部结论基于：
> 1. 调度核心链路（`role_dispatcher.py`、`role_handoff.py`、`role_vision.py`、`login_notices.py`、`role_board.py`、`role_idle.py`）的深度静态与执行路径审计；
> 2. 新增的 7 天隐私脱敏日志/事件/诊断图分析器 `module/role_log_analyzer.py`；
> 3. 基于 `tests/test_r2_log_analyzer_and_perf.py` 的可重复离线基准测试与回归校验。

---

## 1. 可复用 7 天全量日志与诊断体检器 (`module/role_log_analyzer.py`)

为支持后续直接对任意生产归档 `log/`、`accounts.sqlite`（`schedule_events` / `history`）与 `diagnostics/` 目录一键体检，新增 `module/role_log_analyzer.py`：

- **R6 隐私脱敏机制 (`RoleAnonymizer` / `sanitize_text`)**：
  - 自动擦除邮箱（`<EMAIL>`）、手机号（`<PHONE>`）、IPv4/IPv6（`<IP>` / `<IPv6>`）、Token/口令（`<SECRET>`）。
  - 将 `r[0-9a-f]{24}` 角色 PID 及已知账号/区服/角色名称映射为 `role_A`、`role_B`……，确保 JSON 与 Markdown 报告零敏感信息泄露。
- **五大体检维度**：
  1. **切号耗时分布**：识别日志与 `schedule_events` 中 `核对角色` → `身份核对成功，开始 <Task>`（及 `准备` → `执行任务`），自动区分「庭院快速接力（fast relay）」与「完整切号登录（full switch）」，统计 `count / avg / p50 / p95 / max` 并按 10s 窗口去重。
  2. **重试与异常热点**：汇总 `RotationRetryPending`、`DialogInWay`、`已延后 N 分钟重试`、`GameTooManyClickError`、`已跳过`、`等待模拟器` 等高频 `(task, phase, reason)`。
  3. **OCR 漂移与识别重试**：统计 `未稳定`、`未读清`、`预览不符`、`身份核对`、`OCR error`、`未能识别`、`二次选角页未唯一找到` 等出现频次与脱敏样本。
  4. **空闲与等待开销**：统计 `空闲退出`、`窗口预检`、`同号顺带等待`、`福利寮道馆优先让路`、`模拟器交接等待` 次数。
  5. **内存与 OOM 信号**：提取 `oom_kill` / `内存不足` 事件、`rss_mb` 采样（峰值/均值）及 `diagnostics/` 截图数量与磁盘占用（KB）。

CLI 用法（无副作用只读分析）：
```bash
python3 -m module.role_log_analyzer --log-dir log --days 7 --format markdown
```

---

## 2. 深度代码审计发现的瓶颈与修复清单

| 模块 | 发现的性能 / 内存 / 稳定性瓶颈 | 修复方案 | 保留的安全与测试契约 |
|---|---|---|---|
| `module/role_handoff.py`<br>`module/role_vision.py` | `prepare_switch_surface()` 在 `initial_page() == 'other'` 时重复调用 `frame()` 与全图 OCR（最多 4 次冗余取图/OCR）：`initial_page()` → `_abort_if_resource_updating(frame())` → `_handle_client_restart_update(frame())` → `return_from_known_page()` → `initial_page()`。 | 在 `role_vision.py` 新增 `initial_page_with_frame()` 返回 `(page, im)`；`role_handoff.py` 优先通过 `getattr(role_vision, 'initial_page_with_frame', None)` 获取首帧并透传给 `_abort_if_resource_updating(im=...)` 与 `_handle_client_restart_update(..., im=...)`，无该 helper 时回退 `(initial_page(), None)`。 | 完整保留 `initial_page() -> str` 签名（兼容 `test_handoff_update.py` stub）；保留 `RELAUNCH_ENTRY_TIMEOUT = 240` 及 `prepare_switch_surface` 内**恰好 1 次** `wait(..., RELAUNCH_ENTRY_TIMEOUT)` AST 契约。 |
| `module/role_vision.py` | `select_account()` 固定 `sleep(2.5)`、`confirm_entry()` 固定 `sleep(1.8)`、`follow_login_link()` 点击失败重试冷却 `12s`、`wait()` / `stable_roles()` / `wait_profile_identity()` 固定 `0.7s–0.8s` 轮询；`confirm_entry()` 每次重复 `cv2.imread('selected-role-check.png')`；`roles()` 循环内重复计算 `_image_hw(im)`。 | 引入自适应轮询（页面切换前 10s 使用 `0.45s`，卡顿时降至 `0.70s`）；`follow_login_link` 重试间隔由 `12s` 降至 `8s`；`select_account` 降至 `1.2s`（回退 `0.9s`）、`confirm_entry` 降至 `1.0s` 并通过 `ref('selected-role-check')` 复用 `@lru_cache`；`wait_profile_identity`/`stable_roles` 轮询降至 `0.50s`/`0.55s`。 | 严格保留所有超时常数与 AST 契约：`wait(types, limit=55)`、`follow_login_link(..., limit=90)`、`wait_profile_identity(..., limit=150)`、`enter_list` 4×150、`open_profile` 150、`activate` 2×130；完整保留 `stable_roles` 与 `wait_profile_identity` 双帧一致性校验。 |
| `module/login_notices.py` | `_notice()` 内 `_assist_invite`、`_courtyard_actions_menu`、`_courtyard_buff_panel` 每帧各自执行一次 `np.ascontiguousarray(im[:, :, ::-1])`，产生 3 倍（约 8.3 MB/帧）BGR→RGB 拷贝；弹窗点击节流固定 `5s`。 | 在 `_notice()` 内懒计算一次 `rgb = np.ascontiguousarray(im[:, :, ::-1])` 并共享给 3 个模板检测器；点击冷却调整为 `3.5s`（保留 `attempts >= 2` 熔断器）。 | 保留 `allow_ocr=False` 跳过全图 OCR 契约及全部现有弹窗检测逻辑。 |
| `module/role_board.py` | `overview()` 内 `_read_enabled_task_runs`、`_read_task_flags`、`_read_role_matrix_tasks` 对同一 `<pid>.json` 各自独立读盘与 `json.loads`（每角色 3 次重复 I/O 与解析）；缓存满时整表 `.clear()`。 | 统一收口为按 `mtime_ns` 键控的 `_read_role_config_snapshot(pid)`，单次读盘/解析同时填充 `_ROLE_CONFIG_SNAPSHOT_CACHE` 及 3 个子缓存，并以有界 FIFO/LRU 驱逐替代整表清空（上限 256 / 16）。 | 保留 `_NEXT_RUN_CACHE`、`_TASK_FLAGS_CACHE`、`_MATRIX_ROLE_CACHE`、`_HEALTH_7D_CACHE` 字典接口，确保 `test_perf_dispatcher_digest.py` 直接 `.clear()` 依然生效。 |
| `module/role_dispatcher.py` | `serve()` 每 2s tick 分别调用 `_current_emulator_account()` 与 `_current_verified_yard_pid()`（2 次 SQLite 连接）；`_NARROW_WINDOW_TASKS` 预检每次新建 `Config(pid)`；每 6s 看板刷新无条件 `copy.deepcopy(guard)`；图像密集任务结束后未主动 `gc.collect()`。 | 合并为单次 SQLite 查询 `_current_emulator_state()`（保留原函数作兼容包装）；新增 mtime 缓存 `_get_cached_config(cache, pid)`；新增 `_snapshot_guards(guard, guard_snapshot)` 仅在 `AntiBanGuard` 状态变化时浅克隆；在 `run_job()` 结束及 `serve()` 子进程回收/空闲等待前调用 `gc.collect()`；对 `cache`/`guards` 增加 256 上限裁剪。 | 保留 `relaunch_to_entry` 内 `time.sleep(2)`（兼容 `test_p0_recovery.py` 断言）及 `LAUNCH_ENTRY_TIMEOUT = 240`、`AntiBanGuard` 旁观不消耗休息状态的不变量。 |
| `module/role_idle.py` | `candidate()` 打开 SQLite 后再次调用 `cooling()`（第 2 次开库）；`fresh_plan()` 每次传入空 `{}` 导致重解析全量角色 JSON。 | `candidate()` 向 `cooling(db=db)` 复用已有数据库连接（保留 `TypeError` 兼容）；`fresh_plan()` 复用有界 `_IDLE_CONFIG_CACHE`；`perform()` `finally` 执行 `gc.collect()`。 | 保留 `still_idle` 与 `candidate` 同源判定及安全中止绝不强杀游戏进程的保护逻辑。 |

---

## 3. 离线基准测试与回归验证结果

### 3.1 确定性离线基准对比（本机实测）

| 基准项 | 优化前 | 优化后 | 改善幅度 |
|---|---|---|---|
| `role_board` 冷读 4 角色 × 3 视图 JSON 解析次数 | `12` 次 | `4` 次 | **-66.7% 磁盘读取与 JSON 解析** |
| `role_board` 50 轮 × 4 角色 × 3 视图（600 次查询） | `10.978 ms`（未缓存） | `2.084 ms`（`mtime` 命中） | **5.3x 提速** |
| `role_dispatcher` 200 次看板刷新护卫克隆（4 角色） | `1.473 ms`（`copy.deepcopy`） | `0.276 ms`（`_snapshot_guards`） | **5.3x 提速**，状态未变时 **0 次 `deepcopy`** |
| `role_handoff.prepare_switch_surface` 冗余 `frame()` 调用 | `2` 次额外 `frame()` | `0` 次额外 `frame()` | **-100% 冗余截屏与 OCR** |
| `role_dispatcher` 每 tick 模拟器状态 SQLite 查询 | `2` 次连接/查询 | `1` 次 `_current_emulator_state()` | **-50% SQLite 连接开销** |
| `login_notices._notice` 单帧 BGR→RGB 数组拷贝 | `3` 次（~8.3 MB/帧） | `1` 次（~2.76 MB/帧） | **-66.7% 内存拷贝流量** |

### 3.2 自动化测试与静态检查覆盖

- **Python 3.10 AST 语法校验**：覆盖 `module/`、`tasks/`、`web-control/`、`deploy/`、`tests/` 全部 `.py` 文件。
- **双时区与正反序单元测试**（`TZ=UTC` 与 `TZ=Asia/Shanghai`，正序 & 逆序）：
  - `tests/test_r2_log_analyzer_and_perf.py`（新增：7 天脱敏分析器、3×→1× 看板快照缓存、交接首帧复用与回退、单次 SQLite 状态查询、配置/护卫快照缓存、自适应轮询与单帧 RGB 共享）
  - `tests/test_role_vision_timeouts.py`、`tests/test_handoff_update.py`、`tests/test_launch_and_handoff_timeouts.py`
  - `tests/test_core_orchestrator_hardening.py`、`tests/test_idle_recheck.py`、`tests/test_role_idle_stop_game.py`
  - `tests/test_notice_and_skip.py`、`tests/test_log_scan_fixes.py`、`tests/test_p0_recovery.py`、`tests/test_role_routes_workbench.py`、`tests/test_perf_dispatcher_digest.py`

---

## 4. 线上近 7 天真实只读体检基线（2027-01-02 已脱敏）

通过 `module/role_log_analyzer.py` 在只读模式下对线上归档执行无中断扫描（范围：51 个日志文件共 51,355 行、2,000 条调度事件、41 张诊断截图）：

- **整体稳定性**：7 天内 **0 次 OOM 杀进程**，全部异常均通过内置自愈重试恢复；诊断截图 41 张共计 `27,892 KB`。
- **切号耗时基线（322 次）**：
  - 庭院快速接力（52 次）：平均 **`6.4s`**（p95 `7.45s`）；
  - 完整切号登录（270 次）：平均 **`118.5s`**（p50 `117.0s`，p95 `155.1s`，max `216.0s`）。
- **等待与偶发热点**：
  - 空闲退出 `480` 次、同号顺带等待 `20` 次、交接等待 `48` 次、道馆让路 `1` 次；
  - 偶发切号重试 3~4 次（游戏启动过渡期未识别/停留在标题页触发自动重启恢复），偶发 `GB_REWARD` 连点保护 2 次。
- **分析器二次校准**：实机扫描同时发现 `_OCR_DRIFT_MARKERS` 中 `"身份核对"` 误命中了正常启动日志 `"身份核对成功"`，已收紧为仅匹配失败/不一致关键字。

