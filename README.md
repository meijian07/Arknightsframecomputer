<div align="center">

<img src="assets/logo/afc/afc-icon.svg" width="104" alt="AFC logo">

# AFC

**Arknights Frame Counter · 明日方舟全局逻辑帧计数器**

面向 Windows 的明日方舟实时逻辑帧计数与打轴工具。

不读取游戏内存，不修改游戏文件，只截取画面中的费用条、暂停键与倍速键，实时显示当前逻辑帧并配合提词器打轴。

[![Platform: Windows](https://img.shields.io/badge/Platform-Windows-blue.svg)](https://www.microsoft.com/windows)
[![Python: 3.9+](https://img.shields.io/badge/Python-3.9%2B-3776AB.svg)](https://www.python.org/)
[![GitHub Release](https://img.shields.io/github/v/release/meijian07/Arknightsframecomputer)](https://github.com/meijian07/Arknightsframecomputer/releases)
[![GitHub Downloads](https://img.shields.io/github/downloads/meijian07/Arknightsframecomputer/total)](https://github.com/meijian07/Arknightsframecomputer/releases)
[![License: CC BY-NC-SA 4.0](https://img.shields.io/badge/License-CC_BY--NC--SA_4.0-lightgrey.svg)](LICENSE)

</div>

## 目录

- [下载与启动](#下载与启动)
- [主要功能](#主要功能)
- [使用说明](#使用说明)
- [使用前注意与已知限制](#使用前注意与已知限制)
- [工作原理简介](#工作原理简介)
- [开发、测试与打包](#开发测试与打包)
- [项目结构](#项目结构)
- [声明与许可](#声明与许可)
- [鸣谢](#鸣谢)

## 下载与启动

1. 前往 [GitHub Releases](https://github.com/meijian07/Arknightsframecomputer/releases/latest) 下载最新的 Windows 压缩包（`AFC-v*-win64.zip`）。
2. 解压到任意英文或中文目录后，双击 `AFC.exe` 即可运行，无需安装。
3. 进入游戏关卡，确保费用条、暂停键和倍速键完整可见，完成校准后点击「开始」。

实时计数基于 Windows 抓屏，**不需要 ffmpeg**；只有离线录像分析工具（`run_reader.py`）才需要 ffmpeg。

- 在「设置与校准 → 启动与退出」中开启监听后，可在启动游戏时自动弹出 AFC（免管理员权限）。
- 默认启动新版 **PRTS Studio** 桌面界面；如需旧版经典界面，可添加命令行参数 `--ui tk` 启动。

## 主要功能

### 1. 挂钟主驱动 + 费用条实时校准的计数内核

- 以系统时间为主驱动、费用条像素变化辅助校准，避免依赖单一画面信号。
- 解决减费环境下开头几帧读不到、低回费（25% / 负费）漏帧、鼠标光标划过费用条跳变等问题。
- 识别暂停键「双平行竖条 + 中间暗缝」的真实几何特征，大幅减少白色光标移过暂停键造成的误跑表和误暂停；在费用条刚满或刚空等边界位置同样带有静止停表保护。
- 优化满费（99 MAX）状态下的识别耗时与单帧步进落定逻辑，减少逐帧操作漏帧和少一帧滞后。
- 支持 1X / 2X / 子弹时间（固定 6 帧/秒）以及局内负费（自动扫描费用数字左侧减号）。

| 回费效率档位 | 对应帧数 / 费 | 说明 |
| --- | --- | --- |
| `100% 正常` | 30 帧 / 费 | 常规关卡 |
| `75% 一减费` | 40 帧 / 费 | 一级减费 |
| `50% 二减费` | 60 帧 / 费 | 二级减费 |
| `25% 三减费` | 120 帧 / 费 | 三级减费 |
| `自动 识别` | 动态识别 | 运行过程中自动估算回费档位 |

> 若同时存在局内负费（出现减号），实际每费逻辑帧数会翻倍（例如 25% 负费为 240 帧/费）。

### 2. 全新桌面界面（PRTS Studio）

- **主计数面板**：无边框圆角置顶窗口，记忆窗口位置与展开状态；支持「标准 / 精简」双态切换（精简态仅保留核心读数、控键和展开图标）。
- **底部可折叠提词器**：收起键位于面板/提词器底部，展开后可按四档高度自适应显示（完整滚动轴 / 前中后 3 行 / 前后 2 行 / 下一条操作），支持直接打点写入轴库与切换轴文件。
- **4 套界面主题**：内置深色与极光（`aurora`）等 4 套配色主题，界面与刻度滚轴统一联动。
- **独立「轴库与编辑器」窗口**：管理 `maps/` 目录下的 Markdown 轴文件，支持新建、搜索、排序、多选删除、导入导出、撤销/重做、未保存 `*` 提醒、插入 `+ 备注`、右侧预览勾选后部分帧批量平移、同帧节点微错位与悬停提示，以及倒计时音效「试听」。
- **独立「设置与校准」窗口**：集中管理输入源、外观主题、倒计时音效、运行诊断与启动联动；内置 **8 倍放大镜框选器**，可在弹窗内直接对费用条、暂停键、倍速键做 1 像素微调。

### 3. 自动发现游戏与启动联动

- 自动检索明日方舟官方 PC 端与常见安卓模拟器（MuMu / 雷电 / BlueStacks / 夜神 / 逍遥），也支持手动添加任意 `.exe`。
- 可按需开启以下三项联动：
  - **启动游戏时自动启动 AFC**（使用当前用户自启机制，无需管理员权限，自动绑定窗口但不擅自点「开始」）；
  - **启动 AFC 时同时启动默认游戏**；
  - **随游戏进程关闭自动退出**。

## 使用说明

### 主面板操作

- **开始 / 暂停 / 继续 / 重置**：控制采样与计数归零。
- **回费效率栏**：直接点选 `100%` / `75%` / `50%` / `25%` / `自动`，切档即时生效。
- **右上角图标栏**：切换精简模式、打开设置与校准、最小化、最大化/还原、关闭。
- **底部折叠条**：展开或收起提词器，展开态可切换轴文件、快速打点或打开轴库。

程序不注册全局键盘快捷键，避免与游戏内操作按键冲突。

### 输入模式

- **PC 端**：直接抓取明日方舟 PC 客户端窗口，自动按客户区尺寸推算检测框位置。
- **窗口**：抓取任意可见窗口（如模拟器或播放器里的录屏）。若画面被裁切或缩放，配合手动校准即可。

### 手动校准（8 倍放大镜）

1. 打开右上角齿轮「设置与校准」，点击手动框选。
2. 分别选择 **费用条 / 暂停键 / 倍速键**，在画面上拖拽框选对应区域（费用条左右贴住条槽，上下贴合白条）。
3. 借助 8 倍放大镜与弹窗内的微调按钮逐像素对齐边缘。
4. 应用保存后自动生效，切换分辨率或游戏 UI 缩放后建议重新校准。

负费减号框会根据费用条位置自动推算，无需单独框选。

### 轴文件格式

轴文件使用简单的 Markdown 文本，放在 `maps/` 目录下，示例：

```markdown
## 120 帧
部署 银灰 在 A2

- 350 开银灰技能
- 600 部署 能天使 朝右
- 1:05 开能天使技能
```

每行开头支持纯帧号（按 1 倍速逻辑帧计算）或 `分:秒` 时间格式；关卡名（如 `1-7`）不会被误识别为帧号。

## 使用前注意与已知限制

- 目标游戏窗口需保持可见、未被其他窗口遮挡，最小化时无法正常识别。
- 修改游戏分辨率、窗口大小或 UI 缩放后，请重新校准检测框。
- 明日方舟战斗逻辑时钟固定为 30 逻辑帧/秒（子弹时间固定 6 帧/秒），画面 60/120 帧不会改变逻辑帧率。
- 满费（99 MAX）状态下没有可参考的费用条进度，完全依靠时间计数，遇到极端短促的空按仍可能存在微小误差。
- 萨卡兹术士结晶锁定费用条等特殊关卡机制尚未单独适配。
- 模拟器可能因掉帧或画面延迟导致读数波动，优先推荐使用官方 PC 端。
- 目前仅支持 64 位 Windows 10 / 11。

## 工作原理简介

```text
每一拍抓屏采样（费用条 / 暂停键 / 倍速键 / 减号框）
├─ 关卡与暂停门控
│  ├─ 校验暂停键「双平行竖条 + 中间暗缝」形状，识别运行 / 暂停 / 光标遮挡
│  ├─ 结合倍速数字（1X / 2X）与子弹时间三角（>>>）解析当前逻辑速率
│  └─ 若触发弹窗全遮挡或费用条异常长时间静止，自动停表保护
└─ 计数引擎（挂钟主驱动 + 费用条校准）
   ├─ 正常未满费：真实时间连续出数，费用条像素变化与满条回空边界持续校偏
   ├─ 满费（99 MAX）：按当前倍速直接推进时间，并优化单帧步进的起停落定
   └─ 暂停或不在关卡内：冻结计数，不凭空增长
```

更细的技术设计与版本演进见 [docs/decisions/ADR-0001-clock-first-architecture.md](docs/decisions/ADR-0001-clock-first-architecture.md)、[docs/费用条读取逻辑.md](docs/费用条读取逻辑.md) 与 [CHANGELOG.md](CHANGELOG.md)。

## 开发、测试与打包

### 环境准备

需要 64 位 Windows 与 Python 3.9 及以上（带 `tkinter`）：

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\python.exe run_monitor.py
```

常用启动参数：

- `--ui studio`（默认）：启动新版 PRTS Studio 桌面界面
- `--ui tk`：启动旧版经典 Tkinter 界面
- `--ui browser`：以默认浏览器打开本地界面
- `--ui headless`：无界面模式
- `--port <端口号>`：指定本地服务端口

### 运行测试

```powershell
$env:PYTHONIOENCODING='utf-8'
.venv\Scripts\python.exe -m unittest discover -s tests -p "test_*.py" -v
```

测试覆盖核心计数引擎、抗光标遮挡（费用条与暂停键）、5 段仓库内置真实像素微片段（有本地黄金集时自动加跑全量回归）、启动联动、PRTS Studio 本地接口及旧版回归脚本。

### 本地打包

```powershell
powershell -ExecutionPolicy Bypass -File build_app.ps1
```

产物生成于 `dist\AFC\AFC.exe`。正式版本由 GitHub Actions 在推送 `v*` 标签后自动测试、构建并上传至 Releases，仓库源码不存放打包压缩包。

## 项目结构

```text
AFC/
├─ run_monitor.py                 # 主程序入口（支持 studio / tk / browser / headless）
├─ run_reader.py                  # 离线录像分析入口（需 ffmpeg）
├─ build_app.ps1                  # Windows 一键打包脚本
├─ akframe.spec                   # PyInstaller 打包配置
├─ pyproject.toml                 # 项目元数据与工具配置
├─ requirements.txt               # 运行依赖（numpy / pillow / aiohttp）
├─ CHANGELOG.md                   # 版本变更记录
├─ LICENSE                        # CC BY-NC-SA 4.0 协议
├─ README.md
│
├─ src/akframe/
│  ├─ engine/                     # 挂钟主驱动计数引擎、门控与费用条校准器
│  │  ├─ counter.py
│  │  ├─ battle_gate.py
│  │  ├─ bar_calibrator.py
│  │  └─ clock_integrator.py
│  ├─ vision/                     # 抗遮挡费用条视觉检测
│  ├─ web/                        # PRTS Studio 本地服务、桥接、桌面宿主与静态前端
│  ├─ launcher.py                 # 游戏自动检索、自启监听与退出联动
│  ├─ features.py                 # 费用条 / 暂停键（双竖条校验）/ 倍速键 / 减号特征
│  ├─ geometry.py                 # ROI 几何与分辨率推算
│  ├─ resolutions_measured.json   # 实测分辨率校准表
│  ├─ live.py / window.py         # PC 端与任意窗口实时抓屏
│  ├─ win32.py / capture.py       # Windows API 与抓屏抽象
│  ├─ state.py / fp24.py          # 旧版状态机与定点费用相位模型
│  ├─ cost_rate.py / settings.py  # 回费档位识别与配置持久化
│  ├─ timeline.py / timeline_store.py / timeline_editor.py
│  ├─ scale.py / scale_render.py  # 刻度滚轴布局与渲染
│  ├─ ui.py / ui_theme.py         # 经典 Tkinter 界面与主题
│  ├─ boxpick.py / calib.py / align.py
│  ├─ log.py / paths.py / demo.py / synthesis.py / video.py
│  └─ cli.py
│
├─ templates/                     # 1X / 2X / 子弹时间识别模板
├─ maps/                          # 示例轴文件
├─ assets/logo/afc/               # 应用标志与图标
├─ tests/                         # 单元测试与真实像素微片段回归
│  └─ fixtures/real_clips/
├─ tools/                         # 校准、诊断、黄金切片评测与自检脚本
├─ docs/                          # 设计文档、ADR、迭代日志与实测资料
│  ├─ decisions/
│  ├─ devlog/
│  ├─ images/
│  └─ 费用条读取逻辑.md
└─ .github/workflows/
   ├─ ci.yml                      # push / PR 自动回归测试
   └─ release.yml                 # v* 标签自动测试、打包与发布 Release
```

## 声明与许可

- 本项目采用 **[CC BY-NC-SA 4.0（署名-非商业性使用-相同方式共享 4.0 国际）](LICENSE)** 协议开源：
  - **可自由使用、修改与分发**，但必须**保留署名**并注明出处与协议链接；
  - **禁止用于任何商业目的**（如售卖、打包收费、商业集成等）；
  - **衍生作品必须沿用相同的 CC BY-NC-SA 4.0 协议**开源分发。
- 本工具仅基于屏幕画面识别，**不修改游戏文件、不读取游戏内存**。

## 鸣谢

- [ArknightsCostBarRuler](https://github.com/ZeroAd-06/ArknightsCostBarRuler)：校准思路的重要参考。
- [MaaAssistantArknights](https://github.com/MaaAssistantArknights/MaaAssistantArknights)：图像识别思路参考。
- [arknights-frame-assistant](https://github.com/CloudTracey/arknights-frame-assistant)：不可或缺的测试工具。
- DSv4f，她构建了本项目最初的主要代码，以及所有参与测试和提供反馈的玩家。
