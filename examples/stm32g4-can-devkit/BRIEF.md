# STM32G4 CAN devkit: brief

A development board round a bare STM32G431 for USB and CAN FD experiments.

## What it does
- STM32G431CBT6 in LQFP-48 with an 8 MHz crystal, its supply filtering as ST's AN5093 shows.
- USB-C receptacle for 5 V and for the MCU's full-speed USB device port.
- CAN FD transceiver for 3.3 V logic, a 3-way screw terminal, a 120 ohm termination that a jumper
  connects.
- 10-pin 1.27 mm Cortex SWD header. BOOT0 and RESET buttons, a power LED and a user LED.
- Two 2.54 mm headers with every free IO, 3.3 V, 5 V and ground.

## Electrical
- Input 4.75 to 5.25 V. Load on 3.3 V: 0.3 A in all.
- A resettable fuse behind the connector, ESD protection on USB and on CAN.
- USB 90 ohm differential, CAN 120 ohm. CAN FD up to 5 Mbit/s.

## Mechanical
- 65 x 35 mm, four M2.5 holes 3 mm from the edges. USB-C on the left edge, CAN on the right one.
- All parts on top.

## Making it
- 4 layers, 1.6 mm, 1 oz outer and 0.5 oz inner copper, JLC04161H-7628 stack-up: signals, ground,
  3.3 V, signals.
- Limits: JLCPCB's. Prefer 0.2 mm tracks and 0.3 / 0.6 mm vias.
- Assembled by a house that buys by manufacturer part number. Headers are soldered by hand.
- Bench: ST-LINK/V3 with the 10-pin cable, multimeter, oscilloscope. No enclosure.
