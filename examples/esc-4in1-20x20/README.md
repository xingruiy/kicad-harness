# 4-in-1 motor controller

![The board, top and bottom](../../docs/images/esc-4in1-20x20.jpg)

Designed by Claude Code with kicad-harness from [BRIEF.md](BRIEF.md): 46.4 x 46.4 mm with a 24 x 9.7 mm
tab for the battery, 6 layers, parts on both sides. No hand edits in KiCad, no questions asked.

**It has not been built, powered or flown.** Passing the gates means that the rules found nothing more
to object to. A fault here can start a fire or drop an aircraft on somebody. Have the board reviewed
before you order it. Start it on a supply with a current limit, without propellers.

## State
`kh review --through fab`: all six stages pass with no errors and nothing waived. 88 warnings are left;
the reasons are below. Without the PDFs in `datasheets/`, `kh check` warns that they are missing (P1).

`fab/` has the Gerbers, BOM and placement file, with LCSC part numbers. **`U102`, `U202`, `U302` and
`U402` are left out**: no listing was found there. Order `DRV8328CRUYR` elsewhere. It must be the C
version, the A and B have no regulator for the MCU. The 0.4 mm pitch pads are on the bottom.

## Ratings
Calculated, not measured:

| | |
|---|---|
| Battery | 3S to 6S, 9 to 25.2 V |
| Battery current, all motors | 45 A in strong propeller wash, 100 A for 5 s after 20 A or less |
| Phase current, each motor | 25 A |
| Copper loss, battery path | 2.3 W at 45 A, 11.2 W at 100 A |
| Hottest place | 87 °C at 45 A in air of 35 °C, 84 °C at the capacitors |

![Current density of each layer and the temperature at 45 A](../../docs/images/esc-4in1-20x20-power.jpg)

These come from `kh pcb power`, which solves the pours and vias as resistors and the board as a sheet
that gives its heat to the air. The limit is 85 °C at the 10 µF X5R capacitors. **The figures stand on a
guess**, that the air takes 40 W/(m² K) from each side:

| Heat to the air | Hottest place at 30 A | at 45 A | at 60 A |
|---|---|---|---|
| still air, 10 W/(m² K) | 154 °C | 217 °C | 302 °C |
| some air, 20 | 97 °C | 131 °C | 177 °C |
| strong wash, 40 | 68 °C | 87 °C | 114 °C |
| more than that, 60 | 58 °C | 72 °C | 92 °C |

A bench test without air has to stay well below 20 A. Measure the temperature beside `R1` and at `C304`
before you trust any of this in the air.

## Connections
**Solder a 470 µF, 35 V, low ESR capacitor across the battery pads.** `D1` alone does not hold spikes
below the 40 V that the bridges take. Better two of them in parallel: see the ripple current under Limits.

| `J2` pin | 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8 |
|---|---|---|---|---|---|---|---|---|
| | battery | GND | current | telemetry | M1 | M2 | M3 | M4 |

It is the order of `J2` on the H743 mini flight controller: use a cable that joins pin 1 to pin 1. Other
flight controllers differ, and battery voltage on the wrong pin destroys them.

Seen from above with the battery at the rear, M1 is rear right, M2 front right, M3 rear left and M4 front
left. The current output is 30 mV per ampere, from 0 V. It ends at about 100 A.

## For the firmware
There is none for this pin map yet. Each MCU is an STM32G071GBU6 on its internal oscillator, without a crystal.

| Function | Pins |
|---|---|
| High sides A, B, C | PA8, PA11 (PA9), PA12 (PA10): TIM1 CH1 to 3 |
| Low sides A, B, C | PA7, PB0, PB1: TIM1 CH1N to CH3N |
| Back-EMF A, B, C | PA2, PB3, PB7: COMP2 minus inputs, 11:1 |
| Virtual neutral | PA3: COMP2 plus input |
| Throttle signal | PB4: TIM3 CH1 |
| Telemetry | PB6: USART1 TX, shared by all four |
| Battery voltage | PA4: ADC IN4, 11:1 |
| Driver fault | PA6: TIM1 break input, low is a fault |
| Driver reset | PB5: high for 1.1 µs clears a fault, 20 µs or more turns the MCU off |
| SWD | PA13, PA14 on `TP101`, `TP102` and so on, 3.3 V on `TP103` |

- Set the telemetry pin to open drain with its pull-up. Two push-pull outputs would fight.
- The driver adds only 55 ns of dead time. Add more in TIM1.
- **PWM at 24 kHz.** 48 kHz only in six-step drive: with all phases switching, the gate resistors would
  take 82 mW and are rated 62.5 mW.

## Decisions the brief leaves open
- The bridges set the size: three 5 x 6 mm blocks and their wire pads per motor. The board is larger than
  the flight controller above it.
- The battery tab is there because 70 vias for the battery current found no room between the parts.
- Each driver makes the gate supply and 3.3 V for its own MCU from the battery. The channels share the
  battery, the telemetry wire and the battery voltage divider, nothing else.
- `CSD88584Q5DC` holds both transistors of a half bridge: twelve parts instead of 24.
- `R1` measures on the battery side, so that all grounds stay one plane.
- `U2` feeds the current amplifier alone. It works when no channel does.
- The low-side gates have no resistor, as TI advises for this bridge (SLPS598E p.15).
- The thermal vias of the bridges are moved up from TI's optional places: a capacitor stands below them.

## Warnings left
- **R2, 28 times**: the driver's sense line and the back-EMF tap share the phase nets and change layers; the
  switching current itself stays in a pour on the top. In four channels the second 3.3 V capacitor is
  behind a via, the first is not.
- **L4, L6, 42 times**: 0.1 to 0.5 mm between parts, 1206 capacitors near the holes and the connector, 1206 parts
  and 146 parts in all on the bottom. The bridges and the pours need the top. Don't flex the board.
- **L3**: the current amplifier is close to two channels. They are on the other side, behind the planes, and
  the output has a 1.6 kHz filter.
- **L8, five times**: no room for 177 reference names; they are on the fabrication layer. Four pin-1 marks are
  clipped by a pad.
- **R4, R5, R6, 8 times**: telemetry and motor signals with more than two vias, small ground pieces on one via, no
  stitching along the motor pads, one neck in the ground planes at a corner, tracks that leave a pad at
  a corner.
- **R3, 3 times**: vias above the 1.7 A that a 0.3 mm one is held to: 8.2 A beside `R1` and 4.2 A under the
  battery pad in the 100 A burst, 4.7 A beside `Q403` with a motor stalled at 25 A. The planes at both ends cool
  them: at 8 A the middle of the barrel is some 3 K warmer than its ends. The board's own heat is the limit.
- **S2**: a ground symbol's name touches a part.

## Limits
- **No overcurrent protection.** The C version of the driver has no adjustable limit. A shorted motor wire
  destroys a bridge unless the firmware or the battery stops it.
- **A stalled motor** was calculated at 25 A. Without a current limit it draws what the battery and the winding allow.
- **The external capacitor works hard.** With one motor at 25 A and half throttle some 10 A of ripple run through
  it, with four at 15 A up to 24 A if their PWM is in step. That is a lot for one 470 µF part: check its rating.
  Without it the supply would swing by 3 V and more at each PWM cycle.
- **Spikes are estimated, not simulated.** Cutting 100 A lifts 25.2 V by 2 to 4 V with the capacitor and by 7 to
  13 V without it, for 0.3 to 1 µH of battery leads. The switch nodes overshoot by some 1 to 8 V, for 1 to
  3 nH of loop and 25 A in 10 to 20 ns. Together these can come close to the bridges' 40 V on a full 6S battery.
- **No fuse and no reverse polarity protection.** Reversed battery wires burn the board.
- **`R103` to `R403`** take a 63 W pulse for about 0.1 ms when the battery is plugged in. No pulse rating was found
  for the part. Use an anti-surge type.
- **Current per motor is not measured**, only the sum.
- **The gate tracks are up to 21 mm long.** Look at the gates and the phases with an oscilloscope
  before you go above 12 V.
- **JST's land pattern** was not in the PDF used, so `J2` rests on KiCad's footprint.
- **The assembly house's rotation offsets** were not checked: look at its preview.

## Evidence for the rules no checker can judge
- **S4**: Battery 25.2 V at most: bridges take 36 V, 40 V absolute (SLPS598E p.3), driver 60 V (SLVSFF3C p.7). D1 stands off 26 V and clamps at 42.1 V, 9.5 A (DS19005): above the bridges' 40 V, so the external 470 uF capacitor is what limits spikes. R1 0.3 mOhm: 0.6 W at 45 A, 3.0 W at 100 A, rated 6 W (Bourns p.1). U1: 100 A gives 3.0 V, its supply less 0.15 V is 3.15 V (SBOS470B p.6). U2: 5.6 V left at 9 V in with 7.25 mA through R5; 0.13 W at 25.2 V, 30 V input limit. Each driver: gate current 2 x 230 nC x 48 kHz = 22 mA of 30 mA; about 0.75 W, 28 C rise at 37 C/W (p.7, p.36); regulator 80 mA for an MCU at 7.7 mA (DS12232). Boot capacitors 1 uF, near 0.4 uF at 12 V: 0.6 V droop. Gate resistors 4.7 Ohm: 27 mW in six-step at 48 kHz, 82 mW with all phases switching, rated 62.5 mW: 24 kHz then. Back-EMF 11:1: 36 V gives 3.27 V, 24 mW in 22 k. Not covered: R103 to R403 see a 63 W, 0.1 ms pulse when the battery is plugged in, no pulse rating on file
- **F1**: kh fp compare looked at: DMM0022A 22 pads 0.7 x 0.25 at 4.7, pitch 0.5, four 0.43 x 0.375, pad 27 3.3 x 5.4 as SLPS598E p.25; its 12 vias of 0.3 mm are moved up from TI's optional places, clear of the capacitor below. RUY0028A 28 pads 0.6 x 0.2 at 3.8, pitch 0.4, EP 2.6 with 5 vias as SLVSFF3C p.56. UFQFPN28 0.55 x 0.3, corners 0.5 with 0.21 gaps, 4.30 over all as DS12232 p.116 Figure 38. CSS2H-2512 1.8 x 3.4 with 3.4 between as the Bourns sheet p.2. Board copies match pad for pad. The JST SH footprint is KiCad's: the JST sheet has no land pattern to compare
- **L1**: Outline 46.4 mm square with a 24 x 9.7 mm battery tab, four M2 holes on 20 x 20 mm in the middle of the square. Top and bottom renders looked at: motor pads along both sides, battery pads on the tab, connector at the front edge with its mating face out and nothing before it, no part under a screw head. Bridges as SLPS598E p.16: switch pins to the motor pads, 10 nF across VIN and PGND at each block on top, 10 uF right below. Shunt right above the battery pad. The four channels are one layout, moved or turned by 180 degrees
- **R2**: kh pcb nets and the plots looked at. Phases are pours on the top, bridge to motor pad, 0.1 W at 25 A. High-side gates 17.9 to 20.5 mm, two vias, on In3 between the VBAT and ground planes; low-side gates 9.5 to 12.9 mm; 0.2 mm wide for 1 A peaks. The thin tracks on the phase nets are the driver's sense lines and the back-EMF taps. Boot, charge pump and supply capacitors reached on the bottom without a via. Shunt sensed from the inner edges of its pads. kh pcb power, five load cases: battery path 55 mV and 2.3 W at 45 A, 122 mV and 11.2 W at 100 A; busiest 0.3 mm via 3.7 A at 45 A, 8.2 A at 100 A, 4.7 A beside Q403 with a motor stalled at 25 A; the board reaches 87 C at 45 A in air of 35 C at an assumed 40 W/(m2 K) per side
- **M2**: Both pictures from the Gerbers looked at: outline with the tab, six layers, mask open on all pads, holes, silkscreen M1 to M4, FC, BAT+, BAT-, VBAT, GND, ESC4IN1 REV A clear of pads. kh pcb fab --verify: 18 of 18 files the same. BOM: 173 parts placed; U102, U202, U302 and U402 left out on purpose, no LCSC listing found. Not checked: the house's rotation offsets and stock

## Datasheets
| Ref | Part | Maker |
|---|---|---|
| Q101 to Q103 and so on | [CSD88584Q5DC](https://www.ti.com/lit/ds/symlink/csd88584q5dc.pdf) | Texas Instruments |
| U102 to U402 | [DRV8328CRUYR](https://www.ti.com/lit/ds/symlink/drv8328.pdf) | Texas Instruments |
| U101 to U401 | [STM32G071GBU6](https://www.st.com/resource/en/datasheet/stm32g071gb.pdf) | STMicroelectronics |
| U1 | [INA293A3IDBVT](https://www.ti.com/lit/ds/symlink/ina293.pdf) | Texas Instruments |
| U2 | [TLV76033DBZR](https://www.ti.com/lit/ds/symlink/tlv760.pdf) | Texas Instruments |
| R1 | [CSS2H-2512R-L300F](https://www.bourns.com/docs/product-datasheets/css2h-2512.pdf) | Bourns |
| D1 | [SMAJ26A-13-F](https://www.diodes.com/datasheet/download/SMAJ26A.pdf) | Diodes Incorporated |
| Q104 and so on | [2N7002-7-F](https://www.diodes.com/assets/Datasheets/ds11303.pdf) | Diodes Incorporated |
| J2 | [SM08B-SRSS-TB](https://www.lcsc.com/datasheet/C160404.pdf) | JST |
