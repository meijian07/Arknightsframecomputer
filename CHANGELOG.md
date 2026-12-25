# Changelog

本项目版本变更记录遵循 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/) 风格。

## [Unreleased]

## [1.3.2] - 2026-12-25

### Added
- 新增进关自动计数机制：黑屏、加载页与标题淡出暗态阶段点「开始」保持待机（面板提示「等待进关」），战斗正式开始、右上角按钮跳亮白后立即自动计数；退出关卡切黑屏快速回到待机态。

### Changed
- 参考 AFA（`arknights-frame-assistant`）优化进关触发与多环境兼容：经历暗态过场后支持由亮白倍速键主触发（鼠标悬停挡住暂停键时也能第 0 帧精准开算），并扩展官服 / B 服 / 外服注册表 `uiScaler` 只读查找。
- 主面板底部战术轴进度条在空轴或未加载轴时固定显示满条（100%）。

### Fixed
- 修复 `bridge.py` 在游戏 `ui_scaler=0.0` 时被 `or 1.0` 误覆盖成 `1.0` 导致倍速框偏移的问题。
- 放宽倍速模板 2D 偏移搜索范围与 ±1px 精修、将零平移快接受门槛调整为 `0.72` 并改按对齐后切片判定亮白，修复 `1680x1050` 及缩放偏移下 `1X` 误判 `2X` 或漏检。
- 为暂停键补充 ±4% / ±8% 小幅纵向容错（严格校验双平行竖条几何），兼容 `1600x1024` 等非标准比例且不误判暂停三角 `▶`。
- 补充 6 项专项单测，并修复 `tools/check_features_scale.py` 缩放对比的控制变量缺陷。

## [1.3.1] - 2026-12-24

### Changed
- 开源协议由 MIT 切换为 CC BY-NC-SA 4.0（同步更新 `LICENSE` 与 `pyproject.toml`），并按 v1.3 架构与 PRTS Studio 界面全面重写 `README.md`。

### Fixed
- 修复鼠标光标遮挡暂停键导致暂停态误跑表问题（基于 `Desktop 2026.12.23 - 16.54.54.01.mp4`）：`features.py` 新增暂停键「双平行竖条 + 中间暗缝」几何校验与 `PauseReading.occluded` 标记，`battle_gate.py` 接入遮挡保持、费用条推进解锁与边界静止停表保护，`counter.py` 与 `state.py` 同步防护，并补充 2 项专项单测（85/85 通过）。

## [1.3.0] - 2026-12-23

### Added
- 建立分层 Agent 项目日志体系：精简顶层 `AGENTS.md`，新增 `docs/decisions/ADR-0001-clock-first-architecture.md`、`docs/devlog/` 迭代日志与本 `CHANGELOG.md`。
- 新增 `src/akframe/log.py` 统一滚动文件日志基础设施（落盘至 `out/afc.log`）。
- 新增 `pyproject.toml`、`tests/` 统一回归入口与 GitHub Actions CI（`ci.yml`）及 Release 门禁校验。
- 新增 `src/akframe/vision/bar.py`：基于彩色饱和度 + 多行一致性的抗鼠标光标遮挡检测，输出 `OCCLUDED` 与观测置信度。
- 新增 `src/akframe/engine/`（`ClockFirstCounter`、`ClockIntegrator`、`BattleGate`、`BarCalibrator`）：挂钟主驱动 + 费用条 `fp24` 观测校准引擎，解决头几帧死区、低回费（25%/负费）漏帧与光标遮挡误差。
- 新增 `tools/extract_golden.py` 与 `tools/eval_golden.py`：实机短录屏黄金 ROI 切片提取与新旧引擎同场评测工具。
- 建立「真实像素回归测试体系」：随仓库纳入 5 段轻量级真实像素微片段（`tests/fixtures/real_clips/*.npz`，总计 1.74 MB），新增 `tests/test_real_golden.py`（CI 必跑 5 段微片段 + 本地自动跑全量 10 段固定档/自动档双模式回归）并补充 `RateEstimator` 纯负费/污染周期过滤及 `ClockFirstCounter` 状态迁移/校准开关专项单测。
- 新增 Stage 3 前端主题与多轴管理模块：`src/akframe/ui_theme.py`（灰黑磨砂色板与 2× 超采样 `PillButton` / `SegmentedModeBar`）、`src/akframe/timeline_store.py`（`maps/` 轴文件库 CRUD、搜索、排序与多选批量删除）及 `src/akframe/timeline_editor.py`（分栏式实时语法高亮轴编辑器，支持 `+ 当前帧`、`按帧排序`、`A-/A+` 字号调节与拖拽导入），并补充 `tests/test_stage3_ui.py`。
- 新增 **AFC PRTS Studio** 现代桌面 WebView 前端套件（`src/akframe/web/`）：基于本机 `aiohttp` + Win32 无边框圆角宿主（`AFCBorderlessMainHost`）+ Edge/Chrome `--app` 独立多窗体架构，提供支持标准/精简双态与四档自适应提词器的主面板，以及「`AFC · 轴库与编辑器`」「`AFC · 设置与校准`」两个独立原生二级窗口，并新增 `tests/test_studio_web.py`。
- 新增游戏路径自动检索与启动联动模块（`src/akframe/launcher.py`）及设置页「启动与退出」第 4 页签：纯标准库实现（`--watch-game` 零重型依赖低占用驻留），支持四级自动检索明日方舟 PC 端与主流安卓模拟器（MuMu / 雷电 / BlueStacks / 夜神 / 逍遥）、手动添加 `.exe` 与默认启动目标、可选通过免管理员 `HKCU\Run\AFC_GameAutoStart`（及用户启动目录 `.vbs` 兜底）在启动游戏时自动弹出主面板并绑定窗口（保持手动点开始）、启动 AFC 时联动启动默认游戏以及随游戏进程关闭自动退出，并新增 `tests/test_launcher.py`。
- 新增第四套主题 **`aurora`（极光幻境）**（深空靛蓝底 + 青绿/紫罗兰极光渐变高亮）及 PyInstaller 打包配置（`akframe.spec`、`build_app.ps1`、`server.py` `_resolve_static_dir`）。

### Changed
- `run_monitor.py` 新增 `--ui studio|tk|browser|headless` 与 `--port` 启动选项（默认启用 `studio` 新界面，通过 `--ui tk` 完整保留原经典面板）。
- 补全 `.gitignore`，覆盖 `tmp_*.py`、`videos/`、`*.mp4`、`*.log`、`.pytest_cache/` 等本地产物。
- `LiveMonitor` 默认启用 `ClockFirstCounter`（可通过 `engine='pixel'` 切回旧引擎），改用 `ScreenGrabber.grab_rois` 减少约 87% 内存拷贝，并加 `RLock` 保障线程安全。
- 完成 Stage 3 主面板与提词滚轴重构：`src/akframe/ui.py` 支持「缩略态 `compact` / 正常态 `normal` / 展开态 `expanded`」三态平滑切换；`src/akframe/win32.py` 与 `src/akframe/settings.py` 增加 Win11 沉浸暗色磨砂、1ms 多媒体时钟精度及 `ui` 偏好持久化；`src/akframe/scale.py` 与 `src/akframe/scale_render.py` 升级为暗色磨砂卡片、`-%df` 倒计时徽章、`现在` 胶囊、上下渐隐与可调字号梯级渲染，配合指数平滑帧差插值提升滚轴流畅度。

### Fixed
- 修复 `Studio` 默认桌面模式在 Edge 进程复用/置顶遮挡下「打不开来」的问题：`desktop.py` 改用 `_ever_found_hwnd` 精准判定关窗避免秒退、强制设置二级窗口宽高与左偏位置并同步置顶/抬至主窗之前；`server.py` 增加活跃 WebSocket 禁退出与 8 秒无原生窗自动拉起默认浏览器兜底；`run_monitor.py` 在缺少 Web 依赖时自动回退 `--ui tk`。
- 完成 PRTS Studio 体验打磨与 bug 清零（2026-12-20 ~ 2026-12-21）：编辑器 `+ 备注` 换行插入与 `备注` 泳道实时展示、右侧预览勾选支持部分帧批量平移与 Shift 连续多选；主面板右上角 5 符号按钮（对角、齿轮、横线、方框、叉）与底部折叠/展开四档提词器、打点直接入库 `maps/`、120Hz 宿主线程平滑拖拽及位置/状态持久化；补充跨窗 `timelines_updated` 广播、编辑器撤销/重做与未保存 `*` 保护、轴图同帧节点垂直微错位与悬停 Tooltip、全局 Toast 反馈、倒计时音 `试听`、无绑定窗口回费切档修复，以及静态资源 `Cache-Control: no-store` 防缓存。
- 修复 `src/akframe/launcher.py` 中 `.lnk` UTF-16LE 路径正则误用 `str` 模式导致的 `TypeError`，并改为轻量 JSON 读取配置确保 `--watch-game` 零 `numpy`/`PIL`/`aiohttp`/`win32` 导入；将未签名打包态报错 `[WinError 5]` 的 `schtasks.exe` 迁移为免管理员 `HKCU\Run` + Startup `.vbs` 兜底并修复 `launch_game_on_start` 路径发现兜底。
- 完成 2026-12-22 ~ 12-23 前端与校准修复：屏蔽 Edge 首次运行登录弹窗（`desktop.py`）并加固 `WS_EX_TOPMOST` 置顶守护；统一主题色并修复 `.btn-xs` 高度层叠与精简模式展开键隐藏规则；重构 `BoxPickModal` 8× 放大镜框选（HiDPI 对齐、4px 拖动手势阈值、三路 ROI 同显、微调控件迁入弹窗并支持 `target=bar|pause|speed`）；将计轴器展开/收起键 `#btn-toggle-prompter` 移至计轴器底部并对称翻转图标。
- 修复满费单帧步进严重漏帧与少 1 帧滞后问题（基于 `22.37.09.01.mp4` 与 `00.11.26.04.mp4`）：
  1. `features.py` `read_speed()` 新增偏移缓存快路径（`_SPEED_SHIFT_CACHE` + `_SPEED_FAST_ACCEPT=0.72`）、奇偶对齐 2× 降采样向量化 2D 搜索 `_search_speed_2d()` 及局部 `33×111` 切片归一化 `_norm_patch()`，将 `2560×1483` 下零平移失配耗时由 `21.8ms` 降至稳态 **`0.307~0.341ms`** / 冷搜 `2.359ms`（提速 ~65×）；
  2. `live.py` 在满费态（`MAX`/`MAX_FADE`）跳过无效 `snap_bar_left`（`EMPTY` 态放宽重试间隔至 `SNAP_EVERY * 4`）；
  3. `engine/counter.py` 新增 `MAX_SHORT_STEP_MIN_F = 0.55` 满费非子弹时间单帧短步落定（过滤极短空按与 `0.2X` 子弹时间），并经 15 段黄金切片遮蔽费用条全量验证（14 段正常战斗片 1X/2X/子弹时间/单步均无系统偏快，误差控制在 `±1` 帧左右）。
- 修复 `features._left_white_run` 将均匀 146 灰误判为左端白条导致 `check_demo.py` 3 项满费失败的问题。
- 修复 `features.read_bar` 在 HDR PQ 暗态还原分支漏更新 `grey146_core` 导致满费失效的问题。
- 修复 `geometry.measured_for` 将带裁边右边距的 `2558×1494` 误套用到标准 `2560×1600` 的问题。
- 修复 `win32._Surface.__init__` 失败分支 `DeleteDC` 泄漏与 `state.FrameResult.err` 错填 `last_k` 的问题。
- 修复 `BattleGate` 在真正暂停态误累加 `_track_still_s` 导致暂停 >= 0.35s 后解暂停单帧步进被 `bar-still-freeze` 吞帧的问题，同时保留鼠标遮挡暂停键持续冻结保护并在 `ClockFirstCounter` 透出 `FrameResult.warn`。
- 修复 `BarCalibrator` 负修正未同步回拨 `CostTiming` 参考相位导致反复灌入刹车死锁，以及 `ClockIntegrator.apply_correction` 倒扣 `frac` 引发显示时间倒退的问题（新增 `CostTiming.rewind_one_frame`、连续区间残差与 `MAX_BRAKE_F` 上限）。
- 修复 `ClockFirstCounter` 在切入真正暂停态时丢弃延迟 1 帧渲染的费用条推进证据的问题：新增 `POST_PAUSE_OBSERVE_S=0.12s` 暂停后正向补齐窗口，实机 19 段帧操录屏在 60fps / 120Hz / 早 1 帧切回边界下均精确命中 48/48 帧。
- 修复实机单帧步进 5 大漏帧根因（基于 `Desktop 2026.12.10 - 10.36.54.01.mp4` 完整 30 帧周期单步录屏）：
  1. `live.py` 采样线程优先级恢复为 `THREAD_PRIORITY_NORMAL (0)`，消除游戏/录屏高负载下 `BELOW_NORMAL` 调度饥饿引起的 50~80ms 抓屏抖动；
  2. `ClockFirstCounter` 对 `pause -> run` 上升沿首拍 `dt` 做 `RESUME_EDGE_MAX_DT=0.020s` 限幅，防止 50~80ms 抓屏抖动首拍注入 `+2.4` 帧进而灌爆 `_brake_f`；
  3. 新增持续暂停态抖动跨步捕获（`TRACK->TRACK` 正向跳变或高位 `TRACK->EMPTY` 回卷需连续稳定 ≥2 拍且经 `BarCalibrator.observe_pause_step` 校验，对暂停态光标闪过零误触发）；
  4. 新增短突发段追踪与 `post_pause` 精确落定（支持 `fill` 已在 `run=1` 16.7ms 内跳变、首次中段起锚相位差与 `.88~.999` 贴边未进位自动补齐，正向补齐时清除冲突 `_brake_f`，并在 `auto` 未锁档期间对非子弹时间短步进提供速率无关的物理下界补齐）；
  5. 查明 `2560×1483` 30fpc 真实周期 28 vs 29 非零宽度的根源为 `fp24.CostTiming` 第 11 费边界周期后进入第 12+ 费相位（`[0, 7..211, 218]`），为 `BarCalibrator` 补齐后期周期 `fill=218` 满条末帧升级与 `218 -> EMPTY(0)` 回卷补齐（`synthesis.py` / `fp24.py` 零改动，旧回归 100% 兼容）。
- 修复开局第一费死区只记 28 帧与 120/240 帧前几帧单步卡顿/骤跳问题（基于 `15.37.15.06.mp4` 与 `20.04.16.02.mp4`）：
  1. `ClockFirstCounter.mark_zero_start(fill)` 保留空条起点基线并在首次起锚时精准补齐开局死区 `k` 帧（放宽 `2 <= k <= 16` 覆盖 240fpc）；
  2. 新增静止空按超前钳位与 `_empty_tap_brake_f` 守恒抵消，避免空按导致后续 `+7px` 跳变拒收进位；
  3. 新增 `BarCalibrator.is_plateau_frame` 与 `_settle_unobservable_short_step`（`DEADZONE_SETTLE_S=0.040s`），使 120/240fpc 头帧死区与合法双帧平段在实机短窗单步下依次平滑输出 `1, 2, 3, 4, 5, 6`，同时将短突发段 `min_step_px` 下限放宽至 `1`（扩展本地黄金集至 13 段并新增 6 项专项单测）。
- 修复 120 帧/费满条回卷后偶发跳变至 `121 | 00:04.03` 或卡在 `119 | 00:04.00` 的同步缺陷（基于 `Desktop 2026.12.15 - 20.53.50.07.mp4`）：
  1. 移除 `BarCalibrator.observe()` 静止早退分支中的静默 `clamp_stationary_fill()`，防止子弹时间静止停顿造成 `clock` 相对 `calibrator` 超前 1 帧而在满条回卷时连跳 `121`；
  2. 将 `ClockFirstCounter._apply_positive_calib()` 改为先守恒抵消 `clock._brake_f`（维护 `clock - brake == calibrator`，偏差归零）再施加正向余量，并放宽回卷补齐上限至 `1.25` 帧消除 `-2%` 偏慢挂钟卡在 `119.98`；
  3. 扩展本地黄金集至 14 段（`14_120_1x_bullet_wrap.npz`）并新增 2 项专项单测（现共 53 项单元与回归全绿）。
- 将「满条到空条（`TRACK -> EMPTY`）」回卷设为最高优先级绝对锚点并消除残余同步飘移（基于 `Desktop 2026.12.15 - 23.28.52.10.mp4`）：
  1. `BarCalibrator` 新增 `_align_on_empty_wrap()` 与 `_max_wrap_snap()`（`3..6` 帧窗口），无论连续运行还是切回暂停均直接将 `TRACK(high) -> EMPTY(0)` 吸附到新周期第 0 帧（绕过死区、`DAMPING` 与 `1.25` 截断），挂钟超前跨入新周期时守恒回拨参考相位并施加刹车（零倒退），直接解决向下取整停在 `119 | 00:03.99` 问题；
  2. `ClockFirstCounter` 修复开局超前起锚、中盘 `set_calibration_enabled(True)` 误刹车、`post_pause` `track_step_fwd` 同步、运行态抵消刹车，并新增 `_snap_wrap_clock_boundary()` 使 `auto` 未锁档及已标定回卷在 `.50+` 向上落定整帧；
  3. 扩展本地黄金集至 15 段（`15_120_1x_step_wrap.npz`）并新增 5 项单测：58 项快速测试与回归 **58/58 OK**，全量 15 段黄金切片固定档与 `--fpc auto` 双模式 **15/15 PASS**。
- PR #1（`6d7e480`）：修复轴解析将关卡名 `1-7` 误判为第 1 帧的问题。

---

## [1.1.2] - 2026-10-27

### Fixed
- 修复部署 / 拖拽遮罩被误判成满费：新增 `MAX_COVER`，用 `grey146_core`（`146±3`）区分真满费、遮罩与暗态正常白条（`154`）。
- 修复暗态暂停键读不到的问题（改用 99 分位相对阈值）。
- 修复 `_left_white_run` 不认条槽左端抗锯齿导致整段读 0 的问题。
- 打轴器字号调整为 22px，无空格操作占满整行；修复横向拖动露出右侧黑块。
- 任务栏小尺寸图标（16–48px）重绘为像素级简化标。

## [1.11] - 2026-10-25

### Changed
- 程序更名为 AFC，新增 AFC 标志与 Windows 图标。

### Fixed
- 修复 2X 下减号框压到数字横腰导致误判负费。
- 修复 2X 下大数字刷新晚约 2 帧。
- 修复视频补帧虚影被算进费用条填充。

## [1.1.0] - 2026-10-11

### Added
- 启动起锚、周期边界锚点、满费锚点与布局边界回归。
- GitHub Actions Windows Release 自动构建流程。
