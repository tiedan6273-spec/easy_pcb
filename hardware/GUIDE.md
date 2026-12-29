# 硬件设计、嘉立创实布复核与首件验证

从当前工程的板框、叠层、器件、固件引脚、外壳、真实负载和板厂工艺开始。用户要求评审时先读同版原理图和 PCB。要求改图时在独立工作副本操作。把模型输入、板图版本、回读结果和首件测点写在同一份报告里。

## 按问题选择能力

下表和上游参考列出的维度供工程核查。先从工程取证，剩下影响决定的问题每轮最多问两个。见[工作台的统一任务与验收流程](../intake/统一工作流.md)。

| 遇到的任务 | 查阅及执行入口 |
|---|---|
| BOM预算、缺料或低价国产候选 | [成本与供料](cost/GUIDE.md)、[原厂手册技术替代](cost/技术替代.md)。按准确MPN/SKU、实际工况、价阶、库源和装配口径，保留未证实项；仅候选，不擅自替料。 |
| 从需求定架构，选择芯片、无线制式、传感器位置 | [需求](upstream/references/01-requirements.md)、[无线选型](upstream/references/02-wireless-selection.md)、[传感器布置](upstream/references/03-sensor-placement.md)。拿接口、用电状态、待机时间、空间和资料版次逐项确认，[输入模板](upstream/assets/requirements-template.md)可直接复制。 |
| 原理图电气审查与绘制 | [信号可靠性](upstream/references/04-schematic-signals.md)、[电源架构](upstream/references/05-power-architecture.md)、[功耗预算](upstream/references/06-power-budget.md)、[图面](upstream/references/09-schematic-readability.md)、[嘉立创绘图执行](upstream/references/10-easyeda-execution.md)、[原生 MCP](upstream/references/11-eda-mcp-setup.md)。核对供电域、上电顺序、三态与反灌、开漏上拉、串联元件两端、图面标号和封装；使用工作台 EDA 模块进行生成和回读。 |
| 在指定区域自动摆放主器件、比较关键回路 | [自主摆位](placement/GUIDE.md)可从待摆器件或已有板位开始，导出两组坐标，并按同一硬约束复核关键网络。 |
| 规划双面摆件与装配 | [布局](upstream/references/07-layout.md)、[规划器](upstream/references/12-layout-planner.md)、[离线布局页面](upstream/assets/layout-planner.html)。先固定板框、孔、插座、操作面和模块外廓，再摆核心器件；去耦和匹配等周边件可跟随。2D、3D、旋转、翻面、撤销共用一份布局数据。可导出 JSON、位置 CSV、板框 DXF。 |
| 对比电流、回流、EMI、平面模态和温度 | [布局布线验证](upstream/references/13-layout-verifier.md)、[离线验证器](upstream/assets/layout-verifier.html)。填写电源、负载、功耗和散热边界；有同版真实制造数据时，导入铜皮包。报告保留默认值、工况、模型与需实测项。 |
| 约束布线、设规则、修几何 | [布线方法](upstream/references/14-routing-practice.md)、[板厂工艺](upstream/references/15-design-rules-and-process.md)、[约束与评分](upstream/references/16-routing-constraints.md)、[优先级与就近规则](upstream/references/17-routing-principles.md)、[布局回路与顺序](upstream/references/18-routing-philosophy.md)。用原生扩展或下文中立走线计划检查分支、转角、线宽、换层、回流、差分、过孔与绕行。上游经验阈值按本板手册、工艺和电气需要调整。 |
| 首件上电、故障复核与生产准备 | [Bring-up](upstream/references/08-bringup-production.md)、[审查清单](upstream/references/checklists.md)。在实测表写清测点、仪器、供电状态与通过判据；校对生产文件的层别、钻孔、阻焊、丝印、元件朝向，可测性与返修空间。 |
| 高速混合信号、接触温升、医疗手持 | [高压及联锁](upstream/references/20-hv-pulser-tr-safety.md)、[时钟/模拟前端](upstream/references/21-ultrasound-afe-clock.md)、[低噪声电源与热](upstream/references/22-low-noise-power-thermal.md)、[高速采集与 LVDS](upstream/references/23-highspeed-lvds-fpga.md)、[医疗手持电气与接触要求](upstream/references/24-medical-handheld-safety.md)、[混合信号首板](upstream/references/25-mixed-signal-bringup.md)。按实际应用选择功耗与温升、数据率与存储、纹波与噪声、采样抖动四项预算。涉及医疗用途的条款、版本和测试交由对应产品项目核定。 |

## 离线预算和交互页

在解压后的技能根目录运行以下 PowerShell 示例。先建立本次工作输出目录，Python 环境使用工作台安装说明列出的 NumPy、SciPy、Pillow 和 openpyxl。

```powershell
New-Item -ItemType Directory -Force .\out | Out-Null
$hw = '.\hardware\upstream\scripts'
$assets = '.\hardware\upstream\assets'
python "$hw\power_budget.py" "$assets\power-budget-example.json" --json
python "$hw\hw_calc.py" i2c-pullup --vdd 3.3 --cb-pf 75 --speed 400k
python "$hw\make_layout_project.py" "$assets\layout-project-example.json" -o .\out\layout.html
python "$hw\make_layout_project.py" "$assets\layout-verify-example.json" --verifier -o .\out\verify.html
```

`hw_calc.py --help` 还包含储能、分压、晶体负载、续航、抖动、纹波、脉冲储能和采集吞吐。四项预算分别用验证器「温度」比较功耗、铜与散热片，用 `datarate`、`ripple`、`jitter` 核算其余三项。向 `make_layout_project.py` 提供当前板的项目或布局 JSON 可生成专用页面。两个 HTML 均可本机离线打开，3D 使用浏览器 WebGL。保留的 `build_layout_planner.py` 和 `build_layout_verifier.py` 可从同目录源码重新构建单文件页面。

## 用嘉立创原生板图检查布线和板厂工艺

在目标 PCB 标签页读取已知会话编号及 PCB 名称。下面以原生 PCB 标签 PCB1 为例。首条命令读到的线宽、过孔内外径和焊盘以毫米保存。程序以给定的 PCB 名称与当前会话相互核对。CLI 在 PATH 之外时给 `read` 增加 `--cli`。

```powershell
$sessionId = Read-Host '输入目标工程的嘉立创 CLI 会话编号'
python .\hardware\board.py read --session $sessionId --pcb PCB1 -o .\out\native.json
python .\hardware\board.py review .\out\native.json -o .\out\extension-report.json
python .\hardware\board.py plan .\out\native.json -o .\out\route.json
python "$hw\route_lint.py" constraints .\out\route.json -o .\out\constraints.json
python "$hw\route_lint.py" order .\out\route.json --json .\out\order.json
python "$hw\route_lint.py" lint .\out\route.json --constraints .\out\constraints.json --json .\out\lint.json
python "$hw\route_lint.py" gate .\out\route.json
python "$hw\route_fix.py" .\out\route.json --constraints .\out\constraints.json -o .\out\candidate.json --diff .\out\diff.json
python "$hw\route_lint.py" gate .\out\candidate.json
python .\hardware\board.py fab .\out\native.json --copper-oz 1 -o .\out\fab.json
```

命令顺序输出约束、网络优先级、分项评分、几何问题和候选修复；`gate` 对待写入线段检查折线与分支角度。采用候选前，核对来源网络、同层铜宽、相邻净距和引脚接入，回到工作副本逐段应用，保存、重铺铜，再做原生网表比对与 DRC。中立计划保留走线、换层和焊盘几何。实际铜岛、覆铜开窗、回流参考面和不规则板框使用制造层核对。网络类推断与扩展中的就近性/拥塞可视化由设计者结合手册复核。

用 `fab_rules.py show --layers 4` 查看内置[工艺档案](upstream/assets/fab-profiles/jlcpcb.json)，核对其资料日期与本次板厂规格。用 `template` 打印工艺表模板、`import 自定义.csv -o 厂商.json` 导入自有档案，`emit --profile 厂商.json --tier standard --layers 4 -o .\out` 生成含网络类参数的 `netclasses.md`。在嘉立创的规则设置中应用适用值。也可给 `board.py fab` 加 `--profile 厂商.json --rules 规则表.csv` 对照指定工艺和实际规则。线距规则值、实际铜边净距、孔焊环和阻焊桥分别列证据；加工档位结合层数、铜厚、线路和钻孔判断，价格以制造商当次确认为准。

## 从制造文件提取实布铜皮

嘉立创需导出同版铜层 Gerber、板框和 IPC-D-356 测试网表。按叠层从顶到底给出铜层，负载定义和坐标系沿用同一块板。下列文件是随包的双层教学板；用于自己的板时替换全部四类输入。

```powershell
$fixture = '.\test\hardware\fixture'
python "$hw\extract_copper.py" --gerber "$fixture\top.gtl" "$fixture\bottom.gbl" --outline "$fixture\outline.gko" --ipc356 "$fixture\pads.d356" -o .\out\copper.json
python "$hw\make_layout_project.py" "$fixture\layout.json" --verifier --copper .\out\copper.json -o .\out\routed.html
```

先比对板框、层数、两组已知网络的焊盘与跨层路径，再读仿真报告。解析器以栅格连通区和 IPC 测试点归网。其 Gerber 通路对弧线、复杂光圈和过孔尺寸有简化；板框缺口、异形焊盘或层图与查看器不符时，记录受影响范围，采用嘉立创原生几何和独立 Gerber 查看结果复核。电流箭头和最近地过孔提示适合定位测量区域，真实波形、电磁辐射和闭壳温度须按样机工况验收。

## 布线检查助手与本地桥

通过嘉立创「扩展管理器 → 导入」选择 [布线检查助手 0.1.0](upstream/eext/lpiot-routing-check/release/lpiot-routing-check_v0.1.0.eext)。在打开的 PCB 里点「布线检查 → 打开布线检查面板」，检查、定位、查看布线优先级和修复预览。快速检查、回流和差分动画、去耦环面积、逐网回放、平行耦合风险及几何修复的操作见[扩展说明](upstream/eext/lpiot-routing-check/README.md)。

保留默认编辑器配置时，用 `board.py read` 读当前板，再用 `board.py review` 在本地 Node.js 中执行发行件原版评分、排序和修复规划函数。输出 `report`、`order`、`preview`。`preview.changes` 列出候选删除线段和添加几何。对 4.1.60 临时双电阻板的实读结果为 14 项指标、92.6 分、2 网排序。2 条提示分别为 RETURN 绕行率 1.39、底层信号总长相对顶层达 108%，预览给出 0 项几何修复。另将匿名测试快照中的一段改为非八方向后，发行件预览建议删除 1 段、添加 3 段。

如需本机代理连接，开启**本扩展**的外部交互权限。运行下面任一桥接模式，然后在 PCB 菜单点「连接本地 AI 助手」。工作台附带运行桥依赖 ws 8.21.1。Node.js 推荐用工作台已测试的 24.x，原扩展源码指定 Node ≥20.17。HTTP 模式的默认健康检查为 `http://127.0.0.1:49732/health`；扩展默认回连 `ws://127.0.0.1:49731`。

```powershell
node .\hardware\bridge\bridge.mjs
# 或为 Codex MCP 配置 command=node，args 依次为此脚本绝对路径和 --mcp
node .\hardware\bridge\bridge.mjs --mcp
```

MCP 提供 `routing_check`、`routing_order`、`routing_locate`、`routing_fix_plan`、`routing_fix_apply`、`routing_gate`。只有 `health.extension=true` 且读到当前板的位号与网络，才算连上真实扩展。可选「AI 解读」按接收者自己的模型地址和授权配置；发送内容包括报告、网络类、顺序，单条问答还会带附近网络。离线检查、定位和修复预览直接使用内置算法。

**客户端 4.1.60 的实机差异。** 测试机可用发行件中的原版读板适配器读取两网、四个焊盘与两个过孔，且可读取真实孔径。该客户端没有 `beginCommandGroup`、`commitCommandGroup`、`rollbackCommandGroup`。上游写回代码在缺少命令组时仍会逐段执行。工作台通过 `native.json` 的 `command_group_api` 显示检测结果。本机采用预览、另存独立副本、逐段改动及原生回读的方式。需要整组撤销时，用支持三项接口的客户端先在样板完成「预览、应用、撤销、几何指纹复原」再操作目标副本。扩展管理器实际注册、已连扩展写回、菜单动画与实际撤销在本机保留为待验。

## 换机冒烟与证据

在技能根目录运行。三种冒烟使用匿名小板、临时输出或本地回环端口。浏览器冒烟接收 Edge/Chrome 程序路径作为可选首个参数。

```powershell
python -B .\test\hardware\smoke.py
node .\test\hardware\bridge-smoke.mjs
node .\test\hardware\browser-smoke.mjs
```

Python 冒烟核验锁定上游文件和扩展 ZIP、功耗与计算器、板厂档案、原生尺寸换算、非八方向候选修复与回检、Gerber 归网及页面生成。Node 冒烟验证路由桥 MCP 六项工具与 HTTP 健康状态。浏览器冒烟在独立 Edge 配置打开两页，核对摆件、周边跟随、撤销、布局 JSON、CSV、DXF、报告生成和 WebGL 切换。GPU、触摸、打印比例、装配间隙按目标电脑或样板实测。

上文的双层教学板已在 Edge 中切入「布线后 · 简化模型」，预布线样例显示「布线前 · 估计」。`routed.html` 的两个网络由 Gerber 和 IPC 测试网表归出。顶、底两段独立铜线适合核验格式、网络、层别和端点；连续参考地或完整供电回路需要另外选取有相应几何的测试板。复跑布线后页面时，将 Edge 或 Chrome 的程序路径作为浏览器冒烟的第一个参数，`.\out\routed.html` 作为第二个参数。

上游使用 [0a985e75](https://github.com/donghuixin/low-power-iot-hardware-design/tree/0a985e75afdc9e2780da768bb590712ccbd4439a)。[完整上游流程](upstream/UPSTREAM.md)保留原文，来源入口改名便于工作台作为唯一技能入口。运行文件和 SHA-256 见[导入清单](upstream-files.json)。上游主体为 [MIT](upstream/LICENSE)，扩展为 [Apache-2.0](upstream/eext/lpiot-routing-check/LICENSE) 并有 [NOTICE](upstream/eext/lpiot-routing-check/NOTICE)，离线页面自带 [Three.js 许可](upstream/assets/layout-planner/vendor/three.LICENSE)，工作台桥附 [ws 许可](bridge/vendor/ws/LICENSE)和[离线适配说明](bridge/SOURCE.json)。
