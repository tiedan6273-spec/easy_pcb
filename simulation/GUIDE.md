# 电路仿真与板后计算

并发负载、地互阻和闭合回路电感见[并发供电与寄生](并发供电与寄生.md)。USB 双向配长、扇出与截面建模见[差分与回流](../review/差分与回流.md)。脚本选择按任务裁剪，现有工程从已验证的模型和本轮变化开始。

分析板层数、内外层线宽、并发负载或回流发热时，先读[逐层载流、铜损与温升](逐层载流与温升.md)。

从技能根目录运行以下命令。第一次使用需要能运行 Python 3.10+。电路网表使用 ngspice 批处理器，SmartCare 的复算使用 47 版。Windows 可通过 `--ngspice "安装目录/Spice64/bin/ngspice_con.exe"` 指定程序，也可配置 `NGSPICE` 环境变量或系统 PATH。铜路和截面计算需要 NumPy、SciPy。读取原生板直线、求面铜电阻还需要 Shapely 2。数值库可按需装入项目自己的环境。

```powershell
python -m pip install numpy scipy "shapely>=2"
python simulation/run.py --help
python simulation/run.py gate-step --parameters
python simulation/copper.py --help
python simulation/fields.py --help
python simulation/sample_sections.py --help
```

## 生成电路工况

对于铺铜后的整板仿真，先从重新打开的 PCB 导出 Gerber、镀通孔与非镀通孔钻带以及飞针表。用同一套坐标把铜形、回流端口、器件面别和热源配准。电磁模型写明激励幅值、频率、回路闭合与观察高度。热模型写明功率如何分到板上、环境和两面散热条件。粗细网格比较有助于识别对窄缝、接触面积敏感的结果。交付前可用下例核对求解记录登记的输入版本。配对记录接受 `gerber_sha256` 或 `cam_sha256`。已声明的所有制造哈希都要一致，仅标为 `--board-only` 也不会忽略矛盾的制造哈希。几何连通和温升需要分别求解。

```powershell
python simulation/verify_post_pour.py board.epcb2 manufacturing.zip --paired thermal.json nearfield.json --board-only sections.json --identity-only
```


### 分清“版本一致”“局部复算”“设计指标”

`verify_post_pour.py` **只核对输入身份**：旧 JSON 字段 `all_match` 保留；即使为真，`solver_status` 仍是 `not_verified`。没有显式 `--identity-only` 时，匹配也返回 3，不可作为仿真门禁。身份不符返回 1。旧工作流若仅需身份核对，应补 `--identity-only`。

对以下两个受支持的局部问题才使用可复算回执，从可信本地程序重算，不执行回执里的网表或命令。示例中板图、参数文件和阈值文件由调用方独立指定，而不是相信结果包自己声明的输入：

```powershell
# rc.json = {"r_ohm":1,"c_f":0.0000022}；ngspice 通过 NGSPICE 或 PATH 找到。
python simulation/validate_receipt.py run rc-step --board board.epcb2 --config rc.json --bundle new-rc-run
python simulation/validate_receipt.py verify rc-step --board board.epcb2 --config rc.json --bundle new-rc-run --evidence-only

# 单网、两个已核实的焊盘端子、单个温度/电流工况；大小范围和 SI 单位见 examples/native-dc.json。
python simulation/validate_receipt.py run native-dc --board board.epcb2 --config dc.json --bundle new-dc-run
python simulation/validate_receipt.py verify native-dc --board board.epcb2 --config dc.json --bundle new-dc-run --criteria design-limits.json
```

- `rc-step`：理想单位阶跃、无负载串阻/并电容，指标 `rise_10_90_s` 与 `final_v`。板 SHA 只绑定版本；元件取值、节点对应、输入负载及偏压等应另附来源。本脚本不从板图证明器件取值正确。核实进程、日志行数、源/输出电压列、采样窗、波形与解析解；缺波形、非有限值、求解中断、未收敛或输出被修改均不采信。
- `native-dc`：重新从原生工程提取直线轨迹和普通通孔，用既有 SciPy 求解器重算，核对原始图元、端子配置、支路解和功率平衡；`r_ohm_20c`、`drop_v`、`loss_w`。锚点/层叠/铜厚由调用者独立核实。不包含同网覆铜的二维分流、焊盘扩散、元件内阻、其它回路及温升。
- 判据示例：`{"model":"rc-step","basis":"本示例的解析 RC 容差，不是实板要求","metrics":{"rise_10_90_s":[0.0000048,0.0000049]}}`。正式判据应有设计来源与适用工况，不取自待验结果；只对列出的指标生效。证据检查不带阈值时 `design_status=not_evaluated`。独立阈值不符时 `local_criteria_failed`（退出 1）；所列阈值全满足时 `local_criteria_met`（退出 0）。错误、依赖变化、不支持、证据不足退出 2。所有结果均为 `whole_board_validated=false`。
- 保存模型/脚本/依赖版本、板图与配置指纹、原始结果、日志、回执与独立判据。任何指纹变化需重跑；一份正确回执不等于硬件实测。含覆铜的整网压降、充电器闭环/切换、温升及场分布均不能用这两个局部算例签核。旧 `run.py` 与 `copper.py` 其它工况仍可使用，不自动升级为已验证。


每次运行对应一个工况。每个参数可在同名 `models/*.cir` 文件开头的 `.param` 行查到。用重复的 `--set 名称=数值` 替换对应值，使用伏、安、欧、亨、法、秒等 SI 单位，数值支持科学计数法。温度参数单位为 °C。线束、探头和负载按实际项目取值，记录器件资料和工况依据。需要保存板本对应关系时可传入 `--board 原生板.epcb2` 记录 SHA-256。

```powershell
python simulation/run.py load-step --out out/radar-normal
python simulation/run.py load-step --set wire_ohm=.020 --set wire_h=8e-8 --set local_cap_f=47e-6 --set local_esr_ohm=.016 --out out/radar-short
python simulation/run.py i2c --set bus_f=150e-12 --out out/i2c-long
python simulation/run.py audio-input --out out/audio
python simulation/run.py speaker-rf --out out/bead-teaching
python simulation/run.py thermal --set hot_c=45 --set skin_c=33 --set air_k_w=180 --set hot_k_w=500 --set skin_k_w=500 --out out/worn
python simulation/run.py power-priority --set load_w=44.83 --out out/power
python simulation/run.py gate-step --set start_v=5 --set end_v=0 --set driver_ohm=1.3 --out out/gate-fall
```

每个新输出目录保存实际执行的 `case.cir`、`wave.dat`、`ngspice.log` 和 `result.json`。结果 JSON 含 SI 参数、列名、采样数、网表校验码和模型指标。交流扫频的第一列是 Hz，瞬态第一列是 s，功率分配的第一列是满载比例。前后对照使用分别命名的新目录。

| 入口 | 模型和主要输出 | 用在新项目时核什么 |
|---|---|---|
| `load-step` | 源阻抗和纹波、板端去耦、正线与地回流铜阻、线束往返 R/L、远端有效电容和 ESR。输出全过程最低/最高电压和 67～79 µs 稳态纹波 | 初始 0.25 A 在 20 µs 开始阶跃，示例上升 2 µs，保持 60 µs。用 `board_ohm` 填板上正线电阻，`board_return_ohm` 填独立回流电阻，默认回流为 0 Ω。负载端只取差模，板上两项可串联等效。按实际线束填往返 R/L，避免重复计阻。首件在模组端测负载阶跃和释放过冲。 |
| `i2c` | 开漏开关、等效上拉和总线电容，输出低电平和 30% 到 70% 上升时间 | 同时接入线束和各设备，统计所有上拉，核对器件灌电流与目标速率。超过采样窗口的上升时间记为空值。 |
| `audio-input` | TF/DAC 与 FM 两路隔直、滤波、模拟开关和功放输入。输出 1 kHz 增益、TF 相对 1 kHz 的上侧 −3 dB 点、孤立 RC 转折频率 | 查阻容容差、功放输入阻抗和音源输出阻抗，装机测底噪、削顶及切换音量。 |
| `speaker-rf` | 一根喇叭线的共模传递，比较直连、磁珠、磁珠加电容。输出 1～300 MHz 扫频及 98 MHz 的差值 | 填实际线长、传播速度、寄生电感和磁珠模型。结论限于端口传递函数，FM 弱台、辐射、音质另测。 |
| `thermal` | 主舱、环境进风、皮肤和自热的热 RC 网络。按恒定水汽分压计算 600 s 后的温湿度 | 热阻、热容、边界温度均需按装壳实测估计。湿气进入或凝露需另建模型。 |
| `power-priority` | 扫描空载至满载，输出可用功率、允许的充电电流和电池补流功率 | 模型处理静态能量分配。上板再核对转换器效率、换源、限流与关机充电。 |
| `gate-step` | 以本地源极为参考，串联驱动电阻、PCB 铜阻、假设的回路电感、MOS 栅阻及线性 Ciss。输出 10% 到 90% 边沿和电压极值 | 上升/下降分别用实际源/灌电阻，进行环路电感及 Ciss 扫描。米勒效应、半桥互耦、真实开关负载和闭环需对应厂商模型或示波器波形。 |

### 磁珠厂商模型

默认内置的是为教学编写的线性 RLC 磁珠模型，`result.json` 把它标为 `synthetic uncalibrated RLC`。做指定料号的定量比较时，按村田官网对应下载条款取得 BLM21 系列的双端子 SPICE 子电路，检查 `.SUBCKT` 名和引脚顺序，然后将该文件保存在自己的模型库里。[村田磁珠 SPICE 模型](https://www.murata.com/tool/data/spicedata/netlist-ferritebead)

```powershell
python simulation/run.py speaker-rf --bead-model "我的模型/BLM21PG121SN1.mod" --bead-name BLM21PG121SN1 --out out/bead-vendor
```

执行器会在临时求解目录内读取这份独立模型，记录 SHA-256 和子电路名。结果中的网表通过 `.include vendor.mod` 引用它，再次手工运行时由有权使用的人在该网表旁提供相同模型。SmartCare 30 cm、98 MHz、25 °C、零直流偏置示例使用实际村田模型得到约 11.2 dB 的附加衰减，合成模型有自己独立的输出。

## 直流网络、续航与采样误差

### 从新板建立电阻网络

先读取目标板的单个网络。 `--inspect` 列出该网的成品文件校验码、原生 PAD_NET 的位号与脚号、带层及毫米坐标的线段、过孔和待人工建模的对象。多 PCB 文件用 `--board-uuid` 指定文档。在实际制造层或原生板确认每个端子的铜接触点，将其坐标和层号写进配置。层高采用各铜层中心的实际 z 坐标，区分每层铜厚、成品孔内径和电镀厚度。

```powershell
python simulation/native_dc.py simulation/examples/trace-via-coupon.epcb2 --inspect VPLUS
python simulation/native_dc.py simulation/examples/trace-via-coupon.epcb2 --config simulation/examples/native-dc.json --out native-copper.json
python simulation/copper.py native-copper.json --board simulation/examples/trace-via-coupon.epcb2 --out native-result.json
```

上例为合成的原生记录样板，主电流经过两层总长 17.78 mm、宽 0.508 mm 的铜线及一只通孔。35 µm 面铜、1.6 mm 层间距、0.3048 mm 成品孔内径、25 µm 孔铜下，2 A 时约 **36.61 mV**。分支在线段中间相交时会拆出独立节点，支路末端开路时流过它的直流电流为零。

把配置中的 `nets[].net`、`source/sink`、`pads`、`layer_z_mm`、`copper_um` 和 `via_plating_um` 替换成新板的值。每个同网焊盘都要有对应的已核坐标与层，`pad_review` 记录它们各自接触面的依据。也可用 `ports` 给同层中心线上的测试位置命名，格式同 `pads`。将相同板图哈希写入配置后，后续板修订会提示重新绑定。输出包含每段的原生图元 ID、分支节点和层、孔筒换层高度、端子映射、板文件哈希与模型适用范围。`native_dc.py` 仅提取带网名直线与普通通孔，使用经过核对的理想焊盘锚点。它会拒绝只靠铜边/端帽接触、重叠线、缺少端子、开路、非标准过孔，以及带网名的弧、铺铜或其他铜对象。大面积焊盘内的扩展电流、压接连接器和通过孔壁以外区域分流的网络应建立局部铜片或等效电阻，再参与后续直流计算。

```powershell
python simulation/copper.py simulation/examples/copper.json --out copper-result.json
```

`examples/copper.json` 包含可编辑的节点和支路。对新设计，先从对应版本的 EDA 取得物理端点、层号、线长、线宽、过孔连层和实际铜厚。把焊盘、分支与换层点作为节点，在真实的接点处分段。中心线端帽擦边、图层投影交叉等疑点先用布线复核工具定位。焊盘或面铜明显存在电流扩散时，用下一节的面铜电阻替代退化的零长度中心线估计。

| JSON 字段 | 值及单位 |
|---|---|
| `paths[].source/sink` | 源与负载的节点名，须在 `edges[].ends` 出现。 |
| `edges[].kind=trace` | `length_mm`、`width_mm`、`copper_um`。 |
| `edges[].kind=via` | `length_mm` 为实际换层长度，`finished_hole_mm` 为成品内径，`plating_um` 为孔壁厚。并联过孔分别建边。 |
| `edges[].kind=equivalent` | `r_ohm_20c` 为对应铜段的 20 °C 等效电阻。示例中的电池、模块、左右声道使用归档铜阻，不含整板几何。 |
| `operating_points[]` | `current_a`、`copper_c`。统一铜温、均一温度系数。输出边的电流分流比例、路径压降与 I²R 损耗。 |
| `stereo` | 左右两路桥接正负铜线按声道串入 `channel_routes`，`series_ohm_per_channel` 包含该声道两条腿的磁珠 DCR，使用 20 °C 阻性通带模型。 |
| `energy[] / kelvin[]` | 电池 Wh、可用比例、效率、平均负载 W、时间 h。分流器 Ω、电流 A、混入的走线 Ω。 |

九段电池正线的归档等效参数在 20 °C、6 A 时得到约 118.04 mV、0.708 W。模块正线 2 A 时约 33.68 mV，4 Ω 双声道通带差约 0.303 dB。按实际连接将保险丝、连接器、开关和回流另行纳入。37 Wh、80% 可用、90% 效率、4 h 对应 6.66 W 平均负载预算。

## 射频、USB 和局部功率铜片

```powershell
python simulation/fields.py simulation/examples/fields.json --out field-result.json
python simulation/sample_sections.py my-board.epcb2 simulation/examples/sample-sections.json --out board-sections.json
python simulation/fields.py board-sections.json --board my-board.epcb2 --out board-fields.json
```

- `sections` 中填写导体宽度、成品铜厚、到参考平面的介质厚度、介电常数、阻焊厚度与介电常数。差分线另填边到边间距 `gap_mm`。`meshes` 给出粗、细两档步长 mm 和外边界到计算区的介质厚度倍数。二维有限体积求解从实际介质与全空气的单位长度电容取得单端或差分阻抗，同时返回两档结果的差值。
- `sample_sections.py` 调用同一技能的 `review/track_contacts.py` 读取板内直线。示例配置指定顶层、介质层、阻焊层的原生层号、单端网名和差分网名。先换成新板所用的层号和网名，确认连续的参考地。程序按每个单端网络的实布线宽采样，每对差分网络选择满足搜索条件的最长平行重叠段，保存几何及线段 ID。多 PCB 文档文件在输入配置中指定 `board_uuid`。一般 JSON 尺寸输入也可用于仅有叠层和截面尺寸的项目。
- `sheets` 的 `copper_wkt` 是该层本地铜的 Polygon/MultiPolygon（支持孔洞），`source_wkt/sink_wkt` 是对应源端和负载端的等电位接触区，坐标单位为 mm。`thickness_um` 为铜厚，`grids_mm` 至少两档。输入前把选择的实际焊盘和走线合并成铜域，去掉钻孔与避铜。工具以网格单元构建二维电阻网，报告每档有效网格数、面铜通路电阻及两档差值。跨层通路、封装寄生和闭环开关行为需分别建模。
- 可在 `copper.py`、`fields.py` 的输入 JSON 加上原始 `board_sha256` 并传 `--board` 逐字节对照。自动采样输出总是带此字段。两版 PCB 的阻抗和铜损各用自己版本的输入。首件 RF 匹配、USB 整通道和功率级振铃分别按用途复测。

## 复算 SmartCare 的两次 R8

两份实例保留各自存档的等效铜阻。校验码 `a1a6936e…` 的早期交付板使用 `examples/copper.json`。校验码 `977e7758…` 的修订板已在 U26.8 接入 R145/C174，采用 `examples/copper-r8-revised.json`。后者 6 A 电池正线压降约 121.11 mV、铜损 0.727 W，模块正线在 2 A 时约 33.57 mV。两个输入的 `parameter_source_sha256` 保留全长板图校验码。只提供 JSON 可重放既有参数，同时传入 `--board` 才会核对本地板图字节。换板后重新从对应几何取参。

```powershell
python simulation/copper.py simulation/examples/copper-r8-revised.json --out revised-copper.json
python simulation/sweep.py simulation/examples/gate-r8.json --out gate-sweep
```

修订板的 `gate-r8.json` 含四条栅极实布铜阻与源/灌电阻。四路各有上升、下降两种边沿，分别扫描 2、8、15 nH 和 1050、1370 pF，共 48 组。归档的 10%～90% 边沿为 4.93～26.98 ns，本地源极参考的栅压极值约 −1.40～5.50 V。独立线性模型用于比较寄生量对边沿和振铃的敏感性，首件在实际功率级测栅源电压。新版中的 R145/C174 属于 U26.8 的配置支路，栅极瞬态网表求解的是四个独立驱动输出。[BQ25713 资料](https://www.ti.com/lit/ds/symlink/bq25713.pdf) · [CSD17551Q3A 资料](https://www.ti.com/lit/ds/symlink/csd17551q3a.pdf)

批量入口对七种电路都适用。JSON 的 `case` 指定模型，`series[].name/set` 定义工况名与固定参数，`axes` 定义扫描轴数值列表。每个组合保留网表、波形与日志，`summary.json` 汇总每一行的指标。用于外部厂商模型时沿用 `--bead-model`、`--bead-name`。运行依据的本地原生板可以传 `--board` 与来源校验码对照。

## 核心冒烟

```powershell
python -B test/simulation_smoke.py --ngspice "安装目录/Spice64/bin/ngspice_con.exe"
```

该用例在临时目录运行七个小电路、直流网络、单线/差分截面以及一个已知长宽比的矩形铜片。带有合规的原厂磁珠模型时可加 `--bead-model` 验证 98 MHz 的参考值。
