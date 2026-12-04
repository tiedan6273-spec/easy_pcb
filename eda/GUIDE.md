# 嘉立创专业版绘图与编辑

本页命令从解压后的 `pcb-design-workbench` 目录运行。离线生成已有预设器件的工程只需 Node.js；与桌面客户端交互需要安装嘉立创 EDA 专业版。迁移推荐 Node.js 22 LTS 或更高版本，首版使用 Node.js 24.21.0、Windows 和嘉立创桌面 4.1.60。使用上游官方器件库搜索、导入、自动布线或截图工具时，安装上游验证的桌面 4.1.94 或更新兼容版。[客户端下载](https://lceda.cn/page/download) · [Node.js 下载](https://nodejs.org/en/download) · [上游 CLI 说明](generator/docs/cli.md)

PCB 画布看不到铺铜、出现白色高亮或反复提示 Bridge 重连时，先用[显示与连接排查](显示与连接排查.md)核对交付文件、视图和本地服务。

多页 SoC、存储器及多路供电项目，先按[泰山派原理图的绘制与读回示例](多页原理图.md)建立页间信号表、统一相似通道的读图方向，把去耦和取样注释放到对应焊盘。

## 第一次生成并打开样板

```powershell
node .\test\eda-smoke.mjs
node .\test\eda-smoke.mjs --two-sheet --native
```

第一条在新的临时目录生成单页双电阻工程并执行本地规则。第二条生成两页设计，通过独立无界面会话打开、保存、重新打开，再导出原理图和 PCB 的引脚网表及原生规则。两条命令都打印输出目录；也可加 `--out "$env:TEMP\my-new-board-check"` 指定尚不存在的目录。用嘉立创专业版打开输出目录中的 `ResistorLink/ai-resistor-link.eprj3`。其中 `build.json` 是本地检查，`native.json` 是桌面规则明细，`summary.json` 是对照结果。原生检查以实际结果内的 `pcbDrcClean` 和逐条规则明细为准。

双页样板把 R1 与 R2 分在 Input、Load 两页。LINK 连接 R1.2 与 R2.1，RETURN 连接 R1.1 与 R2.2。两页的每个网络均有电气端口。焊盘位于顶层，RETURN 经过两颗过孔与一段底层走线返回。此样板用于验证迁移和连通性。[单页设计](../test/eda-sample.json) · [双页设计](../test/eda-two-sheet.json) · [原生冒烟入口](../test/eda-smoke.mjs)

首版实测的桌面版本为 4.1.60.198f38ab。双页板临时写入的铜线在重新打开后按相同图元 ID 读回，清除并保存后再次复核。两份原生网表的四个引脚一致，原理图 ERC 为 0，PCB DRC 保留 1 条 **Netlist Error / Import Changes**；该板仍待同步复核。通用 Bridge 已完成健康检查及只读窗口枚举，绘图写入经独立桌面 CLI 会话验证。[本版脱敏验收结果](../test/eda-verified.json)

在另一份新样板中，向 `pcb_Document.importChanges` 显式传入关联原理图 UUID，执行导入并保存。两个操作都返回成功，重开后两颗元件的坐标、角度、层，四段铜线的端点、层、线宽，两颗过孔的坐标、直径、孔径，以及四个焊盘的网络完全一致。严格 PCB DRC 同步前后都报告同一条 `Import Changes`。处理真实项目时，应打开差异表逐项定位并保留未消除的条目。

## 从需求生成可编辑工程

1. 按功能分块，先记录元件型号、引脚号与功能、网络、封装及其资料来源。页面交界使用同名端口；电源旗标、方向、未连接脚分别记录。核明电源使能的默认态、接口针脚顺序、保护、负载瞬态后进入绘制。
2. 将样板 JSON 复制到工作目录。在 `parts[].pins` 用引脚编号定义意图，在 `blocks[].sheet` 分配页面。板级网络表、引脚号与符号热点、焊盘号分别核对。多单元器件、局部元件库和系统库的写法见生成器字段手册。
3. 先取几何，后画连接，再生成新目录。原理图坐标单位为 10 mil，PCB 为 mil，1 mil 等于 0.0254 mm。在 `sch.place/wires/ports` 指明符号和端口位置；每个引脚热点和端口落在导线端点。设置板框与层数，再填 `pcb.place/tracks/vias`，记录各导体所属网络、层、线宽与孔径。

```powershell
$src = '.\test\eda-two-sheet.json'
$build = '.\eda\generator\scripts\build.js'
$dest = Join-Path $env:TEMP ('eda-design-' + [guid]::NewGuid().ToString('N'))
node $build --design $src --dir $dest --geometry
node $build --design $src --dir $dest --plan
node $build --design $src --dir $dest --report "$dest-build.json"
```

4. 编辑现有工程前，先保存当前文档，再将含 `.eprj3`、`sch/` 和 `pcb/` 的整个目录复制到新工作目录。选中副本，核对路径与文档 UUID 后增量修改。生成器的 `--force` 会重建工程文件，`--keep-layout` 只复用元件坐标；有锁定对象、手工走线或铺铜时，优先在副本上原位编辑。可通过上游命令添加符号、封装、线段、网标、文本和区域，也可读写本地库。[绘图字段](generator/docs/ai-layout.md) · [器件、封装和多单元符号](generator/docs/build.md) · [增量编辑](generator/docs/workflow.md)
5. 打开原理图每一页，检查网名压线、文字重叠、跨页箭头、引脚连接、页边距和电源流向。再看 PCB 的器件分区、关键电源回流、去耦、过孔、连接器朝向、板边与开槽、装壳净空、丝印极性和测试点。
6. 读取编辑器全工程原理图网表与 PCB 网表，按位号/引脚号比对到声明。重新铺铜，分别保存、重开，并运行严格原生 ERC/DRC；报告保留每条类别、数量与位置。同步差异可点开 DRC 的 **Import Changes**，核对器件绑定、封装、焊盘号与更新预览；确认后在副本更新并复跑。发布前按板厂工艺核对 Gerber、钻孔、贴装坐标、BOM、极性和丝印；本地线段数量、源文件或 DRC 分数均不能替代原生输出与制造文件复核。[生成器规则](generator/docs/checks.md)

## 三种编辑器入口

### 桌面 CLI

PowerShell 可将以下变量设为实际安装路径。Node 封装会捕获 Windows 图形程序的标准输出；`test/eda-smoke.mjs --native` 可直接用于诊断。

```powershell
$env:LCEDA_PRO_CLI = Join-Path $env:ProgramFiles 'lceda-pro\lceda-pro.exe'
node -e "const c=require('./eda/generator/scripts/lib/cli.js');console.log(c.run(c.findCli(),['doctor']))"
```

在需要编辑的工作副本上执行 `open --path <工程索引> --headless true`。保存返回的会话编号，核对返回的 `path`，等 `dmt_Project.getCurrentProjectInfo()` 返回正确工程名，再按索引内 `profile.sheets/pcbs` 的 UUID 选择标签。首次打开可能需十余秒加载。再次确认当前文档的 UUID 后才执行写操作。4.1.60 实测使用 `invoke --session <id> --code <短脚本> --timeout 60000`；用较新客户端运行上游脚本时可用 `--code-file`。操作结束仅关闭自己新开的会话。[官方 CLI 指南](https://prodocs.easyeda.com/cn/api/guide/cli.html)

| 工作 | 操作与核验 |
| --- | --- |
| 选工程、页面及铜层 | `eda.dmt_Project.getCurrentProjectInfo()`、`eda.dmt_Schematic.getAllSchematicPagesInfo()`、`eda.dmt_Pcb.getAllPcbsInfo()`；按 UUID `eda.dmt_EditorControl.openDocument(uuid)`，随后比对 `eda.dmt_SelectControl.getCurrentDocumentInfo()`。 |
| 原理图网表与规则 | 先打开同一原理图下各页，读取 `(await eda.sch_ManufactureData.getNetlistFile('sch','JLCEDA')).text()`；`eda.sch_Drc.check(true,false,true)` 输出详细结果。 |
| PCB 网表与规则 | `JSON.parse(await eda.pcb_Net.getNetlist()).components`；按 `props.Designator`、`pinInfoMap` 导出全部焊盘网络。用 `eda.pcb_Drc.check(true,false,true)` 取详细规则。 |
| 原生绘制与保存 | `eda.pcb_PrimitiveLine.create(net,layer,x1,y1,x2,y2,width)` 返回新图元；记下 ID，保存、重开后读取对象及几何。用 `eda.sch_Document.save()` 或 `eda.pcb_Document.save()` 保存当前页。 |
| 重铺铜 | 在确认的 PCB 标签内检查 `eda.pcb_PrimitivePour` 当前版本接口。支持时 `await eda.pcb_PrimitivePour.rebuildAllCopperRegions()`；仅具有 `rebuildCopperRegions()` 时复核内层，或在专业版界面执行全板重铺。读取填充区的网络/层/数量并确认返回路径、保存并重开，再执行 PCB DRC。样板有两过孔且没有铜区，重铺效果应在带铜区的工作副本确认。 |
| 官方库和出图 | 在 4.1.94+ 使用 `node .\eda\generator\scripts\eda.js search --q "目标型号"`、`pins --lcsc C编号`、`screenshot --dir 工程目录 --doc pcb --out 输出目录`。在线器件身份按厂商料号、封装、引脚与原厂手册再次核实。 |

4.1.60 也能用原生库 API 查询真实器件。将 `$index` 指向上述匿名样板或工作副本的索引文件；脚本打开独立会话，只向系统器件库查询，下列两种检索都实测返回电阻 `C25804 / 0603WAF1002T5E / R0603`。精确查询同时读回器件、符号和封装 UUID；选型时还应核对所需阻值、功率和公差。[只读器件查询脚本](library.mjs)

```powershell
$index = Join-Path $dest 'ai-resistor-link.eprj3'
node .\eda\library.mjs --project "$index" --lcsc C25804
node .\eda\library.mjs --project "$index" --query 0603WAF1002T5E
```

### 桌面自带 MCP

在新电脑上注册本地 stdio 服务，完成后重新打开使用该服务的会话。若已有同名配置，先查看其指向。客户端工具名随版本发布，先列工具，再读取会话列表及工作副本的工程名；写入时始终传入已核对的会话 ID。[官方 CLI 与 MCP](https://prodocs.easyeda.com/cn/api/guide/cli.html)

```powershell
codex mcp add lceda -- "$env:ProgramFiles\lceda-pro\lceda-pro.exe" --mcp stdio
codex mcp get lceda
```

若桌面程序直接返回 `MCP_NOT_SUPPORTED`，使用随包的 stdio 适配器；本机 4.1.60.198f38ab 返回的正是这个错误。适配器通过桌面的原生命令 API 操作同一工程，无需另装 JavaScript 包。两种注册方式选一种；下面用单独服务名便于识别当前实现。先跑冒烟，再把指向实际安装位置的绝对路径注册到自己的助手。

```powershell
node .\test\eda-mcp-smoke.mjs
$adapter = (Resolve-Path .\eda\cli-mcp.mjs).Path
codex mcp add lceda-cli -- node "$adapter"
```

兼容服务提供 `doctor`、`sessions`、`open_copy`、`project`、`invoke` 和 `close_copy`。用 `sessions` 核对工作副本路径，用 `project` 确认工程名，再用 `invoke` 调用编辑器 API。使用短脚本，避免超出 Windows 命令长度。`close_copy` 只接受当前服务新开的会话。[兼容服务源码](cli-mcp.mjs) · [只使用新工程进行连接检查](../test/eda-mcp-smoke.mjs)

### EasyEDA API 与 Run API Gateway

此入口用于连接打开的编辑器窗口，以及查阅 API 类、枚举、接口、工程格式和扩展开发说明。安装 Git、Node.js（附 npm）和专业版客户端。脚本从官方仓库获取固定提交，核对 Git HEAD，按锁文件安装 WebSocket 依赖，并检查服务入口。程序和源码安装在外置目录，首次获取需能访问 GitHub 与 npm；如要另机离线部署，在同平台预先安装后连同该外置目录和 Node 一起迁移。[Git 下载](https://git-scm.com/downloads) · [固定版 API 源码](https://github.com/easyeda/easyeda-api-skill/tree/0394d633a54f62979544dc0006df5d26efc424d5)

```powershell
$apiDir = Join-Path $env:LOCALAPPDATA 'pcb-design-workbench\easyeda-api-0394d633'
& .\eda\install-api.ps1 -Destination $apiDir
# 在一个单独 PowerShell 窗口保持服务运行
node (Join-Path $apiDir 'scripts\bridge-server.mjs')
```

在专业版扩展管理器安装并启用 **Run API Gateway**，打开目标工作副本。分别探测 49620–49629 的 `/health`，只接受服务标识 `easyeda-bridge`，列出已连接窗口。若只有一个窗口也核对工程名；多个窗口优先向指定 `windowId` 发只读请求逐个核名。后续每次调用都显式指定目标 `windowId` 并校验返回值，避免默认活动窗口变更。[官方扩展](https://jlcext.com/item/oshwhub-official/run-api-gateway) · [上游使用说明](https://github.com/easyeda/easyeda-api-skill/blob/0394d633a54f62979544dc0006df5d26efc424d5/SKILL.md)

```powershell
$bridge = $null
foreach ($port in 49620..49629) {
  $candidate = "http://127.0.0.1:$port"
  try { $health = Invoke-RestMethod "$candidate/health" -TimeoutSec 1 } catch { continue }
  if ($health.service -eq 'easyeda-bridge') { $bridge = $candidate; break }
}
if (!$bridge) { throw 'Bridge 尚未启动，请检查 Node 服务终端。' }
$windows = (Invoke-RestMethod "$bridge/eda-windows").windows
foreach ($window in $windows) {
  $query = @{ windowId = $window.windowId; code = 'const p=await eda.dmt_Project.getCurrentProjectInfo(); return p && p.friendlyName;' }
  Invoke-RestMethod "$bridge/execute" -Method Post -ContentType 'application/json' -Body ($query | ConvertTo-Json)
}
```

窗口为零时检查 Gateway 是否启用、是否在相同用户会话运行以及工程是否打开。只收到健康状态时仅记录桥进程可用。扩展开发、源码格式、120 个 API 类和常见操作示例可在 `$apiDir/references/_index.md`、`guide/`、`format/` 中查阅。专用布线检查扩展有单独的服务与接口，见本技能硬件流程。

## 生成器来源

`generator/` 随包提供上游 2.2.11 的绘图脚本、几何模板、规则、器件工作流及格式文档。上游说明改名为 `UPSTREAM.md`，子进程采集辅助模块移入 `scripts/lib/`，CLI 临时脚本使用系统临时目录。上游开发测试、发布工作流在固定提交中可查。所有用户可执行的迁移冒烟在技能根 `test/`。[MIT 许可](generator/LICENSE) · [固定版本与开发源码](https://github.com/easyeda/easyeda-eprj3-skill/tree/acb1ed3a8c25cd4365cff95198885e46902b054d)
