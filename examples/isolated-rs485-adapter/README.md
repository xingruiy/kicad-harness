# USB to isolated RS-485 adapter

![The board](../../docs/images/isolated-rs485-adapter.jpg)

Designed by Claude Code with kicad-harness from [BRIEF.md](BRIEF.md): 70 x 30 mm, 2 layers, all
parts on top. No hand edits in KiCad, and nobody was asked anything on the way. The brief is Claude's
too: it was asked for a fourth example and chose the board.

**It has not been built or measured.** Passing the gates means that the rules found nothing more to
object to. Have it reviewed before you order it.

**The isolation is not certified, and the board is not for mains.** It is for ground differences
between extra-low-voltage equipment. No rule of the harness measures an isolation gap; how it was
measured here is below.

## State
`kh review --through fab`: all six stages pass with no errors and nothing waived. Nine warnings are
left, so `--strict` fails; the reasons are below. Without the PDFs in `datasheets/`, `kh check` warns
that they are missing (P1): download them from the links below, with the part number in the file's
name. The review's evidence stays on the computer that made it, so it is copied here.

`fab/` has the Gerbers, BOM and placement file. The BOM orders by maker's part number. Solder `J2` and
`JP1` by hand, and buy a 2.54 mm shunt for `JP1`.

## The isolation gap
- 8.1 mm between the copper of the two sides, on both layers laid over each other. TI's land pattern
  for `U5` leaves 7.6 mm, less than the package's own 8 mm, so its pads are 0.45 mm shorter here.
- Metal standoffs on a metal plate could bridge the gap from hole to hole. The copper keeps 3.2 mm from
  the hole centres, clear of an M2.5 washer. Still, use nylon screws on one side at least.
- The two dashed lines on the board mark the band to keep clean.

## Who switches the bus driver on
`U2` drives its RS485 pin by itself with the operating system's CDC-ACM driver. Three things in its
datasheet would have broken a direct connection to the transceiver:
- The pin is an open drain by default, so it needs the pull-up `R4`. But until the computer has set
  `U2` up it is an input, and with the pull-up alone the adapter would hold the bus from the moment it
  is plugged in. `U3` passes it on only while RTS# is low, which `U2` sets up in the same step.
- The driver turns RTS/CTS flow control on: with CTS# open nothing would ever be sent. `R3` ties it low.
- `R4` makes a slow edge. `U3` has Schmitt-trigger inputs for that; an ordinary gate is not specified
  for it.

## Decisions the brief leaves open
- `U4` switches the isolator's supply off in suspend and limits the inrush when it comes back.
- The datasheet says in two places that STAT2 is low in suspend, and in one table that it is high. If
  the bus side stays off (`D3` dark while the computer is awake), move the resistor from `R8` to
  `R9`.
- `D1` and `D2` are InGaN types fed from the switched 5 V: the datasheet doesn't say at which level TXT
  and RXT idle, and this way they are dark in suspend at either.
- The adapter doesn't hear what it sends: the receiver is off while the driver is on.
- No bias resistors: the receiver reads an open, shorted or idle bus as idle by itself.
- Makers disagree about which line is A. Here A is the non-inverting one, high when idle. If nothing
  is received, swap the two wires.

## Warnings left
- **L3, twice**: `J1` and `J2` stand over the board's edge, and so outside their zones.
- **R1, twice**: three grounds, and a ground plane over 82 % of the board. That is the isolation gap and
  the area TI asks to keep free round the converter's output.
- **R2, twice**: `C12` and `C13` have no ground via. They close their loop on the top; TI wants no plane
  there.
- **R4, twice**: 3.3 V has four vias, and one of its two jumpers bends round `U2`'s thermal pad. It
  carries about 10 mA.
- **R5**: the VBUS link under `J1` cuts a strip off the ground plane at the board's edge. No signal
  crosses it.

## Limits
- **USB current**: `U2` tells the computer that it takes 100 mA. While it sends into a fully loaded bus
  the adapter takes about 160 mA. Ports rarely mind; a strict one may. The figure can be changed once
  in `U2`'s one-time memory.
- **Suspend**: 2.3 mA by the datasheets' maxima, 2.5 mA allowed. Measure it.
- **Surges**: `D4` clamps at up to 26 V, `U5`'s bus pins take 15 V. It is there for ESD and small surges,
  not for lightning on long lines.
- **500 kbit/s** is the most `U5` does. There the first start bit may be an eighth shorter.
- **Emissions**: the layout follows TI's figure, but nothing was measured.
- **Windows** before 10 needs a driver file for CDC-ACM. MaxLinear's own driver sets the pins its own
  way and was not looked at.
- The USB lines have no controlled impedance: 17 mm at full speed on two layers.
- `J2`'s 3D model is a plain block drawn from its drawing.
- The assembly house's rotation offsets were not checked: look at its preview.

## Evidence for the rules no checker can judge
- **S4**: Load on VBUS while sending into 54 ohm at 500 kbit/s: U5 122 mA (SLLSF86D p.13) and 7.2 mA on its logic side (p.14), U2 23 mA (271DSR00 p.2), LEDs 5 mA: about 160 mA; listening about 60 mA. F1 holds 0.5 A and drops 0.11 V at R1max 0.7 ohm (Bel 0ZCJ p.1): from 4.75 V, U2 still gets 4.64 V of the 4.4 it needs (p.2) and U5 4.6 V of 4.5. Suspend, all maxima: U2 1.35 mA (p.2), U5 0.55 mA with EN low (SLLSF86D p.13), R4 0.33 mA, R5 0.07 mA, U3 and U4 0.02 mA: 2.3 mA of the 2.5 allowed; the pull-up inside U2 at CTS# is not specified and not in it. Plug-in: 5.7 uF on VBUS and 5 uF behind U2's regulator take 47 uC, 10 uF at 5 V would be 50; U4 brings C7 to C9 up in 2.5 ms (SLVSD76C p.6), 17 mA. C1 is a tantalum as U2 asks (p.4), 5 ohm. Direction: U2's RS485 pin is an open drain by default (p.29) and an input with a pull-up until the CDC-ACM driver sets it up together with RTS# (p.8). U3: C = RTS#, B = RS485, A = ground, so DE follows RS485 only while RTS# is low (SCES416O p.10). R4 with about 11 pF rises in 0.1 us, too slow for a plain CMOS input; U3 has Schmitt inputs (p.5). U5 switches on in 600 ns at most and passes data in 450 to 610 ns (SLLSF86D p.16), so the first start bit loses 0.25 us of 2 us at 500 kbit/s at most. CTS# through 1k to ground, as the driver turns flow control on (271DSR00 p.8). STAT2 low in suspend: p.4 and p.49; the register table on p.38 says high, hence R9. D1/D2: about 1 mA, dark when TXT/RXT is high (5.25 - 3.0 V is under their 2.7 V or so at low current; 3.3 V at 20 mA, DSAM6351 p.2) and when +5V_SW is off. MODE on GND2 gives 3.3 V (SLLSF86D p.33); the driver makes 1.5 V at 54 ohm (p.11). Open, shorted and idle bus read high without bias resistors (p.34). R6 0.09 W of 1/4 W. D4 stands off -7/+12 V, clamps at 14 and 26 V at 17 A (Bourns p.1); U5's bus pins take -12 to +15 V (p.6), so a full surge is not covered. U5 about 0.6 W x 68.5 C/W = 41 C rise (p.8).
- **F1**: kh fp compare images looked at for the two footprints drawn here. U2 (271DSR00 p.61): pads 0.85x0.30, 5.40 over all, pitch 0.5, exposed pad 3.1, the same; 5 vias of 0.3 mm, paste 47 % in four windows kept off them, the drawing has 54 %. U5 (SLLSF86D p.51-52): pitch 1.27 and pad width 0.6 the same; pads 1.65 long at 9.75 instead of TI's 2.1 at 9.7, which leaves 8.1 mm between the rows and not 7.6. The foot is 0.65 to 0.95 long, its tips 9.97 to 10.63 apart: the pad reaches 0.4 to 0.7 mm past the toe, and 0.3 mm behind the heel nominally, nothing at the worst corner of the tolerances. J1 and J2 are the STM32 example's, compared there with GCT's and Same Sky's drawings. Stock ones by their numbers: U1, U3, U4 SOT-23-6 (SLVSD76C p.28: pads 1.1 long at 2.6; stock 1.325 at 2.275, 3.6 over all for 3.7), D4 SOT-23 (Bourns p.2: 0.85 long at 2.0; stock 1.475 at 1.875), C1 (Vishay p.2: 3.2 long, terminals 1.2 wide and 0.8 long; pads 1.39 wide, 4.1 over all), F1 (pads 1.25 at 2.8), D1 to D3 (1 = cathode). 0402 to 1206 chips and ferrites: stock IPC footprints.
- **L1**: Outline 70x30 mm and H1-H4 (M2.5) 3 mm from the edges as BRIEF.md has them; J1 mid left edge at its drawing's PCB edge line, J2 mid right edge with its wire side flush, all locked. layout-compare image looked at for U5 (SLLSF86D p.41 Figure 9-7): 10 nF 0.91 mm from pins 9/10 and 12/11 (under 1 asked), C10 1.26 and C14 0.91 mm (under 2), then 1 uF, 10 uF and the ferrites in the figure's order, FB1 and FB2 at the end of the keep-out; there is no FB in the input ground. Flow left to right: J1, U1, U2, U3, U5, D4, J2. The 8 mm band holds nothing but U5's body, both sides of it are marked on the silkscreen. Hot: U5 only. Highest parts: J2 and U5 (3.55 mm). Looked at the 3D render, top and bottom: J1's and J2's openings face out. Enclosure: none (brief).
- **R2**: Isolation, measured on the copper of the finished board, both layers laid over each other: 8.10 mm between any copper of the USB side and any of the bus side, at the pads of U5; no net on the wrong side. Copper keeps 3.2 mm from the centres of the screw holes; an M2.5 washer reaches 3.0. Converter output (SLLSF86D p.41): on VISO_OUT and GND2 all parts on F.Cu, 0.5 mm wide, 8.2 mm, no vias but MODE's; the nearest other copper to pins 11 and 12 is U5's own pin 14 at 1.9 mm, the ground pour stays 2.8 mm away and the plane under the converter's parts is left out, where TI asks for 4 mm; its own figure has GISOIN and its via as close. C7 and C11 join their pins by 0.91 mm of 0.5 mm track. USB, full speed, 12 Mbit/s: J1 to U1 5.3 and 6.4 mm, U1 to U2 6.3 (D-) and 10.9 mm (D+), all on F.Cu without vias, over unbroken ground. The lines swap at U1: D- runs through the part (DS4260 p.6), D+ between its pad rows. 0.25 mm lines on a 2-layer board are far above 90 ohm; at 17 mm against edges of 4 ns or more that does not matter. BUS_A 31 and BUS_B 33 mm with 2 vias each, for the A-Y link and for R6.
- **M2**: Looked at both pictures made from the Gerbers: outline with 1 mm corners, mask open on every pad, the band between the sides without copper on both layers, no silkscreen on pads, the terminal marked A, B and GND, LEDs TX, RX and BUS PWR. Zip: 2 copper layers, 2 masks, 2 pastes, 2 silkscreens, outline, plated and unplated drills. kh pcb fab --verify: 14 of 14 files the same. BOM: 26 lines, 41 parts, each with a maker's number that its datasheet covers. R9 is not fitted. J2 and JP1 are left out, to be soldered by hand. Not checked: the assembly house's own rotation offsets for each package (its preview shows them) and stock.

## Datasheets
| Ref | Part | Maker |
|---|---|---|
| U1 | [USBLC6-2SC6](https://www.st.com/resource/en/datasheet/usblc6-2.pdf) | STMicroelectronics |
| U2 | [XR21B1420IL28TR-F](https://www.maxlinear.com/ds/xr21b1420.pdf) | MaxLinear |
| U3 | [SN74LVC1G97DBVR](https://www.ti.com/lit/ds/symlink/sn74lvc1g97.pdf) | Texas Instruments |
| U4 | [TPS22918DBVR](https://www.ti.com/lit/ds/symlink/tps22918.pdf) | Texas Instruments |
| U5 | [ISOW1412DFMR](https://www.ti.com/lit/ds/symlink/isow1412.pdf) | Texas Instruments |
| J1 | [USB4105-GF-A](https://gct.co/files/drawings/usb4105.pdf) | GCT |
| J2 | [TB007-508-03BE](https://www.sameskydevices.com/product/resource/tb007-508.pdf) | Same Sky |
| JP1 | [TSW-102-07-G-S](https://suddendocs.samtec.com/catalog_english/tsw_th.pdf) | Samtec |
| D1, D2 | [APT1608ZGCK](https://www.kingbrightusa.com/images/catalog/SPEC/APT1608ZGCK.pdf) | Kingbright |
| D3 | [APT1608CGCK](https://www.kingbrightusa.com/images/catalog/SPEC/APT1608CGCK.pdf) | Kingbright |
| D4 | [CDSOT23-SM712](https://www.bourns.com/docs/product-datasheets/cdsot23-sm712.pdf) | Bourns |
| F1 | [0ZCJ0050FF2G](https://www.belfuse.com/resources/datasheets/circuitprotection/ds-cp-0zcj-series.pdf) | Bel Fuse |
| FB1 to FB3 | [BLM15EX331SN1D](https://www.murata.com/en-us/products/productdetail?partno=BLM15EX331SN1%23) (specification JENF243A) | Murata |
| R1 to R13 | [CRCW0402 and CRCW1206 series](https://www.vishay.com/docs/20035/dcrcwe3.pdf) | Vishay |
| C1 | [293D475X9016A2TE3](https://www.vishay.com/docs/40002/293d.pdf) | Vishay |
| C2 | [GRM188R61E475KE11D](https://pim.murata.com/asset/pim4/ceramicCapacitorSMD/GRM188R61E475KE11-01A-EN_PDF_CERAMICCAPACITORSMD) | Murata |
| C3, C4, C10, C14 | [GRM155R71C104KA88D](https://pim.murata.com/asset/pim4/ceramicCapacitorSMD/GRM155R71C104KA88-01A-EN_PDF_CERAMICCAPACITORSMD) | Murata |
| C5, C8, C12 | [GRM155R61C105KA12D](https://pim.murata.com/asset/pim4/ceramicCapacitorSMD/GRM155R61C105KA12-01A-EN_PDF_CERAMICCAPACITORSMD) | Murata |
| C6 | [GRM155R71H102KA01D](https://pim.murata.com/asset/pim4/ceramicCapacitorSMD/GRM155R71H102KA01-01A-EN_PDF_CERAMICCAPACITORSMD) | Murata |
| C7, C11 | [GRM155R71H103KA88D](https://pim.murata.com/asset/pim4/ceramicCapacitorSMD/GRM155R71H103KA88-01A-EN_PDF_CERAMICCAPACITORSMD) | Murata |
| C9, C13, C15 | [GRM21BR61E106KA73L](https://pim.murata.com/asset/pim4/ceramicCapacitorSMD/GRM21BR61E106KA73-01A-EN_PDF_CERAMICCAPACITORSMD) | Murata |
