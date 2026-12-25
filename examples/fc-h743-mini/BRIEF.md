# Brief: H743 mini flight controller

A flight controller for a small quadcopter that runs ArduPilot, designed from scratch.

## Requirements
- Fits a 20 x 20 mm stack: M2 holes, outline 30 x 30 mm. Uses KiCad's stock mounting hole parts.
- 3S to 6S LiPo, up to 25.2 V plus transients. Its own 5 V and 3.3 V. USB must not power the battery side.
- STM32H743 with ArduPilot in mind. Not PX4, which expects an SD card.
- One IMU on SPI with a quiet supply of its own, one barometer, 16 MB of flash for logs.
- USB-C; an 8-pin connector to a 4-in-1 ESC; GPS with I2C compass; receiver; telemetry radio; CAN;
  buzzer and LED strip. JST SH, except USB.

## Decisions
- ESC connector, pin 1 to 8: battery, ground, current, telemetry, motors 1 to 4.
- Receiver and telemetry share one 6-pin connector.
- MCU in the 8 x 8 mm BGA: the 100-pin LQFP does not fit between the holes.
- 6 layers, parts on both sides. Connectors may go on the bottom.
- 5 V: 1 A continuous, 1.5 A peak, for the board and what is plugged into it.
- JLCPCB's limits, no controlled impedance, no filled vias.

Open questions are the agent's to settle, with the reason in the README.
