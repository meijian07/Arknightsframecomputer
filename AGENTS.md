# AFC Agent 工作规范与项目索引

> 项目：AFC（Arknights Frame Counter，明日方舟全局逻辑帧计数器）
> 仓库：`https://github.com/meijian07/Arknightsframecomputer`
> 当前基线：**v1.1.2** → 正在进行 **v2.0 重启重构（挂钟主驱动 + 费用条观测校准 + 抗光标遮挡）**
> 平台：Windows 10 / 11，Python 3.9+（当前开发机 3.13）

本文件是所有开发者与 AI Agent 的**顶层入口**（保持精简 < 150 行，避免每轮会话吞入无关历史）。改代码前先核对「第 1 节 红线」与「第 2 节 关键不变量」，详细背景按需查第 3 节索引。

---

## 1. Agent 工作纪律（红线）

1. **禁止擅自提交/推送/发版**：未收到用户明确指令前，绝不执行 `git commit`、`git push`、`git tag` 或创建 Release。
2. **禁止破坏性回退**：不执行 `git reset --hard` / `git clean` 清空工作区；回退前先确认目标提交。
3. **每次迭代必须写日志**：凡完成一个功能阶段、架构决策或 Bug 修复，必须同步更新：
   - `docs/devlog/<当前迭代>.md`（做了什么、实测结果、遗留风险、下次接续点）；
   - `CHANGELOG.md` 的 `[Unreleased]` 小节；
   - 涉及架构/算法路线变更时，新增或更新 `docs/decisions/ADR-xxxx-*.md`。
4. **先跑回归再交付**：修改识别或计数逻辑后，必须亲自跑通 `tests/` 全量回归与相关 `tools/check_*.py`，不凭肉眼猜结果。
5. **最小改动与纯净仓库**：临时分析脚本、录像、个人校准 JSON 不进仓库（见 `.gitignore`）；代码注释用中文，解释「为什么」而非复述代码。
6. **严禁使用 `print` 作为运行时排错手段**：核心链路统一用 `akframe.log.get_logger(__name__)` 输出到 `out/afc.log`，避免打包 `console=False` 后故障静默。

---

## 2. 计数核心关键不变量（改代码前必查）

1. **挂钟主驱动 + 费用条校准（v2.0 架构）**：关卡内运行态由 `perf_counter` × 当前逻辑速率（`1X=30`, `2X=60`, `子弹时间/拖拽=6`, `暂停=0`）连续积分推进；费用条像素与 `fp24` 模型仅在**未遮挡且清晰有效**时作为绝对标尺做轻度拉齐（详见 `docs/decisions/ADR-0001-clock-first-architecture.md`）。
2. **绝不硬掰整周期**：周期锚点 / 校准器只修小偏差；中途遇机制停条、光标遮挡或切场景时绝不硬加/减整周期帧。
3. **区分真满费与遮罩/暗态**：判满费灰底必须用核心容差 `grey146_core`（`146±3`），不用 `146±10`（`154` 是暗态正常白条）；全行均匀 `146` 灰不能被左端白条扫描误判成遮罩；HDR PQ 还原后必须同步重算 `grey146_core`。
4. **暂停冻结与余量守恒**：明确暂停时逻辑帧归零冻结；跨暂停/跨通道保留非负小数余量（绝不因浮点 eps 借位成负值）。
5. **保留 `fp24` 边界精度**：继续复刻游戏 `2^-24` 定点累加器（含 `30×10, 31` 边界周期）与负费半速模型。
6. **界面不注册全局键盘快捷键**：避免与游戏内快捷键冲突。

---

## 3. 文档与代码索引

| 类别 | 路径 | 说明 |
| --- | --- | --- |
| **架构决策 (ADR)** | `docs/decisions/` | 重大技术选型与拒绝方案（必读 `ADR-0001-clock-first-architecture.md`） |
| **迭代开发日志** | `docs/devlog/` | 按阶段记录的 Agent 工作日志、实测指标与接续入口 |
| **版本变更日志** | `CHANGELOG.md` | 面向版本的变更记录（Keep a Changelog） |
| **历史实测档案** | `docs/费用条读取逻辑.md` | v1.x 阶段实测像素与排坑原始记录（5344 行，仅按需检索，勿整篇通读） |
| **图像识别层** | `src/akframe/vision/`（及兼容壳 `features.py`） | 费用条抗光标遮挡识别、暂停/倍速/负费 HUD 特征、图像处理原语 |
| **计数引擎层** | `src/akframe/engine/`（及兼容壳 `state.py`） | `BattleGate`、`ClockIntegrator`、`BarCalibrator`、`Counter`、`fp24.py`、`synthesis.py` |
| **几何与校准** | `src/akframe/geometry.py`, `calib.py`, `align.py` | ROI 几何、分辨率表、手动校准叠加 |
| **采集与窗口** | `src/akframe/live.py`, `window.py`, `win32.py` | BitBlt ROI 抓取、实时采样线程（带 `RLock`）、Win32 封装 |
| **界面与打轴器** | `src/akframe/web/`（及经典 Tk `ui.py`、`timeline_store.py`、`timeline_editor.py`、`scale.py`） | PRTS Studio 无边框主面板 + 双独立二级窗（轴库编辑器 / 设置与校准），默认 `--ui studio` |
| **自动检索与启动** | `src/akframe/launcher.py` | 纯标准库游戏路径四级自动检索（PC 端 + 主流模拟器）、当前用户计划任务 `AFC_GameAutoStart` 与轻驻留监听 `--watch-game` |
| **离线录像（冻结）** | `src/akframe/video.py`, `capture.py`, `cli.py` | 维持现状，不再作为主开发方向 |
| **黄金验证工具** | `tools/extract_golden.py`, `tools/eval_golden.py` | 实机短录屏 ROI 切片提取与逐帧误差评测 |
| **真实像素回归** | `tests/test_real_golden.py`, `tests/fixtures/real_clips/`, `tests/test_studio_web.py`, `tests/test_launcher.py` | 5 段真实微片段 + Studio Web/API + 启动器检索与计划任务 Mock 单测 |

---

## 4. 常用开发与回归命令

```powershell
# 统一 UTF-8 输出（防止 Windows GBK 控制台打印 emoji 报错）
$env:PYTHONIOENCODING='utf-8'

# 运行统一回归测试（支持 unittest 原生零依赖运行，或 pytest）
python -m unittest discover -s tests -v
# 仅跑 5 段轻量级真实像素微片段回归（CI 必跑子集，秒级完成）
python -m unittest tests.test_real_golden.TestRealPixelMicroClips -v
# 本地全量黄金切片双模式离线评测（固定档 / 自动档）
python tools/eval_golden.py out/golden/*.npz --check
python tools/eval_golden.py out/golden/*.npz --fpc auto --check
# 若已安装 pytest：
python -m pytest -v

# 启动实时 GUI
python run_monitor.py

# 本地打包 Windows 版本
powershell -ExecutionPolicy Bypass -File build_app.ps1
```

---

## 5. 发布前检查表

- [ ] `src/akframe/__init__.py` 的 `__version__` 与目标 tag 一致。
- [ ] `CHANGELOG.md` 与 `docs/devlog/` 已同步更新。
- [ ] `tests/` 全量回归通过，`git status` 无临时脚本/录像/个人校准文件。
- [ ] 本地打包 `AFC.exe` 冒烟启动正常，日志正常落盘至 `out/afc.log`。
