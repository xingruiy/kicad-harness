# USB PD to 5 V, 3 A supply

![The board](../../docs/images/usb-pd-5v-supply.jpg)

Designed by Claude Code with kicad-harness from [BRIEF.md](BRIEF.md): 50 x 30 mm, 2 layers, all
parts on top. No hand edits in KiCad, and nobody was asked anything on the way.

**It has not been built or measured.** Passing the gates means that the rules found nothing more to
object to. Have it reviewed before you order it, and read the limits below first: the temperature
has little margin.

## State
`kh review --through fab`: all six stages pass with no errors and nothing waived. Seven warnings are
left, so `--strict` fails; the reasons are below. Without the PDFs in `datasheets/`, `kh check` warns
that they are missing (P1): download them from the links below, with the part number in the file's
name. The review's evidence stays on the computer that made it, so it is copied here.

`fab/` has the Gerbers, BOM and placement file. The BOM orders by maker's part number. Solder `J2` by
hand.

## Decisions the brief leaves open
- **No fixed 1.5 A setting.** `U1` switches off at 110 % of the current it asked for. With 1.5 A set,
  a 9 V charger would trip it at 1.65 A, and full load takes 1.8 A there. `R5` therefore selects
  "Auto": it asks for what the charger offers.
- **Start-up.** The converter starts at 8.0 to 8.8 V, by the tolerance of `U2`. Once it runs it keeps
  going down to about 5.2 V, but on a 9 V charger `U1` disconnects at 7.2 V (80 %). So the output
  stays off below 8 V when the input rises, not when it falls.
- **5 V chargers.** `U1` accepts 5 V and connects it, so LED IN glows dimly, and the output stays off.
- LED "5V OK" is off while `U2` holds its RESET output low.
- `CC1` and `CC2` are crossed between `J1` and `U1` to keep the lines from crossing. Only the FLIP
  output would tell the difference, and it is not used.

## Warnings left
- **R4, four times**: the feedback, the gate and the two current sense lines run 15 to 19 mm on the
  bottom. The top is filled by the power path; TI's example takes the feedback the same way.
- **L4**: `C1` is 0.4 mm from `J1`. It is a large ceramic capacitor on the input, and plugging flexes
  the board there. Use a type with soft terminations if the board is plugged often.
- **R2**: `C9` has 3.7 mm of track to the VCC pin; `C8` has the place next to it.
- **R5**: a 5 mm2 strip of ground between `H1` and the board's corner hangs on a narrow neck. It
  carries no current.

## Limits
- **Heat**: about 1.2 W at 20 V and full load. `U2` is estimated at 90 to 95 C in 40 C still air, with
  100 C allowed. TI recommends four layers with 2 oz outside; the brief asks for two with 1 oz.
  Measure it with the thermal camera before you rely on 3 A.
- **Surges**: `D1` holds the input below the 31 V that `U1` survives only up to about 8 A of surge. At
  its full 16.9 A it reaches 35.5 V.
- **Gate drive**: the datasheet of `U1` doesn't say what voltage it gives `Q1`. Check it at 9 V and full
  load; `Q1` is specified from 4.5 V.
- Ripple, about 7 mV, and the drop to `J2`, about 4 mV, are calculated.
- `J2`'s 3D model is a plain block drawn from its drawing.
- The assembly house's rotation offsets were not checked: look at its preview.

## Evidence for the rules no checker can judge
- **S4**: Load 15 W; at 20 V in 92.5 % (SNVSBK9J p.32, Fig. 8-10) gives 16.2 W: 0.81 A at 20 V, 1.80 A at 9 V. R1 5 mohm at 2 A 20 mW of 1/4 W. ISEL: U1 trips at 110 % of the current it asked for (DS46108 p.10), so the 1.5 A setting would trip at 1.65 A on a 9 V charger; R5 100k is Auto (p.9). R4 39k is 20 V, and U1 steps down through the lower offers (p.8). CC1/CC2 are swapped on purpose: FLIP is not used. EN divider 102k/22.1k 0.1 %, ratio 5.615: starts at 8.00-8.84 V (VEN-H 1.425-1.575 V, SNVSBK9J p.8), stops at 5.1-5.3 V (VEN-L 0.90-0.94 V). U2 38 V abs max (p.6). VSEL, RT and SYNC on VCC: fixed 5 V, 400 kHz, forced PWM. Output 4.925-5.075 V (p.8), +-1.5 % of the 2 % allowed. L1 10 uH: ripple 0.94 A at 20 V, peak 3.47 A; Isat 7.6 A (Coilcraft p.1) above the highest current limit of 5.4 A; a short makes it hiccup (FB under 37-47 %, p.8). Output ripple about 7 mV calculated with derated capacitors. D1: 22 V standoff, breaks down at 24.4-26.9 V, 35.5 V at 16.9 A (Vishay p.2); U1 takes 31 V on VOUT and ISENP, 34 V on VCC (p.5), so it is held below 31 V only up to about 8 A of surge. Q1: 28 mohm at 4.5 V gate, 18 mW at 20 V and 0.09 W at 9 V; U1's gate voltage is not specified, only that it stays within 4 V above VCC (p.5). Heat: 1.2 W in the converter, about 0.95 W of it in U2; board about 77 C and U2 about 90-95 C at 40 C ambient, estimated for 1 oz copper: the limit is 100 C, so this has to be measured. LEDs: D2 1.8 mA, R10 32 mW at 20 V of 1/16 W; D3 2.9 mA, off when RESET pulls it down (150 ohm max, p.9, x 5 mA = 0.75 V).
- **F1**: kh fp compare images looked at, with the datasheet pages. Project footprints: U1 (DS46108 p.14: 0.4 pitch, pads 0.25 wide for 0.27, exposed pad 1.8x2.7), U2 (SNVSBK9J p.50: 0.65 pitch, exposed pad with mask opening 2.46x2.30; 3x4 thermal vias of 0.3 mm as p.39 asks; paste covers 53 % of the opening because the vias are open, TI p.51 prints all of it), J2 (Same Sky TB0014-508 p.2: 1.3 mm holes, pitch 5.08, back 3.5 and wire side 4.9 mm from the pins). Stock ones: J1 (GCT USB4125 p.1), L1 (Coilcraft p.4), D1 (Vishay p.3: pads larger than its smallest pattern; 1 = cathode, on VBUS), Q1 (Diodes DS37237: pads 1.95 long for 1.55), D2/D3 (Kingbright, 1 = cathode). 0402 to 1210 chips: stock IPC footprints.
- **L1**: Outline 50x30 mm and H1-H4 (M3) 3.5 mm from the edges as BRIEF.md has them; J1 mid left edge, J2 mid right edge with its wire side flush, all locked. Power runs left to right: J1, D1, R1, Q1, U2, L1, J2. layout-compare images looked at for U2 (SNVSBK9J p.40 Figure 8-31: C7 at VIN and PGND, C8 at CBOOT, C9 at VCC, FB back on the bottom layer from the output; C5/C6 sit behind C7, and C10-C12 beside L1, not beside U2) and U1 (DS46108 p.12: C2 and C3 at VCC and V5V, exposed pad on ground, sense lines from the pads of R1). Heat: 6x8 ground vias beside U2. Highest parts J2 10.1 mm and L1 6.1 mm (Coilcraft p.4), limit 12. Looked at the 3D render, top, bottom and from a corner: J2's openings face out. Enclosure: none (brief).
- **R2**: Input loop: C7 to U2 2.27 mm (VIN) and 2.25 mm (PGND), pad centre to pin centre, all on F.Cu; C5/C6 behind it. SW 13.9 mm2 and CBOOT 2.0 mm2, F.Cu only, no vias. C8 2.32 mm. C9 2.63 mm to VCC in a straight line, 3.7 mm of track, one layer. FB: 20.3 mm, 18.4 of it on B.Cu with 2 vias, from a net tie on the +5V copper between L1 and J2, away from SW, as Figure 8-31 does (SNVSBK9J p.40). Sense lines of R1: from their own net ties at its pads (DS46108 p.12), 18.1 and 21.4 mm, 0.25 mm wide, 2 vias each, side by side for most of the way. GATE 22.0 mm, 2 vias, a slow line. CC lines 11.3 and 12.9 mm on F.Cu, no vias; USB data is not connected. +5V from L1 to J2: 7.6 mm of pour at least 2.6 mm wide, about 4 mV at 3 A calculated. The four long B.Cu tracks cut the ground plane; it stays in one piece round them.
- **M2**: Looked at both pictures made from the Gerbers: outline with 1 mm corners, mask open on every pad, no silkscreen on pads, labels clear of via holes (the outlines of D1, D2 and D3 touch covered vias), J2 marked +5V and GND, the LEDs IN and 5V OK. Zip: 2 copper layers, 2 masks, 2 pastes, 2 silkscreens, outline, plated and unplated drills. kh pcb fab --verify: 14 of 14 files the same. BOM: 23 lines, 32 parts, each with a maker's number that its datasheet covers. J2 is left out, to be soldered by hand. Not checked: the assembly house's own rotation offsets for each package (its preview shows them) and stock.

## Datasheets
| Ref | Part | Maker |
|---|---|---|
| U1 | [AP33771CFBZ-13-FA02](https://www.diodes.com/assets/Datasheets/AP33771C.pdf) | Diodes Incorporated |
| U2 | [LM63635DQPWPRQ1](https://www.ti.com/lit/ds/symlink/lm63635-q1.pdf) | Texas Instruments |
| Q1 | [DMT6016LSS-13](https://www.diodes.com/assets/Datasheets/DMT6016LSS.pdf) | Diodes Incorporated |
| L1 | [XAL6060-103MEC](https://www.coilcraft.com/getmedia/ea51f14b-7f32-4dc6-8dfe-d4b70549040f/xal60xx.pdf) | Coilcraft |
| J1 | [USB4125-GF-A](https://gct.co/files/drawings/usb4125.pdf) | GCT |
| J2 | [TB0014-508-02BE](https://www.sameskydevices.com/product/resource/tb0014-508.pdf) | Same Sky |
| D1 | [SMBJ22A-E3/52](https://www.vishay.com/docs/88392/smbj.pdf) | Vishay |
| D2, D3 | [APT1608CGCK](https://www.kingbrightusa.com/images/catalog/SPEC/APT1608CGCK.pdf) | Kingbright |
| R1 | [WSL12065L000FEA](https://www.vishay.com/docs/30100/wsl.pdf) | Vishay |
| R2 to R7, R10, R11 | [CRCW0402 series](https://www.vishay.com/docs/20035/dcrcwe3.pdf) | Vishay |
| R8, R9 | [TNPW0402 series](https://www.vishay.com/docs/28758/tnpw_e3.pdf) | Vishay |
| C1, C5, C6 | [GRM32EC72A106KE05L](https://pim.murata.com/asset/pim4/ceramicCapacitorSMD/GRM32EC72A106KE05-01A-EN_PDF_CERAMICCAPACITORSMD) | Murata |
| C2 | [GRM21BC71H475KE11L](https://pim.murata.com/asset/pim4/ceramicCapacitorSMD/GRM21BC71H475KE11-01A-EN_PDF_CERAMICCAPACITORSMD) | Murata |
| C3, C9 | [GRM155R61C105KA12D](https://pim.murata.com/asset/pim4/ceramicCapacitorSMD/GRM155R61C105KA12-01A-EN_PDF_CERAMICCAPACITORSMD) | Murata |
| C4, C13 | [GRM155R71H104KE14D](https://pim.murata.com/asset/pim4/ceramicCapacitorSMD/GRM155R71H104KE14-01A-EN_PDF_CERAMICCAPACITORSMD) | Murata |
| C7, C8 | [GRM188R71H224KAC4D](https://pim.murata.com/asset/pim4/ceramicCapacitorSMD/GRM188R71H224KAC4-01A-EN_PDF_CERAMICCAPACITORSMD) | Murata |
| C10 to C12 | [GRM32ER71C226KEA8L](https://pim.murata.com/asset/pim4/ceramicCapacitorSMD/GRM32ER71C226KEA8-01A-EN_PDF_CERAMICCAPACITORSMD) | Murata |
