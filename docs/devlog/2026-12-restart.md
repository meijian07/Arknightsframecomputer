# 2026-12 AFC 重启与核心引擎重构日志

## 2026-12-08 · 阶段 1（工程地基与止血）+ 阶段 2（挂钟主驱动引擎与抗光标遮挡）收口

### 1. 本轮目标与边界
- **目标**：重建分层 Agent 项目日志与测试/CI 门禁，修复全量摸底发现的现存 Bug 与并发竞态，并将核心计数引擎升级为「挂钟主驱动 + 费用条观测校准 + 多行一致性抗鼠标光标遮挡」，配套黄金 ROI 切片离线评测闭环。
- **范围界定**：本轮聚焦后端计数引擎、视觉抗遮挡、采样线程安全与工程规范；阶段 3（计轴器前端升级，借鉴悬浮胶囊 + 倒计时环）留待本阶段实机验证后启动；离线视频识别链路冻结不动。

### 2. 关键改动清单
- **Agent 项目日志与工程规范**
  - `AGENTS.md`：精简为 <150 行顶层入口索引与红线不变量。
  - `docs/decisions/ADR-0001-clock-first-architecture.md`：归档「挂钟主驱动 + 费用条观测校准」架构决策。
  - `docs/devlog/README.md`、`docs/devlog/2026-12-restart.md`、`CHANGELOG.md`：建立迭代工作日志与版本变更记录。
  - `.gitignore`：补全 `tmp_*.py`、`videos/`、`*.mp4`、`*.log`、`.pytest_cache/` 等本地产物规则。
  - `src/akframe/log.py`：新增滚动文件日志（默认 `out/afc.log`），消除打包 `console=False` 后报错静默。
  - `pyproject.toml`、`tests/test_regression_suite.py`、`.github/workflows/ci.yml`、`.github/workflows/release.yml`：搭建 `unittest`/`pytest` 双兼容统一回归入口与 CI / Release 门禁（含 `tag == __version__` 校验）。
- **现存 Bug 与线程安全修复**
  - `src/akframe/features.py`：修复 `_left_white_run` 误把均匀 146 灰判成左端白条（修复 `check_demo.py` 3 项满费失败）；修复 HDR PQ 分支漏更新 `grey146_core`；接入 `vision/bar.py` 抗光标遮挡管线并在 `BarReading` 增量暴露 `confidence`/`occluded`/`occluded_cols`。
  - `src/akframe/geometry.py`：`measured_for` 禁止将带非零 `right_margin_unit` 的异常裁边实测条目泛化套用到标准 `2560×1600`。
  - `src/akframe/win32.py`：修复 `_Surface.__init__` 失败分支 `DeleteDC` 泄漏；新增 `ScreenGrabber.grab_rois` 直接从 DIB 视图切 ROI，免去 ~2.1MB 外接矩形整块拷贝。
  - `src/akframe/live.py`：新增 `RLock` 保护配置变更与采样并发；在线 `snap_bar_left` 单拍 `tries=1` 消除 30~50ms 同步连抓抖动；默认接入 `engine='clock_first'`（可切回 `'pixel'` 对比）。
  - `src/akframe/state.py`：修复 `FrameResult.err` 错填 `last_k` 的 bug。
- **阶段 2 新计数引擎与抗光标遮挡**
  - `src/akframe/vision/bar.py` & `src/akframe/vision/__init__.py`：基于彩色饱和度 + 纵向多行一致性检测光标污染列，支持局部行主簇还原与前沿强遮挡 `OCCLUDED` 标记。
  - `src/akframe/engine/`（`clock_integrator.py`、`battle_gate.py`、`bar_calibrator.py`、`counter.py`）：落地 `ClockFirstCounter`，实现非负挂钟主驱动（根治头 1~4 帧死区与 25%/负费低回费漏帧）+ `fp24` 费用条轻度闭环校准（遇 `OCCLUDED`/满费自动拒收、不倒退帧号、不硬掰整周期）。
  - `tools/extract_golden.py` & `tools/eval_golden.py`：黄金 ROI 切片提取与新旧引擎同场逐帧评测工具。

### 3. 验证与实测数据
- 统一回归：`python -m unittest discover -s tests -v`（覆盖原有 15 项核心回归 + 18 项新增专项单测，详见本次收口实测输出）。
- `tools/check_demo.py`（默认走新 `ClockFirstCounter`）：20/20 全部通过，60 帧周期中位 `60..60`，打轴触发延迟 `0..0 帧`。

### 4. 新发现与遗留风险
- 发现 `codex-bridge` 在本机底层走 Windows `cmd.exe`，执行 PowerShell cmdlet 会报错超时；后续调用需在 Prompt 中显式限制使用 `cmd` / `python` 命令并严控 `timeout_ms`。
- 目前尚未录入真实游戏录屏黄金切片；待用户提供 3~4 段 10~20 秒实机短片（25% 减费、鼠标划过费用条、快速部署、满费切换）后，即可用 `extract_golden.py` + `eval_golden.py` 做实机逐帧误差调参。

### 5. 下次接续入口
1. 如需实机检验新引擎：运行 `python run_monitor.py` 实测，或录制短片运行 `tools/extract_golden.py` → `tools/eval_golden.py`。
2. 确认无误后，进入 **阶段 3：拆分 `ui.py` 并升级计轴器前端**（借鉴参考视频的紧凑悬浮胶囊 + 倒计时环设计）。

---

## 2026-12-09 · 实机录屏诊断与 4 项核心误判修复

### 1. 本轮实机反馈问题
- 基于 3 段报错复现视频与 `C:\Users\meijian\Videos\测试视频` 中 5 段标准素材（全界面、1X/2X、1X/2X 负费），逐帧定位并修复：
  1. **1X/2X 识别错乱**：客户区 `2560×1483` 下数字相对旧模板水平偏移 8~10px，零平移 NCC 把 `2X` 算成 `0.07`、`1X` 误匹配成 `2X`（`0.60`）。
  2. **莫名减速（卡 6 帧/秒）**：2X 读成 `nan` 导致 `BattleGate._bullet` 触发一次子弹时间后无法解除；且单拍空白即切 6 帧/秒过于激进。
  3. **干净费用条误报 `OCCLUDED`**：真实费用条在 `bar_band` 顶部 2 行压着条槽上缘暗灰过渡，原 `ROW_SPREAD_TOL=28` 把干净灰白条误杀达 35%。
  4. **鼠标遮挡暂停键 / 退出弹窗继续计时**：按钮不可见或被遮挡时原门控沿用运行态，缺少费用条静止兜底保护。

### 2. 关键改动
- `src/akframe/vision/bar.py`：移除会误杀上下渐变边沿的纵向极差阈值，聚焦彩色饱和度污染检测与未着色行主簇还原。
- `src/akframe/features.py`：`read_speed` 在零平移全局最高分 `< CORR_2X_MIN (0.60)` 时，对所有数字模板统一执行小范围 2D 平移兜底搜索（实测 1X=0.818 / 2X=0.812）。
- `src/akframe/engine/battle_gate.py` & `counter.py`：解除 `_bullet` 粘滞死锁；拖拽空白加 4 拍防抖；新增自适应「非满费条静止防误跑保险丝」（`bar-still-freeze`）。

### 3. 实测验证
- 5 段标准素材 + 3 段复现视频复测：
  - `02_1x_30`：1X 识别 `835/835`（100%），`OCCLUDED` 由 204 → **0**；
  - `03_2x_30`：2X 识别 `687/687`（100%），`OCCLUDED` 由 138 → **0**；
  - `repro_v3`：1X/2X 切换全部正常，`bullet` 误卡死由 1322 帧回落至正常 134 帧；
  - `04_1x_neg` / `05_2x_neg`：负费减号正常命中（`632/1053`、`320/666`）。
- 自动化测试：`check_features_scale.py` 及 `tests/` 全部 33 项回归全绿。

---

## 2026-12-09（续）· 帧级单步操作漏记 3 项核心引擎缺陷修复

### 1. 定位的 3 项引擎缺陷
- 基于实机单帧步进录屏 `Desktop 2026.12.09 - 16.48.05.10.mp4`（19 段操作、真值 48 帧），定位并修复：
  1. **`BattleGate` 暂停期误累加 `_track_still_s`**：原先在 `if paused:` 前累加静止时长，导致暂停 >= 0.35s 后解暂停第 1 帧（费用条尚未跳像素）立即误触发 `bar-still-freeze` 吞掉单帧步进。
  2. **`BarCalibrator` 负修正未回拨参考相位 & `ClockIntegrator` 倒扣小数余量**：`corr < 0` 未回拨 `self.timing`，导致参考相位超前时在连续边沿反复灌入刹车引起死锁；同时 `apply_correction` 直接扣减 `self.frac` 导致显示浮点时间倒退。
  3. **`ClockFirstCounter` 暂停态丢弃延迟渲染证据并吞掉 `gs.warn`**：单帧步进中费用条新宽度常在暂停键切回 ▶ 后第 1 帧才渲染，原暂停分支直接返回 `delta=0, warn=''`，既掩盖 `bar-still-freeze` 告警又丢弃正向补齐证据。

### 2. 关键改动
- `src/akframe/engine/battle_gate.py`：先判定 `in_battle` 与 `paused`；非战斗 / 真正暂停 / 显式子弹时间 / 非有效 `TRACK` 时清零 `_track_still_s`（并同步 `_last_fill`），仅在非暂停活跃态累加；触发 `bar-still-freeze` 时不清零 `_track_still_s` 以保持持续冻结保护。
- `src/akframe/fp24.py` & `src/akframe/engine/bar_calibrator.py` & `src/akframe/engine/clock_integrator.py`：新增 `CostTiming.rewind_one_frame` 与 `BarCalibrator._shift_timing` 双向同步参考相位；改用离散帧区间有向距离计算连续残差（`shift == 0` 恒为 0，消除合法亚帧余量误刹车）；`ClockIntegrator.apply_correction(corr < 0)` 改为全额入 `_brake_f`（带 `MAX_BRAKE_F=6.0` 上限）且不再倒扣 `frac`，确保整数与浮点帧号严格单调非降。
- `src/akframe/engine/counter.py`：保留 `gs.warn` 透出；在真正暂停起锚与切入真正暂停后的 `POST_PAUSE_OBSERVE_S=0.12s` 稳定窗口内调用 `calibrator.observe(..., post_pause=True)`，仅做正向延迟推进补齐；活跃态向校准器传入未刹车原始 `unbraked_df` 避免负修正被重复扣减。

### 3. 实测验证
- 全量单元测试：`python -m unittest discover -s tests -v`（原有 33 项 + 新增 4 项帧级单步/冻结告警/负修正防倒退专项测试，37/37 全部通过）。
- 实机单帧录屏 `16.48.05.10.mp4` 验收：60fps 实录、120Hz 重复采样、暂停键早 1 帧切回极端边界三套场景均达成 **48/48 帧、19/19 段逐段精确匹配**，零倒退、零误触发 `bar-still-freeze`。
- 6 段实机回归视频（`01_all_ui`..`05_2x_neg`、`14.45.01.04`）全量复测无回退：`05_2x_neg` 恢复暂停后误丢的 12 帧（周期中位 59 -> 60），`14.45.01.04` 浮点倒退由 1 降为 0。

---

## 2026-12-09（续 2）· 真实像素回归测试体系收尾与全量验收

### 1. 本轮目标与改动
- **随仓库提交 5 段轻量级真实像素微片段**（`tests/fixtures/real_clips/*.npz`，基于标准库 `ZIP_LZMA` 无损压缩，兼容 `np.load`，总计 **1.74 MB / 1777.7 KB** < 2 MB 预算）：
  1. `clip_01_modal_popup.npz`（`01_all_ui.npz [185:305]`，120 帧，345.2 KB，`fpc=30`，`gt=11±2`）：真实「放弃行动」弹窗全条遮挡（`OCCLUDED=86`、`modal-occluded=83`），实测 `10 (10.30, err=-1)`。
  2. `clip_02_half_bullet.npz`（`06_30_all_states.npz [280:440]`，160 帧，927.3 KB，`fpc=30`，`gt=39±2`）：真实半遮 `>>>` 子弹时间（`bullet-assumed=89`），实测 `39 (39.91, err=+0)`。
  3. `clip_03_2x_neg.npz`（`05_2x_neg.npz [283:403]`，120 帧，266.8 KB，`fpc=30`，`gt=120±2`）：连续 2X + 负费跨 2 个 60 帧周期（`sign.negative` 120/120 命中、`neg_hyst=118`），实测 `119 (119.66, err=-1)`。
  4. `clip_04_1x_frame_step.npz`（`09_1x_frame_step.npz [100:250]`，150 帧，75.5 KB，`fpc=30`，`gt=6±2`）：6 次 1X 单帧步进（含 2 次暂停后延迟 1 帧渲染），实测 `6 (6.01, err=+0)`。
  5. `clip_05_240_bullet_cursor.npz`（`10_120_neg240_1x_bullet_step.npz [6450:6625]`，175 帧，162.9 KB，`fpc=120`，`gt=3±2`）：真实 240 逻辑帧回卷 `-2→-1` + `w=0` 死区子弹时间单帧步进 + 白色鼠标光标横扫费用条与 `-1` 数字（`neg_hyst=173`），实测 `3 (3.10, err=+0)`（旧像素引擎在死区漏计为 `2`）。
- **新增真实像素回归套件 `tests/test_real_golden.py`**：
  - `TestRealPixelMicroClips`（CI 与本地必跑，不跳过）：遍历上述 5 段真实微片段，断言误差 ≤ `tol`、整/浮点零倒退、零误触发 `bar-still-freeze`，并专项校验弹窗遮挡与负费有效识别。
  - `TestLocalFullGoldenBench`（本地存在 `out/golden/*.npz` 时自动运行，CI 缺失时自动 `skip`）：对全量 10 段黄金长切片执行固定档 + 自动档双模式回归，额外断言自动档锁档值与 `meta['fpc']` 一致。
- **补充引擎/速率识别专项单测（`tests/test_clock_first_engine.py`）**：
  - `test_rate_estimator_negative_cycles_and_pollution_filtering`：覆盖纯负费周期（`30×2=60`、`60×2=120`、`120×2=240`）高置信锁档与遮挡/正负混合周期过滤。
  - `test_counter_required_adopt_and_calibration_toggle`：覆盖 `ClockFirstCounter(required=...)`、`adopt()` 完整状态迁移与 `set_calibration_enabled(False -> True)`。
- **同步文档**：更新 `AGENTS.md`（86 行）、`CHANGELOG.md`（`[Unreleased]`）及本日志。

### 2. 全量实测验收
- 本地全量 10 段黄金切片评测（`tools/eval_golden.py out/golden/*.npz --check` 与 `--fpc auto --check`）：固定档 **10/10 PASS**，自动档 **10/10 PASS**（9/10 自动锁定精确档位 30/60/120，`05_2x_neg` 未锁档纯挂钟误差 -1）。
- 全量单元测试：`python -m unittest discover -s tests -v` — **42/42 OK**（本地含 10 段双模式回归耗时 `417.1s`；单独运行 5 段微片段 + 引擎单测 14 项仅 `5.67s`）。

---

## 2026-12-10 · 实机单帧步进 5 大漏帧根因修复与 11 段黄金全量验收

### 1. 28 vs 29 非零宽度核查真相
- 抽取新黄金切片 `out/golden/11_1x_frame_step_30.npz`（来源 `Desktop 2026.12.10 - 10.36.54.01.mp4`，975 帧，`2560×1483`，`fpc=30`，`gt=30±1`，含 30 次有效单步 + 1 次空按 B12），并与 `02_1x_30.npz`、`09_1x_frame_step.npz` 及 `fp24.CostTiming` 逐周期比对：
  - **`synthesis.py` 与 `fp24.py` 公式完全准确，无需改动**。
  - 根因在 `fp24.CostTiming` 累加器截断误差：`SPEED_NORMAL = SCALE // 30 = 559240`，`30 * SPEED_NORMAL = SCALE - 16`。前 10 费（如开局录制的 `02_1x_30`）每周期由 `acc≈0` 起算，呈现 **2 帧 EMPTY + 28 个非零宽度（`7..210`，模型 `7..211`）**；第 11 费因累计 `-160` 跨过 `EPSILON_RAW(167)` 变成 31 帧并在末帧 `phase≈0.99999` 渲染出 **`218px`**，回卷后落于 `acc≈1/30`；**第 12 费起（如中盘录制的 `03`/`09`/`11`）永久处于后期周期相位：1 帧 EMPTY + 29 个非零宽度（`7..210, 218`）**（60fpc / 负费同理，分别在对应边界周期后出现满条末帧 `218`）。
  - 旧 `BarCalibrator` 始终以第 1 费（`acc=0`）初始化，遇到第 12+ 费的 `218` 时 `|211-218|=7 > MAX_PIX_ERR(4)` 被拒收且参考相位提前回卷，导致 B30（`210→218`）与 B31（`218→0`）相继失步漏帧。

### 2. 5 大根因精准修复清单
- `src/akframe/live.py`：采样线程优先级由 `THREAD_PRIORITY_BELOW_NORMAL (-1)` 调整为 `THREAD_PRIORITY_NORMAL (0)`（`_set_normal_thread_priority`），消除高负载下 50~80ms 调度饥饿抖动。
- `src/akframe/engine/clock_integrator.py`：新增 `clear_brake()`，供费用条确认偏慢正向补齐时清除过期冲突的 `_brake_f`。
- `src/akframe/engine/bar_calibrator.py`：
  - 新增 `_full_bar_timing()` 与 `_try_upgrade_late_cycle()`，并在 `_anchor_from_fill()` / `observe()` 中支持后期周期满条末帧 `fill=218` 精确匹配（`pix_err=0`）与 `218 -> EMPTY(0)` 回卷（含 `EMPTY` 已在 `run=1` 内渲染的 `burst_wrapped` 场景）；
  - `observe()` 在 `post_pause & allow_same_fill` 时允许跳过 `prev_fill == bar.fill` 早退，补齐 `run=1` 16.7ms 内已跳变但被死区/阻尼截断的剩余亚帧（单次上限 `<= 1.0`）；
  - 新增 `observe_pause_step()`，用于持续暂停态抖动跨步的单帧正向补齐。
- `src/akframe/engine/counter.py`：
  - `pause -> run` 上升沿 `dt` 限幅 `RESUME_EDGE_MAX_DT = 0.020s`；
  - 追踪短突发段（`_burst_clock_df <= 2.2`、`_burst_bar_moved`、`_burst_wrapped`、`_burst_just_anchored`、`_burst_bullet`），切回 `post_pause` 后精准落定整帧并清除冲突 `_brake_f`，通过 `_align_clock_to_cal_boundary` 消除起锚亚帧偏差导致的 `.75/.95` 卡进位，同时在 `auto` 未锁档期间对非子弹时间短步进提供速率无关的物理下界补齐；
  - 持续暂停态下对无遮挡的 `TRACK->TRACK` 正向跳变（含最小像素门限）及高位 `TRACK->EMPTY` 回卷实施连续稳定 `PAUSE_STEP_HOLD=2` 拍确认，补齐被 50~80ms 抖动整段跨过的单步，且对 `10_120_neg240` `n=6602..6615` 白色光标横扫保持 0 误触发。
- `tests/test_clock_first_engine.py`：新增 4 项专项单测（80ms 上升沿防暴冲、16.7ms `run=1` 内跳变立刻进位、暂停态抖动跨步补齐与光标闪过免疫、`210->218->EMPTY` 满条回卷单步）。

### 3. 全量验收结果
- **`11_1x_frame_step_30.npz` 多场景逐段验收（真值 30 帧，30 次有效单步 + B12 空按）**：
  - 60fps 固定档 `fpc=30`：`elapsed=30 (30.49)`，**30/30 有效单步全部精确 `+1`**（B03/B08/B11/B13/B15/B18/B19/B30/B31 全 `+1`，B12 空按 `+0`，`max_brake=0.00`，零倒退）；
  - 60fps 自动档 `fpc=auto`：`@f862` 自动锁定 `30`，`elapsed=29 (29.49)`（PASS，`30±1`），关键单步全 `+1`；
  - 120Hz 均匀采样（`init_frac=0.0 / 0.3 / 0.7`）：三组均精确命中 **`elapsed=30`**（`30.50 / 30.50 / 30.95`），`max_brake=0.00`，零倒退；
  - 实机抖动 + 人为跳过 B03/B19 `run` 帧：确定性 65ms 抖动 `elapsed=30 (30.10)`（**30/30 精确 `+1`**），3 组 30~80ms 随机抖动种子结果 `30 / 29 / 30`，零倒退；
  - `10_120_neg240` 结尾 `n=6595..6625` 白色光标横扫：**0 误触发**。
- **全量 11 段黄金切片双模式回归**：
  - `python tools/eval_golden.py out/golden/*.npz --check`：**11/11 PASS**；
  - `python tools/eval_golden.py out/golden/*.npz --fpc auto --check`：**11/11 PASS**（10/11 精确自动锁档，`05_2x_neg` 未锁档误差 `-1`）。
- **全量单元测试**：`python -m unittest discover -s tests -v` — **46/46 OK**（`732.988s`，含全部 15 项 `tools/check_*.py` 旧回归、5 段微片段与 11 段双模式黄金回归）。

---

## 2026-12-11 ~ 12-15 · 开局死区首锚补齐 + 120/240 帧头帧死区与合法平段单步落定

### 1. 本轮实机反馈问题与根因
1. **30 帧开局第一费固定只记 28 帧（`Desktop 2026.12.10 - 15.37.15.06.mp4`）**：
   - `ClockFirstCounter.mark_zero_start(fill)` 此前未保存空条起手基线 `fill=0`，开局走过第 1 帧 `EMPTY` 死区、第 2 帧首次露出 `7px` 起锚时只补到整数 `1` 而非 `k=2`；同时中盘空按在静止像素上悄悄把参考相位推过边界，导致后续 `+7px` 跳变被判 `shift=0` 拒收进位。
2. **120 帧/240 帧开头前几帧单步步进卡住不进位再骤跳（`Desktop 2026.12.15 - 20.04.16.02.mp4`）**：
   - 120 帧模式下前 4 逻辑帧均位于 `< 2px` 死区（前 3 帧 `EMPTY(0)`、第 4 帧 `1px`），第 5 帧才首次露出 `3px`；240 帧模式则有 9 帧死区和 13 个合法双帧同宽平台。
   - 实机短窗（单步仅运行 ~10~17ms ≈ `0.30~0.50` 逻辑帧）在死区和合法平段期间没有可见费用条跳变沿替挂钟兜底进位，实机表现依次为 `0 -> 0 -> 1 -> 1 -> 5 -> 6`；且 `min_step_px` 下限写死 `2` 会屏蔽 120/240 帧合法 `+1px` 单步跳变，`_maybe_credit_initial_deadzone_anchor` 的 `k <= 12` 对小窗 240 帧死区过紧。

### 2. 关键改动清单
- `src/akframe/engine/bar_calibrator.py`：
  - 新增 `next_frame_exceeds` 与 `clamp_stationary_fill` 遏制 30/60fpc 空按在静止像素上悄悄超前；
  - 新增 `is_plateau_frame(fill, neg)` 只读判断当前是否处于合法同像素宽多帧平台（240fpc 双帧平段等），并与 `30/60/120fpc` 严格递增台阶（空按返回 `False`）明确区分。
- `src/akframe/engine/counter.py`：
  - 新增 `mark_zero_start(fill)` 基线保留与 `_maybe_credit_initial_deadzone_anchor`（放宽至 `2 <= k <= 16`）：仅在空条起手且存在先导 `EMPTY` 死区运行证据时精确补齐到 `k`，杜绝中盘第 12+ 费误加到 `2`；
  - 新增空按刹车债 `_empty_tap_brake_f` 守恒抵消机制，避免空按导致后续实步失步；
  - 新增 `DEADZONE_SETTLE_S = 0.040` 与 `_settle_unobservable_short_step(bar, neg)`：非子弹时间短步进切回暂停后若仍停在头帧死区（`EMPTY`/`fill<2`）或 `is_plateau_frame` 合法平段且挂钟停在 `0.15..0.99` 尚未进位，等待 40ms 观察窗后平滑落定至下一个整帧并同步推进已起锚校准器，同时严密排除 `_burst_bullet`；
  - 将短突发段 `min_step_px` 下限由 `2` 调整为 `1`，放行 120/240fpc 合法 `+1px` 跳变进位。
- `tests/test_clock_first_engine.py` & `out/golden/`：
  - 抽取 `12_1x_start_first_cost_30.npz`（826 帧，`gt=30±1`）与 `13_120_1x_start_deadzone.npz`（576 帧，`gt=6±0`）；
  - 新增 6 项专项单测覆盖开局死区补齐、空按平段防脱节、120fpc 11ms 短窗 `[1,2,3,4,5,6]` 平滑计数、240fpc 二周期死区与双帧平段同步、以及 30fpc 空按不误触发。

### 3. 验证结果（见本次全量回归）
- 实机 11ms 短窗仿真：`13_120_1x_start_deadzone.npz`（固定档与 `auto` 档）`B01..B06` 严格输出 `[1, 2, 3, 4, 5, 6]`，`12_1x_start_first_cost_30.npz` 精确输出 `B01=1, B02=2, ..., B30=28, B31=29, B32=30`。
- 核心单测 + 5 段仓库微片段（36 项）& 传统 15 项回归（15/15）：全部 OK；13 段黄金切片双模式回归结果详见本次回复。

---

## 2026-12-15（续）· 满条回卷后 119/121 帧跳变修复（根除 `clock` 与 `calibrator` 失步）

### 1. 实机问题与根因（`Desktop 2026.12.15 - 20.53.50.07.mp4`）
1. **静默回拨破坏同步（121 帧骤跳主凶）**：`BarCalibrator.observe()` 在暂停静止早退分支里静默调用 `clamp_stationary_fill()` 将参考相位往回拨却不挂刹车，导致 120fpc 子弹时间多次停在 `TRACK:210` 后 `clock` 比 `calibrator` 永久超前 1 帧，在回卷 `216 -> EMPTY(0)` 时把 `120.03` 强行再推 `+0.97` 跳成 `121 | 00:04.03`。
2. **刹车守恒被破坏**：`ClockFirstCounter._apply_positive_calib()` 遇到常规负修正产生的 `clock._brake_f` 时直接 `clear_brake()` 一笔勾销并全额加上正修正，同样破坏 `clock - brake == calibrator` 守恒关系。
3. **满条回卷补齐上限偏小（`4.00 秒 119 帧` 主凶）**：偏慢 `-2%` 挂钟在 `118.98 (cyc=118, cf=0.98)` 发生回卷时算出 `res=1.02`，被 `min(1.0, res)` 截断至 `1.00`，停在 `119.98`（大数字显示 `119`、时间四舍五入显示 `00:04.00`）且 `calibrator` 未落入新周期 `cyc=0`。

### 2. 关键改动清单
- `src/akframe/engine/bar_calibrator.py`：移除 `observe()` 静止早退分支里的静默 `clamp_stationary_fill()`；将 `observe()` 与 `observe_pause_step()` 的回卷补齐上限由 `1.0` 放宽至 `1.25` 帧。
- `src/akframe/engine/counter.py`：改造 `_apply_positive_calib()` 优先用正修正守恒抵消任意 `self.clock._brake_f` 再施加余量；移除 `track_step_fwd` 兜底分支无端 `clear_brake()` 并守卫 `self.clock._brake_f <= 1e-6`。
- `tests/test_clock_first_engine.py` & `out/golden/`：抽取第 14 份黄金切片 `14_120_1x_bullet_wrap.npz`（1051 帧，`gt=120±2`），新增 `test_bullet_time_stationary_taps_before_wrap_no_double_jump_to_121` 与 `test_slow_clock_wrap_completes_to_120_not_119_98`。

### 3. 验收结果
- 120Hz 偏快/偏慢全区间仿真（`verify_2053.py`，`scale = 0.980 .. 1.030`）：7 组全部精确落于 `120`（`cyc=0, brk=0.000`），且全程 `|clock - brake - calibrator|` 最大偏差严格为 **`0.0000`**。
- 全量 53 项单元与传统回归（`unittest`）：**53/53 OK（30.52s）**。
- 关键黄金切片：`09`/`11`/`12`/`13`/`14` 固定档 **5/5 PASS**（全部 `err=+0`）；`10_120_neg240` 固定档 **PASS**（`722 err=+1`，周期 `[239, 241]` 中位 `240.0`）；`14_120_1x_bullet_wrap` 在 `--fpc auto` 模式下于 `f=911` 锁到 `120`（首周期纯挂钟 `118 (118.91) err=-2`，PASS）。

---

## 2026-12-16 · 满条到空条回卷最高优先级对齐（根治 `119 | 00:03.99` 截断与同步飘移）

### 1. 实机问题与根因（`Desktop 2026.12.15 - 23.28.52.10.mp4`）
1. **「满条 -> 空条」检测点优先级低于挂钟与 `1.25` 补齐上限**：
   - 录屏中 `207..216px` 处于 `120fpc` 像素 `-1px` 贴边使参考停在 `cyc=118`；随后的 `216 -> EMPTY(0)` 步进仅走 `+0.45` 帧，原 `observe()` 在运行态对 `EMPTY` 不做校准返回，切入 `post_pause` 后虽算得 `res = 2.0 - 0.45 = 1.55`，却被 `min(1.25, res)` 截断停在 `119.70`，界面向下取整显示 **`119 | 00:03.99`**。
2. **两处开局/短步进同步微差与 `auto` 锁档边界问题**：
   - `Counter._maybe_credit_initial_deadzone_anchor()` 在挂钟略微超前起锚点（`5.503 >= 5`）时直接清零 `calibrator._frac_phase_f`，且 `set_calibration_enabled(True)` 未重置先导空条追踪导致中盘开启校准误挂刹车；
   - `post_pause` 的 `track_step_fwd` 兜底只推了 `clock` 却未同步推进 `calibrator`；运行态正向校准未走 `_apply_positive_calib()` 抵消已有刹车。

### 2. 关键改动清单
- `src/akframe/engine/bar_calibrator.py`：
  - 新增 `_max_wrap_snap`（`3..6` 帧窗口）与 `_align_on_empty_wrap()`：将 `TRACK(high) -> EMPTY(0)` 设为高优先级绝对锚点（运行态与暂停窗统一生效），绕过死区、`DAMPING` 与 `1.25` 截断直接吸附到新周期第 0 帧；若连续运行边沿挂钟已超前跨入新周期（`1 <= cyc <= max_snap`），则守恒回拨参考相位并向挂钟施加刹车（零整数/浮点倒退）；到达 `cyc == 0` 后严格幂等；
  - 对直接 `TRACK(high) -> TRACK(low)` 跳周期回卷的合法小正向残差（`pix_err <= 2`, `0 < res <= 2.0`）同样绕过死区与阻尼直接拉齐。
- `src/akframe/engine/counter.py`：
  - 修复 `_maybe_credit_initial_deadzone_anchor()` 与 `set_calibration_enabled()`（仅开局有效，`total_f > k + 2.0` 不触发，略超前对齐 `calibrator._frac_phase_f` 保持零跳变零刹车同步）；
  - 修复 `post_pause` `track_step_fwd` 同步调用 `calibrator._shift_timing(need, neg)`，并将运行态正向校准统一纳入 `_apply_positive_calib()` 守恒抵消刹车；
  - 新增 `_snap_wrap_clock_boundary()` 与 `auto` 未锁档期间前帧洁净状态追踪：已标定或未锁档 `auto` 下遇到明确 `TRACK(high) -> EMPTY(0)` 回卷且 `.50+` 未进位时直接向上落定整帧。
- `tests/test_clock_first_engine.py` & `out/golden/`：
  - 抽取第 15 份黄金切片 `15_120_1x_step_wrap.npz`（889 帧，`gt=120±2`），新增 5 项回卷优先级与同步单测。

### 3. 验证结果
- 全部 58 项单元、微片段与传统回归（`unittest`）：**58/58 OK（41.76s）**。
- `14_120_1x_bullet_wrap.npz` 与 `15_120_1x_step_wrap.npz` 挂钟偏差扫描（`verify_2328.py`，`scale = 0.970 .. 1.020`）：16 组在回卷处全部精确对齐 `120`、`cyc=0`、`brk=0.000`、`max_div=0.0000`。
- 全量 15 段实机黄金切片双模式回归（`eval_golden.py --check`）：
  - 固定档 **15/15 PASS**（`15_120_1x_step_wrap.npz` 精确命中 `120 (120.00) err=+0`，零倒退，零 `bar-still-freeze`）；
  - 自动档 `--fpc auto` **15/15 PASS**（`15_120_1x_step_wrap.npz` `@f725` 锁到 `120`，精确命中 `120 (120.00) err=+0`；`14_120_1x_bullet_wrap.npz` 收窄至 `119 err=-1`；`11_1x_frame_step_30.npz` `30 err=+0`）。

---

## 2026-12-16 · 阶段 3 前端重构：灰黑磨砂主题、三态主面板与双栏轴编辑器

### 1. 设计目标与零新增依赖边界
- 针对前代界面视觉简陋、缺少缩略态及打轴器只能编辑单个文本的问题，在保持**零新增第三方依赖**（纯 Python 3.13 + `tkinter` + `Pillow` + `ctypes`）且**不引入全局热键**的前提下，完成全套前端重构与打轴器升级。

### 2. 关键改动清单
- **Win11 暗色磨砂与高精度计时（`src/akframe/win32.py`）**：
  - 新增 `DWMWA_USE_IMMERSIVE_DARK_MODE=20`、`DWMWA_BORDER_COLOR=34`、`set_frosted_glass()`（圆角 + 暗色沉浸标题栏 + 半透明玻璃窗体叠加），以及 `set_timer_resolution()` / `clear_timer_resolution()`（`winmm.timeBeginPeriod(1)` 降低桌面合成抖动）。
- **灰黑磨砂设计令牌与高分屏胶囊控件（`src/akframe/ui_theme.py`、`src/akframe/settings.py`）**：
  - 定义统一灰黑磨砂色板（`UI_BG='#1c1e22'`、`CARD='#24272d'`、`SUNKEN='#14161a'`、`GLASS_BORDER='#3d424d'`、`ACCENT='#60a5fa'`、`WINDOW_ALPHA=0.93`），实现 2× 超采样抗锯齿自绘组件 `PillButton` 与三态分段器 `SegmentedModeBar`（`缩略 | 正常 | 展开`）；
  - `settings.py` 新增 `UI_DEFAULTS`、`load_ui_prefs()` / `save_ui_prefs()`，持久化视图状态、缩放与刻度字号等界面偏好。
- **三态主面板重构与平滑滚轴接入（`src/akframe/ui.py`）**：
  - 重构为「**缩略态 `compact`**（仅保留状态点、核心帧数与开始/重置/切态按钮）」「**正常态 `normal`**（保留原有完整读数、回费档位、控制行与状态栏）」「**展开态 `expanded`**（在正常态上方向上展开提词刻度表，底边锚定且保持 470px 等宽，修正 1px 外边框 `+2px` 后画布精确为 `_panel_w - 22`）」；
  - 接入指数平滑帧差插值 `_advance_smooth_frame()` 配合 `timeBeginPeriod(1)`，显著提升滚轴滑动流畅度，并保持 `MonitorApp`、`BoxPicker`、`NOTE_WORDS`、`minimize_window`、`open_calib_dialog` 等兼容导出不变。
- **轴库管理与分栏编辑器（`src/akframe/timeline_store.py`、`src/akframe/timeline_editor.py`）**：
  - `TimelineStore` 面向 `maps/` 下的 `.md/.txt` 轴文件提供创建去重、搜索过滤、原子写入、重命名、路径越界保护下的多选批量删除、外部文件导入及跨多行安全排序 `sort_timeline_text()`；
  - `TimelineEditorDialog` 提供左栏搜索/多选批量删除 + 右栏实时语法高亮、行号槽、`+ 当前帧`、`按帧排序`、`A-/A+` 字号调节、解析警告抽屉与文件拖拽导入。
- **刻度尺视觉与排版升级（`src/akframe/scale.py`、`src/akframe/scale_render.py`）**：
  - `ScaleGeom` 新增 `font_size` 与 `.with_font_size()`；`scale_render.py` 实现字号梯级缩放、30 帧参考网格线、圆角 `next` 预告卡片 + 冰蓝竖条 + `-%df` 倒计时徽章、`现在` 发光胶囊及缓存上下渐隐遮罩（保持 `check_scale.py` 像素探针全兼容）。

### 3. 验证结果
- Stage 3 专项单测（`tests/test_stage3_ui.py`）：**4/4 OK**（覆盖 `TimelineStore` CRUD/路径保护、`ui_prefs` 边界夹取、`ScaleGeom`/`scale_render` 字号渲染、主面板三态尺寸/平滑插值/双栏编辑器全流程）。
- 刻度表专项自检（`tools/check_scale.py`）：**全部通过**；`python run_monitor.py --demo-axis --duration 1.5` 冒烟正常退出（`exit code 0`）。
- 全量快速自动化回归（`test_stage3_ui` + `test_clock_first_engine` + `test_cursor_occlusion` + `test_stage1_fixes` + `test_golden_tools` + `test_log` + `test_real_golden.TestRealPixelMicroClips` + `test_regression_suite`）：**62/62 OK（43.84s）**。

---

## 2026-12-17 · AFC PRTS Studio — 全新现代桌面前端与多维打轴工作台

### 1. 架构决策（零新增 `pip` 依赖 · 原生 WebView 宿主）
- 依托本机已有 Python 3.13 + `aiohttp` + Pillow/NumPy + Win32 `ctypes` 与 Edge/Chrome `--app` 独立应用窗，新增 `src/akframe/web/` 独立桌面工作台包；原有 `src/akframe/ui.py` 完整保留，可通过 `python run_monitor.py --ui tk` 切回经典 Tk 面板（默认 `--ui studio`）。
- 坚持**不绑定任何全局键盘快捷键**，确保与游戏快捷操作零冲突。

### 2. 核心模块与拓展功能
- **桌面窗宿主与偏好配置（`src/akframe/web/desktop.py`、`src/akframe/settings.py`）**：
  - `DesktopWindowHost` 探测并拉起独立 `--user-data-dir` 的 Edge/Chrome `--app` 窗体，自动适配 Win11 DWM 暗色/亮色标题栏、`WS_EX_TOPMOST` 置顶、`WS_EX_LAYERED` 不透明度（`0.45..1.0`）以及随形态自适应调整窗口尺寸（`hud 460×168` / `tactical 960×640` / `studio 1380×860`）。
  - `settings.py` 扩展 `STUDIO_DEFAULTS`、`load_studio_prefs()`、`save_studio_prefs()`。
- **状态桥接与 60Hz WebSocket 服务端（`src/akframe/web/bridge.py`、`src/akframe/web/server.py`）**：
  - `StudioBridge` 统一接入 `LiveMonitor` / `WindowMonitor` / `DemoMonitor` 三源热切（含运行中无缝调节 `speed`/`bullet`/`maxed` 及切回费速率不中断计数），封装轴库 CRUD/复制/重命名/多选批量删除/批量时间平移 `shift`/格式化、练习打点与偏差 `Δf` 计算、CSV 逐帧录制，以及交互式框选校准持久化。
  - `StudioServer` 与 `StudioApp` 托管本地 HTTP + 60Hz 增量 `tick` WebSocket 与按需 ~12Hz 3 路 ROI 图像流，配合 1ms 定时器精度提升。
- **罗德岛 PRTS 工业战术工作台（`src/akframe/web/static/`）**：
  - 支持 `obsidian`（暗曜青）/ `rhodes`（战术琥珀）/ `arctic`（极地亮色）三套实时主题与「悬浮 HUD / 实战主控 / 全能工作台（作战总览、轴库与打轴工作室、视觉诊断与校准、复盘与导出）」三态切换；
  - 集成 120fps 高分屏提词标尺（`ruler.js` · 支持字号/视窗/反应提前量/点击跳行）、Web Audio 倒计时预备音（`audio.js`）、交互式 4 泳道水平时间轴轨（`timeline_track.js` · 滚轮缩放/拖拽改帧号）、双通道示波器 + 3 路像素监视器 + 8× 放大镜交互式框选弹窗（`telemetry.js`）。
- **入口扩展（`run_monitor.py`）**：新增 `--ui studio|tk|browser|headless` 与 `--port`。

### 3. 自动化与浏览器视觉验证
- 新增端到端测试 `tests/test_studio_web.py`（偏好夹取、HTTP API、WebSocket `init`/`tick`/`subscribe_roi` 推送、时间轴批量平移与 `api/calib/box` 框选保存）。
- 完成两轮真机浏览器多视口验收（`960×640` 实战主控与窄屏总览、`460×168` 悬浮 HUD、`1380×860` 四分区及 8× 放大镜弹窗与多主题切换），修正时间轴 X 轴动态抽稀防粘连、暗色细滚动条、切档保活及窄屏响应式排队列折叠。
- 最终定稿全量回归（`test_studio_web` + `test_stage3_ui` + `test_clock_first_engine` + `test_cursor_occlusion` + `test_stage1_fixes` + `test_golden_tools` + `test_log` + `test_real_golden.TestRealPixelMicroClips` + `test_regression_suite`）：**64/64 OK（43.524s）**；`--ui headless` 与 `--ui tk` 冒烟均正常退出（`exit code 0`）。

---

## 2026-12-17 · 极简常驻主面板 + 双独立二级窗口重构

### 1. 用户反馈驱动的结构精简
- 针对首版工作台「按钮过多过杂、信息冗余、存在无意义窗口大小切换按钮」问题，全面收敛主面板信息密度，将低频编轴与诊断标定彻底拆入两个按需弹出的独立原生二级窗口。

### 2. 核心架构演进
- **极简主面板（`/?view=main`，默认 `420×580` 支持自由拖拽缩放）**：
  - 彻底移除窗口切大小按钮及主面板所有调试/低频控件（通道/浮点帧/采样 Hz/置顶/透明/主题点/自定义帧数/字号调节等）。
  - 仅保留核心内容：`AFC + 状态点 + 状态词` 与 `轴库 / 设置` 两个二级窗入口；超大 `64px` 逻辑帧读数、`MM:SS.cc` 游戏时间、倍速/负费极简标识、3px 纯视觉费用进度光带、`开始/暂停` + `重置` 主控、`100%|75%|50%|25%|自动` 回费效率条，以及下方可快切轴文件的 120fps 提词滚轴（拖矮至 `<= 320px` 时自动退化为紧凑单行下一条预告）。
- **独立原生二级窗口（`desktop.py` + `server.py` + `app.js`）**：
  - **`AFC · 轴库与编辑器`（`/?view=editor`，`1140×720`）**：完整保留搜索/新建/导入/复制/重命名/多选批量删除、4 泳道可视化水平时间轴（支持滚轮缩放与拖拽改帧号）以及行号语法高亮编辑器与实时解析预览。
  - **`AFC · 设置与校准`（`/?view=settings`，`960×660`）**：拆分为「校准与来源（三路 ROI、微调、8× 放大镜交互框选、输入源/窗口绑定与演示沙盒、自定义回费）」「外观与提词（暗曜青/战术琥珀/极地亮色三套主题、置顶与透明度、标尺字号/跨度/提前量、Web Audio 倒计时语音）」「诊断与复盘（双通道示波器、实战打点偏差表、CSV 逐帧采集与引擎健康）」三页签。
  - **跨窗口同步**：`POST /api/window/open` 支持 Edge/Chrome `--app` 原生子窗口单例复用置前（及纯浏览器 `window.open` 兜底），主窗退出联动关闭所有子窗；通过 `prefs_updated` 与 `editor_focus` WebSocket 事件实现换肤、设置与跳行的多窗实时同步，且仅设置窗口打开「校准与来源」时按需推送 ROI 像素流，主面板保持零冗余开销。

### 3. 验收与回归结果
- 真机浏览器三窗口多视口视觉验收（主面板 `420×580` 与紧凑矮窗 `420×230`、编辑器 `1140×720`、设置与校准 `960×660` 三页签及 8× 放大镜弹窗）：先后排查修复了二级窗 `.hidden` 样式覆盖导致黑屏、工具栏折行裁切、长窗口名按钮换行、主题选择按钮属性撞名与对比度问题，并亲自审阅最终四张复核截图确认清爽无误。
- **2026-12-18 真机启动与二级窗口置前/尺寸稳定性修复（解决「打不开来」）**：
  - `DesktopWindowHost` 修复 `is_alive()` 误按 Edge IPC 退出判定导致秒退的问题（改为仅在 `_ever_found_hwnd` 为真且窗口句柄销毁时才判关闭）；
  - 捕获二级窗口 `HWND` 后通过 `SetWindowPos` 强制纠正宽高并避开右侧主窗，同步应用与主窗一致的 `WS_EX_TOPMOST` 置顶层后抬至前台，彻底解决 Edge 沿用主窗 `405×572` 尺寸并被置顶主窗死死挡在背后导致「打不开」的问题；
  - `StudioServer.should_auto_exit()` 增加活跃 WS 保护与 8 秒无原生窗口自动改用默认浏览器兜底；`run_monitor.py` 缺乏可选依赖时自动回退 `--ui tk`。
  - 真机实测连续两次启停及双二级窗弹出：`AFC · 帧数计数器 (405×572)`、`AFC · 轴库与编辑器 (1125×712)`、`AFC · 设置与校准 (945×652)` 全数在位、Z 序均为二级窗位于主窗之上（`is_above=True`），关闭后残留 `[]`。
- **2026-12-18 晚 · 交互与布局精细化调整**：
  - **主面板自适应缩放与进度条去抖（`styles.css`、`app.js`）**：重设三段高度断点（`>440px` 完整提词、`261..440px` 紧凑计数+回费档位+单行预告、`<=260px` 迷你态），补充 `>=680px` 宽屏左控右尺横排布局与 `clamp()` 流式字号；将 3px 光带改为「当前战术轴整体进度（`elapsed_f / maxFrame`）」并移除引起滞后的 CSS 过渡延迟，不再随逐费像素清零乱跳。
  - **轴库独立时间轴与导出（`timeline_track.js`、`studio.js`、`index.html`）**：删除「全局适配」按钮，默认时间轴游标独立于实时计数，新增顶部倒三角游标手柄支持自由左右拖动与「跟随实时计数」复选开关（对应切换 `+ 游标帧` / `+ 实时帧`）；在轴库增加 `导出 .md` 按钮，并将编辑器工具栏收敛为紧凑单行排布。
  - **设置页「运行诊断」精简（`index.html`、`app.js`）**：将第 3 页签改名为「运行诊断」，移除与计轴无关的打点偏差表，改为左侧示波器+运行指标、右侧通俗中文「排错数据录制（保存为 CSV 调试表格）」开关说明。
  - 浏览器全尺寸实测（`420×580` / `420×360` / `420×220` / `720×420`、`1140×720` 编辑器及游标拖动、`960×660` 运行诊断）全部通过且零控制台报错。
- 最终定稿全量回归（`tests/test_studio_web.py` + `test_stage3_ui` + 既有全套核心测试）：**65/65 OK**；`python run_monitor.py --demo-axis --ui headless --duration 1.2` 与 `--ui tk --duration 1.2` 均退出码 0。
- **2026-12-20 · 轴库编辑器小缺陷修复与部分帧批量平移**：
  - **按钮改名与换行插入修复（`index.html`、`studio.js`、`timeline_track.js`）**：`+ 游标帧` 统一改名为 `+ 备注`（切换「跟随实时计数」不再改写文案，仅更新 `title`），`按帧排序` 改名为 `排序`；修复 `_insertLine` 在光标位于 0 或未聚焦编辑器时未换行导致拼接到已有行的问题，改为插入干净独立行 `<帧号> 备注` 并选中末尾 `备注` 便于改写，同时立即触发解析预览与 `ensureFrameVisible()` 让新备注点即时出现在轴图 `备注` 泳道中。
  - **部分帧批量平移（`bridge.py`、`server.py`、`index.html`、`styles.css`、`studio.js`）**：`shift_timeline_text`、`transform_timeline` 与 `/api/timelines/transform` 扩展支持 `max_end_frame`、`line_start`、`line_end` 及离散行号集合 `lines`（`target_lines`）并校验区间合法性；前端移除弹窗，直接将复选框、全选/清空与 Shift 连续多选放在右侧「实时解析预览」列表中，勾选后按钮变为 `平移选中 (N)` 一点即平移（未勾选时平移全部，平移后保留勾选方便连续微调，排序后自动清空勾选）。
- **2026-12-21 · 主面板无边框重构、全符号按钮与四档自适应提词器**：
  - **纯 Win32 无边框圆角宿主（`desktop.py`、`server.py`）**：主面板通过 `AFCBorderlessMainHost` 宿主窗 `SetParent` 嵌入 Edge `--app` 并精准裁掉顶部原生标题栏，支持顶部拖拽移动、8 方向边缘缩放、DWM 圆角冷光描边、任务栏显示、最小化/最大化还原/关闭，以及标准/精简 × 提词器折叠/展开尺寸记忆（`POST /api/window/action` + WS 低延迟拖拽）。
  - **全符号主面板与精简模式（`index.html`、`styles.css`、`app.js`）**：右上角放置严格顺序的 5 个 SVG 符号按钮（对角、齿轮、横线、方框、叉），点击「对角」一键切换精简模式（紧凑帧号 + `▶/⏸`、`↺`）；全部按钮改用零汉字 SVG 符号（含「自动」档位），保留中文悬停 `title`。
  - **底部「横线+倒三角」展开条与四档自适应提词器**：轴库入口移至提词器头栏，并加回此前移除的打点功能（打点旗标 + 计数角标抽屉 + 保存到轴库 + 清空）；提词器按高度自动在 `完整滚动轴`（`>=196px`）、`前中后 3 行`（`114..195px`）、`前后 2 行`（`72..113px`）、`仅后 1 条操作`（`<72px`）间平滑切换。
  - **2026-12-21 晚 · 无边框拖动与打点入库修复**：修复 `/ws` `init` 先于 `_host_hwnd` 就绪导致 `appState.borderless=false` 无法拖动的竞态（宿主创建后立即广播 `window_state` 并做双保险状态检查），在宿主线程改用 `WM_APP_DRAG_START/END` + 8ms `WM_TIMER` 追踪 `GetCursorPos`/`GetAsyncKeyState(VK_LBUTTON)` 实现 120Hz 平滑拖动（支持顶部栏与读数区空白处拖拽，并收窄顶部缩放热区避免遮挡关闭按钮）；打点抽屉将无效且无法取消的浏览器下载改为 `POST /api/splits/save` + 可取消命名弹窗（支持取消 / 关闭 / Esc / 点击遮罩取消），保存后直接写入 `maps/` 并广播 `timelines_updated` 同步刷新轴下拉框与轴库编辑器。
  - **2026-12-21 晚 · 图标、双态按钮与无窗口回费切档修复**：修复 `get_state_snapshot()` 在未绑定游戏窗口（`mon.counter is None`）时硬回退 `30`/`auto=False` 导致无法切换回费速率的缺陷；修复放大/缩小对角箭头图标（标准态向中心聚拢缩小、精简态向四角发散放大）并将设置图标替换为标准齿轮 SVG；正常形态采用汉字按钮（`开始/暂停/继续`、`重置`、`自动`、`打点`、`记录`、`轴库`、`保存`、`清空`、`收起`），精简形态切为符号按钮并隐藏切换轴与打点行及打点抽屉。
  - **2026-12-21 晚 · 审查问题清零与五项体验升级**：
    - 跨窗轴库广播（`timelines_updated`）、编辑器未保存 `*` 标与切换确认保护（且跨窗 `timeline_updated` 不再覆盖未保存草稿）、编辑器撤销/重做栈（`撤销` 按钮 + `Ctrl+Z` / `Ctrl+Y` / `Ctrl+S`）；
    - 无边框窗口最大化状态同步、拖边缘自动还原、移动限位防拖出虚拟屏、单行极矮提词器高度记忆（`>=32px`），并在 `cost_rate.json` 持久化 `win_x/win_y/compact/prompter_open/prompter_h/compact_prompter_h` 启动自动恢复；
    - 轴图同泳道近邻/同帧节点垂直微错位防重叠 + 悬停/拖拽节点 Tooltip；
    - `refreshWindows` 纯 DOM 安全渲染、滑块松手落盘防高频写盘（`persist: false` 预览）、换轴重置 `PrtsAudio` 去重表、框选弹窗支持 `Esc` / 遮罩关闭；
    - 新增全局轻量悬浮 Toast 反馈（覆盖保存/校准/切源/撤销/变换）及倒计时提示音 `试听` 按钮。
    - 补充 `server.py` 静态资源 `Cache-Control: no-store` 中间件与 `?v=<ts>` 防缓存，修复浏览器复用旧 JS 报错的问题。
- **2026-12-21 晚 · 游戏路径自动检索与启动联动（对标 AFA）**：
  - 新增纯标准库 `src/akframe/launcher.py`（验证零 `numpy`/`PIL`/`aiohttp`/`akframe.win32` 导入）与 `settings.py` `launcher` 偏好持久化：四级检索运行进程/注册表（含 `MuiCache` 与 `AppCompatFlags` 历史记录）/桌面与开始菜单 `.lnk`/常见磁盘目录，覆盖明日方舟官方 PC 端与主流安卓模拟器（MuMu / 雷电 / BlueStacks / 夜神 / 逍遥），本机实测只读命中 3 个真实客户端（官方 PC 端 + 2 个 MuMu 入口）。
  - 实现当前用户登录计划任务 `AFC_GameAutoStart`（无需管理员权限）与 `run_monitor.py --watch-game` 极速低内存驻留监听（边缘触发 + 单实例互斥锁 + `WaitForSingleObject` 优雅停止）；自动拉起后仅弹出主面板并自动绑定对应窗口（`poll_auto_bind` 绝不自动开始计数），并支持可选「启动 AFC 时同时启动默认游戏」与「随游戏进程关闭自动退出（3s 宽限期）」。
  - 在设置窗新增第 4 页签「启动与退出」（`index.html`、`styles.css`、`app.js`）及 `/api/launcher*` 全套接口；开启计划任务前通过二次确认弹窗明示并支持随时一键关闭卸载。
  - 新增 `tests/test_launcher.py` 并扩展 `tests/test_studio_web.py`（全量 Mock，零系统计划任务副作用），**74/74 全量回归 + 12/12 修复复测通过**。
- **2026-12-22 · 主题色统一、极光幻境主题与五项 UI/校准交互优化**：
  - 统一 `ruler.js`、`styles.css`、`telemetry.js` 中的主高亮与画布配色，消除 `0f` 实心卡片与放大镜/ROI 画布硬编码串色问题；新增第四套主题 **`aurora`（极光幻境）**（深空靛蓝底 + 青绿/紫罗兰极光微光背景与青蓝紫渐变高亮，设置窗主题按钮改为对称 2×2 布局）。
  - 倒计时语音提示关闭态文案由「静音」改为「已关闭」，与「已开启」对称。
  - 主面板精简模式收起顶部整条符号栏（仅在按钮栏保留 `#btn-compact-expand` 放大还原按钮，空白处 `.main-core` 仍支持拖动），同步调整 `desktop.py` 逻辑尺寸。
  - 主面板 `#rate-segment` 回费效率按钮改为双行备注（`100% 正常`、`75% 一减费`、`50% 二减费`、`25% 三减费`、`自动 识别`）。
  - 修复 `styles.css` 中 `.btn-secondary` 写在 `.btn-xs` 之后导致轴库编辑器按钮高度不一致的层叠 Bug，统一 `.btn-xs` 为 `26px` 等高对齐。
  - 重构 `BoxPickModal` 8× 放大镜框选并扩展 `POST /api/calib/box` 支持 `target=bar|pause|speed`：修复 HiDPI 坐标缩放偏移与误点覆盖原框（需拖动 `>=4px`）、主图三路 ROI 同显、8× 放大镜同步绘制当前选框精确像素边界与角标；将 Tab 1 的 ROI 像素微调完整迁入放大镜弹窗右侧，微调宽高时自动聚焦对应边缘。
- **2026-12-22 晚 · 满费单帧步进严重漏帧（11 帧 vs 20 帧）根因定位与性能优化**：
  - **录屏诊断**（`Desktop 2026.12.22 - 22.37.09.01.mp4`，`2560×1483`，`ui_scaler=0.0`，全程 `99 MAX`）：28 个解暂停脉冲真实推进 **20 逻辑帧**，实机 `AFC.exe` 悬浮窗仅记 **11 帧（`00:00.38`）**；离线 60fps/120fps 回放 `ClockFirstCounter` 均为 **`19 (19.703f)`**。
  - **根因定位**：
    1. **主因**：`src/akframe/features.py` 的 `read_speed()` 在 `2560×1483` 下零平移失配（`1_bright` 零平移 corr=`0.049`，最佳 `dy=-2, dx=10` corr=`0.799`），解暂停瞬间 `RoiMemo` 失效触发 330 次纯 Python `_ncc` 2D 搜索，**阻塞采样线程 `19.3~21.9ms`**；加上抓屏 `~9.8ms`，第 2 拍已落到 `~32ms` 后，把大部分 `33.3ms` 的单帧脉冲直接截断（仅剩 ~0.30f/脉冲）。
    2. **次因**：`src/akframe/live.py` 的 `_snap_pending` 在满费态（`MAX` / `MAX_FADE`）下无白条可吸，仍每 8 拍额外发起一次无效同步 `BitBlt`（`~9ms` 毛刺）。
  - **关键改动**：
    - `src/akframe/features.py`：新增 `_SPEED_SHIFT_CACHE`（上限 32 组）、`_SPEED_FAST_ACCEPT = CORR_2X_MIN + 0.12 (0.72)`、`clear_speed_shift_cache()` 与粗到细向量化 2D 搜索 `_search_speed_2d()`（奇偶对齐 2× 降采样 `sliding_window_view` + Top-5 全分辨率精确复核，极小 ROI 保留标量兜底）；缓存快路径对全部 `digit_tpls` 评估后再判接受阈值，杜绝 1X/2X 切换误判。
    - `src/akframe/live.py`：满费态（`MAX` / `MAX_FADE`）跳过 `snap_bar_left`；`EMPTY` 态将吸附重试间隔拉宽至 `SNAP_EVERY * 4`。
    - `tests/test_clock_first_engine.py`：新增 3 项单测（`test_read_speed_shifted_cache_and_switch_1x_2x`、`test_live_monitor_skips_snap_bar_left_during_max`、`test_max_cost_28_pulses_single_frame_stepping_at_100hz`）。
  - **实测验证**：
    - 空载 `read_speed` 基准（真实录屏 `f=279/1074/1525`）：冷搜中位 `21.8ms -> 3.134ms`（min `2.504ms` / max `3.757ms`），稳态缓存命中中位 **`0.540~0.744ms`**（min `0.415~0.506ms`，`m=1.0, corr=0.799~0.801` 完全一致）；剩余 ~0.5ms 主要为整块 ROI 的 `median`/`norm_roi` 固定开销。
    - 全片回放 `Desktop 2026.12.22 - 22.37.09.01.mp4`（1909 帧）：`elapsed=19 (19.703f) / 0.657s`（对比真实 20 帧误差 < 1 帧）。
    - 全量回归 `python -m unittest discover -s tests -p "test_*.py" -v`：**81/81 OK（295.047s）**。
    - 按先前指示暂未重新打包 `dist\AFC\AFC.exe`。
- **2026-12-23 · 计轴器收起键置底 + 满费单帧步进「帧数少 1 帧、秒表正确」修复**：
  - **UI 调整**：将 `#btn-toggle-prompter` 移至 `#main-ruler-wrap` 之后（展开时紧贴计轴器底部），更新 `.prompter-toggle-bar` 边框与整枚 `<svg>` 翻转动画，宽屏展开网格将 `toggle` 置于右侧计轴器列底部（`tests/test_studio_web.py` 7/7 OK）。
  - **录屏诊断**（`Desktop 2026.12.23 - 00.11.26.04.mp4`，全程 `99 MAX`）：实机悬浮窗在 `START` 为 `6 | 00:00.22`、`P12` 为 `17 | 00:00.60`（`17.95f` 被向下取整为 `17`），30 格机制条走完停在 `28 | 00:00.93`。根因在于满费无费用条可校准时未对非子弹时间单帧短步做整帧落定，且运行态 `read_speed` 重复调用全图 `np.median` 与整张 float32 分配使 `T_running` 略慢于 `T_paused`。
  - **关键改动**：
    - `src/akframe/engine/counter.py`：新增 `MAX_SHORT_STEP_MIN_F = 0.55`（约 18ms），在 `_settle_unobservable_short_step()` 与 `post_pause`/`rising_edge` 两处调用门控中纳入满费态（`MAX`/`MAX_FADE`）非子弹时间短步进落定（严禁误落定极短空按与子弹时间）。
    - `src/akframe/features.py`：`read_speed()` 复用单次 `med`/`mx`，Pass 1/2 改为局部 `33×111` 切片归一化（`_norm_patch`），仅在 Pass 3 2D 兜底搜索时分配整图 `norm_roi`。
    - `tests/test_clock_first_engine.py`：新增 `test_max_cost_30_single_frame_steps_no_one_frame_floor_lag` 与 `test_max_cost_micro_tap_and_bullet_not_settled`；同时补齐 `test_live_monitor_skips_snap_bar_left_during_max` 的 `client_rect`/`is_minimized` Mock，消除对本机游戏窗口的隐式依赖。
  - **实测验证**：
    - 空载 `read_speed`（`f=279/1074/1525`）：稳态缓存命中中位 **`0.307~0.341ms`**（min `0.298ms`，相对原始 `21.8ms` 提速 ~65×），冷搜中位 **`2.359ms`**，`m=1.0, corr=0.799~0.801` 完全不变。
    - 两段满费录屏回放：`22.37.09.01` = `19 (19.703f) / 0.657s`、`00.11.26.04` = `23 (23.007f) / 0.767s`。
    - 核心回归套件：`75/76` 首轮通过（唯一失败为未 Mock 窗口的 `test_live_monitor_skips_snap_bar_left_during_max`），修复 Mock 后 `tests.test_clock_first_engine` **34/34 OK（0.287s）**。
- **2026-12-23 下午 · 满费子弹时间波动核查与 15 段遮蔽费用条全量基准验证**：
  - **前期打包与自启修复补记（2026-12-22）**：`desktop.py` 屏蔽 Edge 首次运行登录弹窗（`_prepare_profile_dir` + `_browser_app_cmd`）、强化 `WS_EX_TOPMOST` 置顶守护；`launcher.py` 将在未签名 `AFC.exe` 下报 `[WinError 5]` 的 `schtasks.exe` 迁移为免管理员 `HKCU\Run\AFC_GameAutoStart` + Startup `.vbs` 兜底，并补齐 `launch_game_on_start` 路径发现兜底。
  - **新录屏核查（`Desktop 2026.12.23 - 14.24.55.01.mp4`）**：60 个解暂停脉冲全程 `99 MAX`。前段重置前白条实走 8 格（`797->545px`），AFC `5->13`（含 `P02` 一次 33.3ms 空按）；后段重置后 `P19..P60` 全部 `0.2X` 零误识别，白条前 5 格严格 5 拍/格，第 6/7 格各出现 6 拍才动 1 格（含 `P44` 50ms 长拍），故纯挂钟总计 `8.40f (00:00.28)` 提前 1~2 拍跳变但总帧数仍为 `8` 对 `8`。
  - **15 段黄金切片遮蔽费用条（强制喂入 `MAX` 纯挂钟）全量评测**：
    - `02_1x_30`：`252 (252.51)` vs GT `253`（`-0.49f`）；`04_1x_neg`：`358 (358.01)` vs GT `360`（`-1.99f`）；
    - `03_2x_30`：`335 (335.01)` vs GT `335`（`+0.01f`）；`05_2x_neg`：`377 (378.00)` vs GT `378`（`0.00f`）；
    - `06_30_all_states`：`601 (601.60)` vs GT `601`（`+0.60f`）；`07_60_1x_bullet_step`：`480 (480.83)` vs GT `480`（`+0.83f`）；
    - `08_60_neg120_1x_bullet_step`：`239 (239.09)` vs GT `240`（`-0.91f`）；`10_120_neg240_1x_bullet_step`（含 `37.75s` 子弹时间 / 242 次暂停）：`722 (722.04)` vs GT `721`（`+1.04f`）；
    - 单步切片：`09` `48.01/48`、`11` `28.99/30`、`12` `30.54/30`、`13` `6.00/6`、`14` `118.91/120`、`15` `119.51/120`（唯一离群 `01_all_ui` `+8.51f` 系人为覆盖弹窗遮挡费用条导致弹窗停表失效）。
    - **结论**：基础计时速率（1X / 2X / 子弹时间 6fps）无系统偏快，长跑与数百次暂停误差均值接近 `0`（均在 `±1` 帧左右）。
  - **当前接续状态**：
    - 全部源码改动已通过测试（`tests.test_clock_first_engine` **34/34 OK**、`tests.test_studio_web` **7/7 OK**、前序全量 **81/81 OK**）。
    - `dist\AFC\AFC.exe` 尚未重新打包（沿用用户先前的「先不用重新打包」指示）；工作区改动尚未 `git commit`。
    - 可选后续：确认后统一重新打包 `dist\AFC\AFC.exe` 并提交 git；如需进一步减少满费极短空按被放大，可评估将 `MAX_SHORT_STEP_MIN_F` 由 `0.55` 收紧至 `0.75`。
