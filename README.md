# kicad-harness

English | [简体中文](README.zh-CN.md)

kicad-harness lets coding agents such as Claude Code and Codex design, change and review KiCad 11
boards. It is a Python library, a command-line tool called `kh`, and a set of design rules that the
agent's work is checked against.

![One board through the stages: schematic, footprints, placement, routing, manufacturing files, 3D](docs/images/stages.jpg)

*The [STM32G4 CAN devkit](examples/stm32g4-can-devkit/README.md) example, stage by stage.*

![The six example boards in 3D: ESP32-S3 devkit, STM32G4 CAN devkit, USB PD supply, isolated RS-485 adapter, H743 flight controller, 4-in-1 motor controller](docs/images/example-boards.jpg)

*The example boards, drawn to the same scale: an [ESP32-S3 devkit](examples/esp32-s3-devkit/README.md),
an [STM32G4 CAN devkit](examples/stm32g4-can-devkit/README.md), a
[USB PD to 5 V, 3 A supply](examples/usb-pd-5v-supply/README.md), a
[USB to isolated RS-485 adapter](examples/isolated-rs485-adapter/README.md), an
[H743 mini flight controller](examples/fc-h743-mini/README.md) and its
[4-in-1 motor controller](examples/esc-4in1-20x20/README.md). An agent designed them from written
briefs. None of them has been built.*

> [!WARNING]
> **Don't order, power or ship a board until a qualified engineer has reviewed it.** A board can pass
> every check here and still fail, overheat, catch fire or hurt someone. Compare the schematic, the
> layout and the manufacturing files with the datasheets, then test a prototype on a current-limited
> supply. Don't rely on this tool alone for mains voltage, lithium batteries, or medical, automotive
> or other safety-critical work. You are responsible for what you build, and the software comes
> [without any warranty](LICENSE).

## What it does

With kicad-harness, an agent can:

- draw schematics, symbols and footprints in Python
- place and route the board
- compare footprints and layouts with the drawings in the datasheets
- export Gerbers, drill files, the BOM and the placement file, and check them
- preview and apply changes to an existing project
- review a board without changing it

A new board goes through six stages: process, schematic, footprints, placement, routing and
manufacturing files. `kh` checks each stage and only opens the next one when the checks pass or you
have accepted what they found. Some rules can't be checked automatically, such as whether a footprint
matches its datasheet. For those, the agent has to write down what it looked at.

The [rulebook](docs/rulebook.md) holds 34 design rules, and `kh check` tests 28 of them.

## Installation

You need KiCad 11 and Python 3.10 or later. The easiest way is to open your agent in your board
project and ask:

```
Install https://github.com/xingruiy/kicad-harness for this project, following its docs/install.md
```

To install it yourself, run this in the board project:

```sh
python3 -m venv .venv
. .venv/bin/activate
pip install git+https://github.com/xingruiy/kicad-harness
kh doctor                                     # checks that KiCad and the other tools are found
kh agent install claude --project . --hooks   # for Codex: codex instead of claude
```

[docs/install.md](docs/install.md) covers the optional tools and how `kh` finds KiCad.

## Usage

Start a new agent session in the project and ask for what you want:

> Design a small supply that takes 20 V from a USB-C charger and gives 5 V at 3 A on a screw terminal.

> Review this board before I order it. Don't change anything.

> Swap U3 for a part that's in stock, and check that everything still holds.

The agent runs `kh` and asks you when it needs a decision. You can also run `kh` yourself or use the
library from Python; see [Using it by hand](docs/cli.md).

kicad-harness has been tested with Claude Opus 5.6 and `gpt6.3-astra`, and not with other models.

## Documentation

- [Installation](docs/install.md)
- [Start with your agent](docs/agents.md): Setting up Claude Code or Codex, and what to ask
- [How it works](docs/how-it-works.md): The stages, the evidence they need, and how to accept a finding
- [Projects](docs/projects.md): The files in a project, and adding kicad-harness to an existing one
- [New project](docs/build.md): Making a KiCad project from a Python program with `kh build`
- [Changing a project](docs/edit.md): `kh edit` and `kh pcb sync`
- [The rulebook](docs/rulebook.md): The 34 rules by stage, with pictures
- [Using it by hand](docs/cli.md): The commands and the library
- [Boards made with it](docs/boards.md): The six examples, in pictures
- [Contributing](CONTRIBUTING.md): Fixing kicad-harness itself, and what to keep out
- [Development](docs/development.md): Tests, CI and releases
- [Engineering review](docs/engineering.md) covers feasibility, layout trials and prototype evidence.
- [Engineering review roadmap](docs/engineering-roadmap.md) tracks acceptance tests and benchmark results.

See also the [changelog](CHANGELOG.md) and the [review benchmark](BENCHMARK.md).

## Contributing

Did `kh`, a rule or the skill get something wrong on your board? Please fix it here instead of working
around it, so that everyone gets the fix. Your agent can do the work and open the pull request.

- **Keep it generic.** A change has to be right for any KiCad 11 project, not only for yours.
- **Leave out everything private.** This repository is public: no design files, customer or product
  names, paths, logs or keys. Show the problem with a small made-up example.
- **Look before it is published.** The agent is told to show you all it would push or post, and to wait
  for your yes.

[CONTRIBUTING.md](CONTRIBUTING.md) has the details.

## License

[MIT](LICENSE)
