# STM32G4 CAN devkit

![The board](../../docs/images/stm32g4-can-devkit.jpg)

Designed by Claude Code with kicad-harness from [BRIEF.md](BRIEF.md): 65 x 35 mm, 4 layers, all
parts on top. No hand edits in KiCad, and nobody was asked anything on the way.

**It has not been built or measured.** Passing the gates means that the rules found nothing more to
object to. Have it reviewed before you order it.

## State
`kh review --through fab`: all six stages pass with no errors and nothing waived. Nine warnings are
left, so `--strict` fails; the reasons are below. Without the PDFs in `datasheets/`, `kh check` warns
that they are missing (P1): download them from the links below, with the part number in the file's
name. The review's evidence stays on the computer that made it, so it is copied here.

`fab/` has the Gerbers, BOM and placement file. The BOM orders by maker's part number. Solder `J2`,
`J3`, `J4` and `JP1` by hand, and buy a 2.54 mm shunt for `JP1`.

## CAN and BOOT0 share a pin
On the LQFP-48 the USB port takes PA11 and PA12, which leaves PB8 as the only CAN receive pin, and
PB8 is BOOT0. A CAN transceiver holds its RXD high when the bus is idle, in standby and in shutdown
too, so the MCU would start its bootloader at every reset. `U5` disconnects RXD while `PB7` is high
or not driven, and the same line puts the transceiver in standby.
- Firmware drives **PB7 low to use CAN**. At any reset PB7 lets go and BOOT0 falls low by itself.
- To start the bootloader hold BOOT0 and press RESET.

## Decisions the brief leaves open
- `D1` keeps 5 V on the header from feeding the USB host, so the header's 5 V pins are about 0.4 V
  below the USB voltage.
- The user LED is on PC13 and lights when the pin is low.
- VREF+ is tied to VDDA: leave the internal reference buffer off.
- The SWD header has no shroud: pin 1 is marked on the board.
- Vias under the MCU have 0.5 mm pads, not the preferred 0.6: a 0.2 mm track fits between them.

## Warnings left
- **R2, eight times**: CAN_TX, CAN_RX and CAN_STB, and the two crystal lines, run closer than three
  widths for 1 to 4 mm where they leave pins 0.5 mm apart. They spread as soon as there is room.
- **R4**: CAN_STB has three vias. It serves both sides of the transceiver, and is a slow line.

## Limits
- A USB 2.0 host port grants 0.5 A for the board and what hangs on its headers.
- The USB pair is about 92 ohm by formula. The house's calculator was not used.
- The crystal's drive level was not calculated: measure it, and raise `R5` if it is above 100 uW.
- `JP1` puts one 120 ohm resistor across the bus, not a split termination.
- `J4`'s 3D model is a plain block drawn from its drawing.
- The assembly house's rotation offsets were not checked: look at its preview.

## Evidence for the rules no checker can judge
- **S4**: Input 4.75-5.25 V, 0.3 A on 3.3 V. U2 TLV1117LV33: at most (5.25-3.3)x0.3 = 0.59 W, leaving out the drop of F1 and D1; 62.9 C/W (SBVS160 p.4) gives 37 C rise, 62 C junction at 25 C. Lowest input 4.75 - 0.3x0.29 (F1 R1max, Bel 0ZCJ p.1) - 0.45 (D1 VF max at 1 A, DS30217 p.2) = 4.21 V; dropout 0.8 V max at 1 A (p.5) leaves 0.1 V even there. F1: 0.75 A hold, 8 V; 86 % at 40 C (p.3) is 0.65 A. Load: the MCU, U4 60 mA at most and 130 mA with the bus shorted (SLLSFS8A p.5), LEDs 3 mA. BOOT0: on LQFP-48 PB8 is BOOT0 and also the only FDCAN1_RX pin that USB leaves free (DS12589 p.45, 59). U4 holds RXD high in standby and shutdown (SLLSFS8A p.20, 22), so U5 cuts it off: R8 pulls its OE up while PB7 is not driven, off in 5 ns (SCES223U p.6), and R7 pulls PB8 low; IOZ 10 uA x 10k = 0.1 V against VIL 0.99 V. SW2 through R6 1k gives 3.0 V against VIH 2.31 V, and a driving U5 sinks 3.3 mA of 24. Y1: 4x200x(2pi x 8 MHz)^2x(7+10 pF)^2 = 0.58 mA/V needed, 1.5 there (DS12589 p.100); 12 pF each with about 4 pF stray make CL 10 pF; drive level not calculated, R5 is there to lower it. R9 120 ohm 1/4 W: 3 V dominant is 75 mW. D4: 24 V standoff, 2.5 pF (SLVSH12 p.1). LEDs 1.3 and 1.5 mA; PC13 sinks 3 mA at most (DS12589 p.60).
- **F1**: kh fp compare images looked at, with the datasheet pages. Project footprints: J5 (Samtec print rev H: pads 2.79x0.74, 6.86 over all, pitch 1.27), J1 (GCT USB4105 p.1; ground pads 1.12 long for 1.15 +-0.05, for 0.2 mm to the locating holes), J4 (Same Sky p.2: 1.6 mm holes, pitch 5.08, wire side 5.35 from the pins). Stock ones: U1 (DS12589 p.172: 0.3 wide, pitch 0.5, 9.8 over all for 9.7), U4 (SLLSFS8A p.43: pads 1.95 long for 1.55), U5 (SCES223U p.27), D4 (SLVSH12 p.19), U3 (DS4260 p.13), U2 (SBVS160 p.23: pads wider, 1.5 for 0.95), Y1 (Abracon p.3: 1.8x1.2 at 4.0x2.4, the same; 1 and 3 the crystal, 2 and 4 ground), SW1/SW2 (Omron p.2: 4.2/2.6/1.7), F1 (Bel p.3: pads 1.25 for 1.0), D1 (DS30217 p.4), D2/D3 (Kingbright p.1, 1 = cathode). 0402 to 1206 chips: stock IPC footprints.
- **L1**: Outline 65x35 mm and H1-H4 (M2.5) 3 mm from the edges as BRIEF.md has them; J1 mid left edge at its drawing's PCB edge line, J4 mid right edge with its wire side flush, J2/J3 on the long edges 30.48 mm apart, all locked. U3 right behind J1 and D4 right behind J4, the lines run through the parts (DS4260 p.6, SLLSFS8A p.29). layout-compare images looked at for U4 (Figure 8-8: capacitor at VCC, pull-up on STB, ESD part at the connector) and U2 (SBVS160 p.15 Figure 8-4: C1 at IN, C2 at the tab). U1 turned so that USB faces J1 and CAN faces J4. Looked at the 3D render, top, bottom and from two corners: J4's openings face out. Enclosure: none (brief).
- **R2**: USB full speed: U1 to U3 9.0 mm each, U3 to J1 6.53/5.72 mm, all on F.Cu without vias; 0.25 mm lines 0.15 mm apart, 0.21 mm over solid ground on In1: about 92 ohm by the IPC-2141 formulas for a 90 ohm goal; not run through the house's calculator. No series resistors: the driver has them (DS12589 p.159). CAN: U4 to D4 2.98/3.12 mm, D4 to J4 10.06/9.58 mm on F.Cu without vias. The class is 120 ohm by the same formulas, but the ends set the lines 1.3 to 5 mm apart, so the 13 mm are nearer 135 ohm: 0.07 ns long against edges of 32 ns (SLLSFS8A). CANH reaches R9 by a 5 mm hop on B.Cu. Crystal: OSC_IN 4.64, OSC_OUT 5.07, XTAL 6.38 mm on F.Cu, no vias; on B.Cu, two planes below, tracks do pass under Y1. Decoupling, pad centre to pin centre: C4 2.0, C5 2.0, C6 1.9, C7 2.1, C9 1.9, C11 1.0, C15 2.2, C16 1.1 mm, each on one layer. CAN_TX 18.6 and CAN_RX 29.5 mm with 2 vias each.
- **M2**: Looked at both pictures made from the Gerbers: outline with 1 mm corners, mask open on every pad, no silkscreen on pads or via holes, pin names on the back next to their pins, pin 1 of J5 marked. Zip: 4 copper layers, 2 masks, 2 pastes, 2 silkscreens, outline, plated and unplated drills. BOM: 25 lines, 41 parts, each with a maker's number that its datasheet covers. J2, J3, J4 and JP1 are left out, to be soldered by hand. Not checked: the assembly house's own rotation offsets for each package (its preview shows them) and stock.

## Datasheets
| Ref | Part | Maker |
|---|---|---|
| U1 | [STM32G431CBT6](https://www.st.com/resource/en/datasheet/stm32g431cb.pdf) | STMicroelectronics |
| U2 | [TLV1117LV33DCYR](https://www.ti.com/lit/ds/symlink/tlv1117lv.pdf) | Texas Instruments |
| U3 | [USBLC6-2SC6](https://www.st.com/resource/en/datasheet/usblc6-2.pdf) | STMicroelectronics |
| U4 | [TCAN3414DR](https://www.ti.com/lit/ds/symlink/tcan3414.pdf) | Texas Instruments |
| U5 | [SN74LVC1G125DBVR](https://www.ti.com/lit/ds/symlink/sn74lvc1g125.pdf) | Texas Instruments |
| J1 | [USB4105-GF-A](https://gct.co/files/drawings/usb4105.pdf) | GCT |
| J2, J3, JP1 | [TSW-120-07-G-S, TSW-102-07-G-S](https://suddendocs.samtec.com/catalog_english/tsw_th.pdf) | Samtec |
| J4 | [TB007-508-03BE](https://www.sameskydevices.com/product/resource/tb007-508.pdf) | Same Sky |
| J5 | [FTSH-105-01-L-DV](https://suddendocs.samtec.com/catalog_english/ftsh_smt.pdf) | Samtec |
| Y1 | [ABM3B-8.000MHZ-10-1-U-T](https://abracon.com/Resonators/abm3b.pdf) | Abracon |
| D1 | [1N5819HW-7-F](https://www.diodes.com/assets/Datasheets/ds30217.pdf) | Diodes Incorporated |
| D2 | [APT1608CGCK](https://www.kingbrightusa.com/images/catalog/SPEC/APT1608CGCK.pdf) | Kingbright |
| D3 | [APT1608SURCK](https://www.kingbrightusa.com/images/catalog/SPEC/APT1608SURCK.pdf) | Kingbright |
| D4 | [ESD2CANFD24DBZR](https://www.ti.com/lit/ds/symlink/esd2canfd24.pdf) | Texas Instruments |
| F1 | [0ZCJ0075FF2E](https://www.belfuse.com/resources/datasheets/circuitprotection/ds-cp-0zcj-series.pdf) | Bel Fuse |
| FB1 | [MH1608-601Y](https://www.bourns.com/docs/product-datasheets/mh.pdf) | Bourns |
| SW1, SW2 | [B3U-1000P](https://omronfs.omron.com/en_US/ecb/products/pdf/en-b3u.pdf) | Omron |
| R1 to R9 | [CRCW0402 and CRCW1206 series](https://www.vishay.com/docs/20035/dcrcwe3.pdf) | Vishay |
| C1, C3 | [GRM21BR61E106KA73L](https://pim.murata.com/asset/pim4/ceramicCapacitorSMD/GRM21BR61E106KA73-01A-EN_PDF_CERAMICCAPACITORSMD) | Murata |
| C2 | [GRM21BR61C226ME44L](https://pim.murata.com/asset/pim4/ceramicCapacitorSMD/GRM21BR61C226ME44-01A-EN_PDF_CERAMICCAPACITORSMD) | Murata |
| C4 to C7, C9, C11, C14 to C16 | [GRM155R71C104KA88D](https://pim.murata.com/asset/pim4/ceramicCapacitorSMD/GRM155R71C104KA88-01A-EN_PDF_CERAMICCAPACITORSMD) | Murata |
| C8, C10 | [GRM155R61C105KA12D](https://pim.murata.com/asset/pim4/ceramicCapacitorSMD/GRM155R61C105KA12-01A-EN_PDF_CERAMICCAPACITORSMD) | Murata |
| C12, C13 | [GRM1555C1H120JA01D](https://pim.murata.com/asset/pim4/ceramicCapacitorSMD/GRM1555C1H120JA01-01A-EN_PDF_CERAMICCAPACITORSMD) | Murata |
