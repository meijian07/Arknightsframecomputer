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
