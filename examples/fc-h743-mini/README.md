# H743 mini flight controller

![The board, top and bottom](../../docs/images/fc-h743-mini.jpg)

Designed by Claude Code with kicad-harness from [BRIEF.md](BRIEF.md): 30 x 30 mm, 6 layers, parts on
both sides. No hand edits in KiCad. The user chose the size class, the battery, the firmware and the
sensors before the brief was written, and answered nothing after it.

**It has not been built, powered or flown.** Passing the gates means that the rules found nothing more
to object to. A fault in a flight controller drops an aircraft on somebody. Have the board reviewed
before you order it, and test it without propellers.

## State
`kh review --through fab`: all six stages pass with no errors and nothing waived. 37 warnings are left;
the reasons are below. Without the PDFs in `datasheets/`, `kh check` warns that they are missing (P1).

`fab/` has the Gerbers, BOM and placement file, with LCSC part numbers. **`U1` is left out**: no listing
was found there for its exact suffix. Order `LMR51625YFDDCR` elsewhere and solder it. The "X" versions
switch at 400 kHz and need another inductor.

## Connectors
Pin 1 is beside the short silkscreen line. **Check the ESC's pin order before you plug it in**: makers
differ, and battery voltage on the wrong pin destroys the MCU.

| | Pin 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8 |
|---|---|---|---|---|---|---|---|---|
| ESC, `J2` | battery | GND | current | telemetry | M1 | M2 | M3 | M4 |
| GPS, `J3` | 5 V | TX | RX | SCL | SDA | GND | | |
| RC TLM, `J4` | 5 V | receiver TX | receiver RX | telemetry TX | telemetry RX | GND | | |
| CAN, `J6` (bottom) | 5 V | CANH | CANL | GND | | | | |
| BUZ LED, `J7` (bottom) | 5 V | buzzer - | LED data | GND | | | | |

TX and RX are the MCU's: TX goes to the other side's RX.

## For the firmware
There is no ArduPilot board definition for it yet. A wrong one can make the aircraft uncontrollable.

| Function | Pins |
|---|---|
| Motors 1 to 4 | PA0, PA1, PA2, PA3 (TIM5 CH1 to 4) |
| IMU ICM-42688-P, SPI1 | SCK PA5, MISO PA6, MOSI PA7, CS PE9, INT1 PB0 |
| Flash W25Q128JV, SPI2 | SCK PB13, MISO PB14, MOSI PB15, CS PB12 |
| Barometer DPS368, I2C4, address 0x77 | SCL PD12, SDA PD13 |
| GPS, USART2 and I2C1 | TX PD5, RX PD6, SCL PB6, SDA PB7 |
| Receiver, UART7 | TX PE8, RX PE7 |
| Telemetry, USART3 | TX PB10, RX PB11 |
| ESC telemetry, UART8 | RX PE0 |
| CAN, FDCAN1 | RX PB8, TX PB9 |
| Battery, current | PC0 (11:1), PC1 (as the ESC sends it, 3.3 V at most) |
| USB, VBUS sense | PA11, PA12, PA9 (2:1) |
| Buzzer, LED strip | PB1 (TIM3 CH4), PA8 (TIM1 CH1) |
| Status LEDs, low is on | PC6, PC7 |
| Crystal | 16 MHz |

The IMU sits on the bottom, off centre. Find its rotation on the bench and set it before any flight.

For USB DFU bridge the two pads marked BOOT while the board gets power.

## Decisions the brief leaves open
- The outline grew from about 27 to 30 mm: the BGA, its crystal and the 5 V converter do not fit between
  the connectors of a smaller one.
- `D2` and `D3` let the 5 V rail take power from the converter or from USB. USB then runs the board
  and what is plugged into it, but not the ESC. The converter makes 5.19 V to make up for the diode;
  the rail is about 4.8 V.
- `L1` is 3.3 uH, not the 4.7 uH of TI's table: it saturates later in the same size, and its ripple is
  inside TI's range (SLUSF64B p.18).
- `U3` is a low-noise regulator for the IMU and the barometer alone.
- `R11` is the CAN termination, not fitted. Fit it if the board is at the end of the bus.
- The CAN transceiver is always on.
- `J1`'s footprint is KiCad's with four ground pads 0.02 mm shorter, to keep 0.2 mm from the peg holes.
- `ctx.exclude_erc()` accepts one ERC conflict: the MCU's two VCAP pins, which AN4938 ties together.

## Warnings left
- **S3, three times**: the VCAP exclusion, and the flash's WP and HOLD pins tied to 3.3 V, as only its
  one-bit SPI is used.
- **L3, L7**: the board is 30 mm wide, so not everything keeps 10 mm. The crystal is 5 mm from the
  converter and 0.6 mm from `D1` on the other side, with two ground planes between. The IMU is over
  11 mm from everything that switches. `J1` stands over the edge, and so outside its zone.
- **L4, thirteen times**: courtyards 0.1 to 0.5 mm apart, none overlapping. Rework needs hot air. `C1` and
  `C2` are 1206 parts near the ESC connector: don't flex the board when you plug it in.
- **L6, twice**: 43 parts on the bottom, one of them 1206. It costs a second assembly pass.
- **L8, twice**: no room for 77 reference names; they are on the fabrication layer. One pin-1 mark
  is clipped by a pad.
- **R2, three times**: `C10` is 2.4 mm from `U3`. Slow signals pass the crystal behind a ground plane.
  IMU_SCK runs beside IMU_MISO of the same bus for 1.2 mm.
- **R4**: six slow signals have three vias.
- **R5, twice**: narrow necks in the ground fill of In2, between signals. The planes are In1 and In4.
- **R6, four times**: 32 pieces of ground fill hang on one via or none, 24 tracks leave a pad at a
  corner, and `C10`'s two tracks differ in width.
- **R7**: a 0.4 mm stub of 3.3 V beside `C13`.

## Limits
- **5 V**: 1 A continuous, 1.5 A peak, for everything on `J3`, `J4`, `J6` and `J7` and the board itself. At
  1 A `D2` runs about 45 C above the air. No temperature was measured. A long LED strip needs its
  own supply.
- **Short circuits**: the converter may let 4.5 A through before it stops. `L1` holds 4.0 A. There is no
  fuse.
- **No reverse polarity protection.** `D1` conducts and burns.
- **ESD**: only the USB data lines are protected. The other connectors go straight to the MCU, and the
  LED data line has 3.3 V levels.
- **Current sense and motor lines** have no filter or series resistor.
- **The IMU's datasheet** used here is Revision 1.2; TDK lists 1.9. Compare the pins and the package
  before you order.
- **JST's land pattern** was not in the PDF used, so `J2` to `J7` rest on KiCad's footprints.
- **USB** has no controlled impedance: 8 mm at full speed.
- **The assembly house's rotation offsets** were not checked: look at its preview.

## Evidence for the rules no checker can judge
- **S4**: Battery 25.2 V max; D1 SMAJ26A stands off 26 V and clamps at 42.1 V (DS19005), U1 takes 60 V, 63 V absolute (SLUSF64B p.4), C1-C3 50 V, twice the battery. U1: VOUT 0.8 x (1 + 56/10.2) = 5.19 V, 5.33 V worst case, under the 5.5 V of U2 and U3; on-time 187 ns at 25.2 V, 70 ns needed (p.6); ripple 1.14 A in 3.3 uH, peak 2.07 A at 1.5 A and 3.07 A at 2.5 A, L1 saturates (-20 %) at 4.0 A, above the 3.7 A typical and below the 4.5 A maximum current limit (p.6): TI asks for more than the limit (p.18), so a shorted output may saturate it. D2 0.50 V max at 3 A, about 0.45 W at 1 A, 100 C/W (DS30891): +45 C; so +5V is rated 1 A continuous, 1.5 A peak. J2 pin 1 carries 0.9 A at 9.9 V and 1.5 A out, SH contacts 1 A (JST p.1). U2 at 0.4 A: 0.6 W x 100 C/W (TLV757P DRV) = +60 C. HSE: gm crit 4 x 70 ohm x (2 pi 16 MHz)^2 x (3 + 18 pF)^2 = 1.25 mA/V, limit 1.5 (DS12110 HSE table). VCAP 2 x 2.2 uF, VDDA and VDD33USB 1 uF + 100 nF (AN4938 2.2). Q1 under 50 mA of 210
- **F1**: kh fp compare images looked at for the three drawn here: U1 DDC0006A pads 1.1x0.6, 2.7 apart, pitch 0.95 (SLUSF64B p.32); L1 pads 1.5x2.4, 5.2 over all, 2.2 between (SRP4020TA p.1); U9 0.35 mm pads, rows 1.45 apart, pitch 0.65, numbered clockwise (DPS368 p.6, 40, 41). J1 is KiCad's GCT footprint with its four ground pads 0.02 mm shorter, dimensions as GCT's drawing. Stock ones against the makers' drawings: U7 0.400 mm pads (DS12110 Table 210); U8 pads over the leads of DS-000347 p.54-55; U6 pad 3.4x4.3 (Winbond 10.3); U3 span 3.6 for TI's 3.7 (LP5907 p.38); U2 toe 0.12 mm shorter than DRV0006A (TLV757P p.36); Y1 pads 1.4x1.2 for 1.3x1.05 (ABM8 p.2). Not compared: J2-J4, J6, J7, the JST PDF used has no land pattern; body width and pitch agree
- **L1**: Outline 30x30 mm, four M2 holes on a 20x20 mm pattern as BRIEF.md has them. Connectors at the edges and locked: USB top, ESC bottom, GPS left, receiver and telemetry right on the top side; CAN and buzzer/LED on the bottom side. Looked at the 3D renders of both sides: mating faces outward, nothing in front of them, no part under a screw head. D1 stands on the other side of the board right behind J2 pin 1. U1 as SLUSF64B Figure 8-9: C1 across VIN and GND on the same side, C4 between CB and SW, L1 at SW. IMU over 14 mm from L1. USB shell pegs clear of the parts below
- **R2**: kh pcb nets and the plots looked at. HSE_IN 3.3 mm, HSE_OUT 5.7 mm, top layer, no via; no other signal on the top under the crystal. On the bottom and at the edge of In2 the CAN lines, two motor lines and the battery sense branch pass it, each with a ground plane (In1, In4) between. SW is one pour on the top, no via, under L1's pad, C4 and U1 only. Hot loop C1-U1 on the top without a via. USB: connector to ESD part 2.3 and 2.4 mm, on to the MCU 2.7 and 5.0 mm, one via each, ground vias within 1 mm; 2.3 mm of skew is 15 ps, full speed has 83 ns bits, so no controlled impedance. SPI clocks 7.1 and 6.8 mm, one via each with a ground via
- **M2**: Looked at both pictures made from the Gerbers: outline with 2 mm corners, six copper layers, mask open on every pad, holes and USB slots where they belong, silkscreen USB, GPS, ESC, BAT, RC TLM, CAN, BUZ LED, BOOT and H743FC REV A off the pads. kh pcb fab --verify: 18 of 18 files the same. BOM: 75 parts placed, U1 left out on purpose (no listing found for this suffix), R11 not fitted. Not checked: the house's rotation offsets and stock

## Datasheets
| Ref | Part | Maker |
|---|---|---|
| U1 | [LMR51625YFDDCR](https://www.ti.com/lit/ds/symlink/lmr51625.pdf) | Texas Instruments |
| U2 | [TLV75733PDRVR](https://www.ti.com/lit/ds/symlink/tlv757p.pdf) | Texas Instruments |
| U3 | [LP5907MFX-3.3/NOPB](https://www.ti.com/lit/ds/symlink/lp5907.pdf) | Texas Instruments |
| U4 | [USBLC6-2SC6](https://www.st.com/resource/en/datasheet/usblc6-2.pdf) | STMicroelectronics |
| U5 | [TCAN334DCNR](https://www.ti.com/lit/ds/symlink/tcan334.pdf) | Texas Instruments |
| U6 | [W25Q128JVPIQ](https://www.winbond.com/resource-files/W25Q128JV%20RevI%2008232021%20Plus.pdf) | Winbond |
| U7 | [STM32H743VIH6](https://www.st.com/resource/en/datasheet/stm32h743vi.pdf), [AN4938](https://www.st.com/resource/en/application_note/an4938-getting-started-with-stm32h74xig-and-stm32h75xig-mcu-hardware-development-stmicroelectronics.pdf) | STMicroelectronics |
| U8 | ICM-42688-P: [Revision 1.2](https://www.lcsc.com/datasheet/C1850418.pdf), [current](https://product.tdk.com/system/files/dam/doc/product/sensor/mortion-inertial/imu/data_sheet/pb-000072-icm-42688-p.pdf) | TDK InvenSense |
| U9 | [DPS368XTSA1](https://www.lcsc.com/datasheet/C3232508.pdf) | Infineon |
| D1 | [SMAJ26A-13-F](https://www.diodes.com/datasheet/download/SMAJ26A.pdf) | Diodes Incorporated |
| D2, D3 | [B340A-13-F](https://www.diodes.com/datasheet/download/B340A.pdf) | Diodes Incorporated |
| Q1 | [2N7002-7-F](https://www.diodes.com/assets/Datasheets/ds11303.pdf) | Diodes Incorporated |
| L1 | [SRP4020TA-3R3M](https://www.bourns.com/docs/product-datasheets/srp4020ta.pdf) | Bourns |
| Y1 | [ABM8-16.000MHZ-B2-T](https://abracon.com/Resonators/ABM8.pdf) | Abracon |
| J1 | [USB4105-GF-A](https://gct.co/files/drawings/usb4105.pdf) | GCT |
| J2 to J7 | [SM08B, SM06B, SM04B-SRSS-TB](https://www.lcsc.com/datasheet/C160404.pdf) | JST |
