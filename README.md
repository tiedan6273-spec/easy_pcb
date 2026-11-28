# easy_pcb (`pcb-design-workbench`)

面向 AI Agent 的**嘉立创 EDA 专业版（EasyEDA Pro）原理图与 PCB 设计工作台 Skill**，支持从需求澄清、原厂资料与器件选型、原生工程绘制与回读，到交互式 2D/3D 布局规划、布线规则检查、板后电路仿真/铜阻/阻抗计算以及打样交付前逐脚复核的完整硬件工作流。

## 核心能力

| 模块 | 目录 / 入口 | 说明 |
| :--- | :--- | :--- |
| **技能入口** | [SKILL.md](SKILL.md) | Agent 触发描述、工作流总纲与各子模块路由 |
| **设计输入** | [intake/GUIDE.md](intake/GUIDE.md) | 需求整理、引脚与电源树定案、接口及机械约束梳理 |
| **嘉立创原生绘图** | [eda/GUIDE.md](eda/GUIDE.md) | 新建/编辑 `.eprj3` 工程、器件库查询、桌面 CLI/MCP 与通用 Bridge 接入 |
| **硬件评审与布局布线** | [hardware/GUIDE.md](hardware/GUIDE.md) | 低功耗 IoT 与混合信号评审、离线 2D/3D 布局规划与验证页、嘉立创工艺档案与布线检查扩展 |
| **电路仿真与板后计算** | [simulation/GUIDE.md](simulation/GUIDE.md) | ngspice 瞬态/交流/热/功率分配仿真、原生板直流铜阻提取、二维阻抗截面与铜片电阻求解 |
| **板图复核与交付** | [review/GUIDE.md](review/GUIDE.md) | 原理图与 PCB 网表逐脚比对、同层叠线/端帽间隙检查、丝印与制造层复核 |
| **安装与环境体检** | [安装与迁移.md](安装与迁移.md) · [setup/验证记录.md](setup/验证记录.md) | Windows 一键安装校验、Python/ngspice 探测与冒烟验证说明 |

## 目录结构

```text
easy_pcb/
├── LICENSE                    # MIT 开源协议
├── README.md                  # 仓库说明
├── SKILL.md                   # Skill 主入口（name: pcb-design-workbench）
├── 安装与迁移.md               # Windows 完整安装、依赖配置与换机指南
├── package-manifest.json      # 发布文件清单与 SHA-256 校验值
├── agents/                    # Agent 元数据配置
├── intake/                    # 设计输入与接口定案指南
├── eda/                       # 嘉立创原生工程生成器（easyeda-eprj3）与 CLI/MCP 适配
├── hardware/                  # 低功耗/混合信号参考资料、离线 2D/3D 布局验证页与布线检查扩展
├── simulation/                # ngspice 参数化电路网表、铜阻/阻抗/批量扫描脚本与匿名示例
├── review/                    # 网表逐脚比对与铜形接触/叠线检查脚本
├── setup/                     # 安装器（install.ps1）、环境体检（doctor.py）与打包脚本（release.py）
└── test/                      # 匿名样板与核心冒烟测试套件
```

## 快速开始（Windows）

### 1. 获取仓库

```powershell
git clone https://github.com/tiedan6273-spec/easy_pcb.git
cd easy_pcb
```

### 2. 安装技能到本机 Agent 目录

按 `package-manifest.json` 校验文件完整性后自动安装到 Codex 技能目录（默认 `%USERPROFILE%\.codex\skills\pcb-design-workbench`）：

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\setup\install.ps1
```

> 若在其他支持 Agent Skills 的客户端使用，也可将本仓库直接放到对应客户端的 `skills/` 目录中。

### 3. 配置独立 Python 计算环境与工具探测

```powershell
$venvDir = Join-Path $env:LOCALAPPDATA 'pcb-design-workbench\venv'
py -3.12 -m venv $venvDir
$py = Join-Path $venvDir 'Scripts\python.exe'
& $py -m pip install -r .\setup\requirements.txt
& $py -X utf8 -B .\setup\doctor.py
```

### 4. 运行核心冒烟检查

```powershell
node .\test\eda-smoke.mjs
& $py -X utf8 -B .\test\review_smoke.py
& $py -X utf8 -B .\test\simulation_smoke.py
```

详细依赖版本（嘉立创 EDA 专业版、Node.js、Python 3.12、ngspice 47 与布线检查扩展安装）请参见 [安装与迁移.md](安装与迁移.md)。

## 上游项目与开源许可

本仓库原创部分采用 [MIT License](LICENSE) 开源；随包整合的以下上游项目均保留原始许可文件与归属说明：

- [low-power-iot-hardware-design](https://github.com/donghuixin/low-power-iot-hardware-design) — 低功耗/混合信号硬件资料、离线布局规划与验证页、嘉立创布线检查扩展（[MIT](hardware/upstream/LICENSE) / [Apache-2.0](hardware/upstream/eext/lpiot-routing-check/LICENSE)）
- [easyeda-eprj3-skill](https://github.com/easyeda/easyeda-eprj3-skill) — 嘉立创原生工程生成器与模板（[MIT](eda/generator/LICENSE)）
- [easyeda-api-skill](https://github.com/easyeda/easyeda-api-skill) — 嘉立创编辑器 Bridge / Run API Gateway 接入脚本
- 随附前端与桥接依赖：[three.js](hardware/upstream/assets/layout-planner/vendor/three.LICENSE)、[ws](hardware/bridge/vendor/ws/LICENSE)
