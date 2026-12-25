# Brief: 4-in-1 motor controller

Four brushless motor controllers on one board (a 4-in-1 ESC) for a small quadcopter, designed from
scratch to go with the [H743 mini flight controller](../fc-h743-mini/README.md).

## Requirements
- Fits a 20 x 20 mm stack: M2 holes. Uses KiCad's stock mounting hole parts.
- 3S to 6S LiPo, up to 25.2 V plus transients.
- Four identical channels. One that fails must not take the supply of the others with it.
- Plugs into `J2` of the flight controller with a straight 8-pin JST SH cable: battery, ground, current,
  telemetry, motors 1 to 4.
- Measures the battery current for the flight controller.
- Each MCU can be programmed by SWD.

## Decisions
- One sheet for a channel, used four times, and one layout, copied four times.
- Half bridges in one package, for a short switching loop and fewer parts.
- 6 layers, 2 oz outside and 1 oz inside, parts on both sides.
- No 5 V output: the flight controller has its own converter.
- JLCPCB's limits, no filled vias.

Open questions are the agent's to settle, with the reason in the README.
