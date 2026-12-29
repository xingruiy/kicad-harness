# kicad-harness

[English](README.md) | 简体中文

借助 kicad-harness，Claude Code、Codex 等编程智能体可以在 KiCad 11 中设计、修改和审查电路板。kicad-harness 提供 Python 库、命令行工具 `kh` 和一套设计规则，用于检查智能体完成的设计。

![同一块电路板的各个设计阶段：原理图、封装、布局、布线、生产文件和 3D 视图](docs/images/stages.jpg)

*[STM32G4 CAN 开发板](examples/stm32g4-can-devkit/README.md)从原理图到生产文件的设计流程。*

![六块示例板的 3D 视图：ESP32-S3 开发板、STM32G4 CAN 开发板、USB PD 电源、隔离式 RS-485 转换器、H743 飞控和四合一电调](docs/images/example-boards.jpg)

*图中六块示例板按同一比例展示，分别为 [ESP32-S3 开发板](examples/esp32-s3-devkit/README.md)、[STM32G4 CAN 开发板](examples/stm32g4-can-devkit/README.md)、[USB PD 降压电源（5 V / 3 A）](examples/usb-pd-5v-supply/README.md)、[USB 转隔离式 RS-485 转换器](examples/isolated-rs485-adapter/README.md)、[H743 迷你飞控](examples/fc-h743-mini/README.md)及其配套的[四合一电调](examples/esc-4in1-20x20/README.md)。这些设计均由智能体根据书面需求完成，目前尚未打样。*

> [!WARNING]
> **在具备相应资质的工程师完成审查之前，请勿下单制板、通电或发货。** 即使通过了本工具的全部检查，电路板仍可能发生故障、过热、起火或造成人身伤害。
> 请对照数据手册核查原理图、PCB 布局布线和生产文件，再使用限流电源测试样板。
> 对于涉及市电、锂电池、医疗、汽车或其他安全关键应用的设计，请勿仅依赖本工具。
> 你需要对自己制作的产品负责。本软件[不提供任何担保](LICENSE)。

## 功能

使用 kicad-harness，智能体可以完成以下工作：

- 用 Python 绘制原理图、创建元件符号和封装
- 进行 PCB 布局和布线
- 对照数据手册中的图纸核查封装和 PCB 布局
- 导出并检查 Gerber 文件、钻孔文件、物料清单（BOM）和贴片坐标文件
- 预览并应用对现有项目的修改
- 在不修改设计的情况下审查电路板

设计一块新板分为六个阶段：确认设计依据、绘制原理图、准备封装、布局、布线和生成生产文件。`kh` 会在每个阶段执行检查。只有在检查通过或你明确批准豁免相关问题后，项目才能进入下一阶段。有些规则无法自动检查，例如封装是否与数据手册一致。对于这类规则，智能体必须记录核查过的内容。

[设计规则手册](docs/rulebook.md)共收录 34 条规则，其中 28 条可由 `kh check` 自动检查。

## 安装

请先安装 KiCad 11 和 Python 3.10（或更高版本）。最简单的方法是在电路板项目目录中启动智能体，然后输入：

```
请按照 https://github.com/xingruiy/kicad-harness 仓库中的 docs/install.md，为当前项目安装 kicad-harness。
```

也可以在电路板项目目录中运行以下命令，手动安装：

```sh
python3 -m venv .venv
. .venv/bin/activate
pip install git+https://github.com/xingruiy/kicad-harness
kh doctor                                     # 检查能否找到 KiCad 和其他工具
kh agent install claude --project . --hooks   # 使用 Codex 时，将 claude 换成 codex
```

有关可选工具以及 `kh` 如何查找 KiCad，请参阅[安装指南](docs/install.md)。

## 使用方法

在项目中与智能体开启新会话，直接说明你的需求。例如：

> 设计一块小型电源板，将 USB-C 充电器提供的 20 V 电压降至 5 V，通过螺钉式接线端子输出，额定输出电流为 3 A。

> 下单制板前，帮我审查一下这块板。不要做任何修改。

> 把 U3 换成有现货的器件，然后检查设计是否仍满足所有要求。

智能体会运行 `kh`，需要你做决定时会向你提问。你也可以直接运行 `kh` 或在 Python 中调用库，详见[手动使用指南](docs/cli.md)。

目前仅使用 Claude Opus 5.6 和 `gpt6.3-astra` 测试过 kicad-harness。

## 文档

- [安装指南](docs/install.md)
- [智能体入门指南](docs/agents.md)：配置 Claude Code 或 Codex，以及如何提出需求
- [工作原理](docs/how-it-works.md)：各设计阶段、所需的核查记录及问题豁免流程
- [项目结构](docs/projects.md)：项目文件说明，以及如何在现有项目中引入 kicad-harness
- [新建项目](docs/build.md)：用 `kh build` 从 Python 程序生成 KiCad 项目
- [修改项目](docs/edit.md)：使用 `kh edit` 和 `kh pcb sync`
- [设计规则手册](docs/rulebook.md)：按阶段图解 34 条规则
- [手动使用指南](docs/cli.md)：命令行工具和 Python 库
- [示例板](docs/boards.md)：图解六款示例设计
- [贡献指南](CONTRIBUTING.md)：如何修复 kicad-harness 本身的问题，以及哪些内容不应提交
- [开发指南](docs/development.md)：测试、持续集成和发布
- [工程审查](docs/engineering.md)：可行性评估、布局试验和样板验证记录
- [工程审查路线图](docs/engineering-roadmap.md)：跟踪验收测试和基准测试结果

另请参阅[更新日志](CHANGELOG.md)和[审查基准测试](BENCHMARK.md)。

## 参与贡献

如果你在设计电路板时发现 `kh`、设计规则或智能体技能有误，欢迎直接在本仓库修复，让其他用户也能受益。你的智能体可以代为修复并发起拉取请求（PR）。

- **保持通用性。** 修改应适用于所有 KiCad 11 项目，不能只适用于你的项目。
- **请勿提交敏感信息。** 本仓库完全公开，请勿提交设计文件、客户或产品名称、路径、日志或密钥。请用一个简短的虚构示例复现问题。
- **发布前先审阅。** 智能体应先向你展示拟推送或发布的全部内容，待你确认后再执行。

详见[贡献指南](CONTRIBUTING.md)。

## 许可证

[MIT](LICENSE)
