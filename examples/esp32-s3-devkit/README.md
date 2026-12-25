# ESP32-S3 devkit

![The board turning](../../docs/images/esp32-turntable.gif)

Designed by Claude Code with kicad-harness from [BRIEF.md](BRIEF.md): 28.5 x 62 mm, 4 layers, all
parts on top. No hand edits in KiCad, and nobody was asked anything on the way.

**It has not been built or measured.** Passing the gates means that the rules found nothing more to
object to. Have it reviewed before you order it.

## State
`kh review --through fab --strict`: all six stages pass, no errors, no warnings, nothing waived.
Without the PDFs in `datasheets/`, `kh check` warns that they are missing (P1): download them from the
links below, with the part number in the file's name. The review's evidence stays on the computer
that made it, so it is copied here.

`fab/` has the Gerbers, BOM and placement file. The BOM orders by maker's part number. Solder
`J2` and `J3` by hand.

## Limits
- A USB 2.0 host port grants 0.5 A. More than that needs a USB-C source that offers 1.5 A.
- The USB pair is about 92 ohm by formula. The house's calculator was not used.
- The regulator reaches about 99 C at 0.6 A and 25 C ambient, by TI's figure for its test board.
- The assembly house's rotation offsets were not checked: look at its preview.

## Evidence for the rules no checker can judge
- **S4**: Input 4.75-5.25 V, 0.6 A on 3.3 V. U2 TLV1117LV33: at most (5.25-3.3)x0.6 = 1.2 W, leaving out the drop of F1 and D1; 62.9 C/W (SBVS160 p.4) gives 74 C rise, 99 C junction at 25 C (limit 125 C, p.5); that figure is for TI's test board, so a pour on the tab was added. Lowest input 4.75 - 0.6x0.29 (F1 R1max, Bel 0ZCJ p.1) - 0.45 (D1 VF max at 1 A, DS30217) - 0.03 = 4.1 V; dropout 0.7 V max at 1 A (p.5) leaves 0.1 V even there. VIN max 5.5 V, abs. 6 V. F1: 0.75 A hold, 8 V, 1.5 A trip; holds 0.65 A at 40 C (86 %, p.3). D1: 40 V, 1 A. U2 needs 1 uF: C1 10 uF 25 V and C2 22 uF 16 V stay far above it after DC bias. U3 VRWM 5.25 V. D3: VIH 2.7 V (Worldsemi V1.3 p.3), driven at 3.3 V. ESP32-S3 module needs a 0.5 A supply (v1.8, recommended operating conditions). Limit: a USB 2.0 host port grants 0.5 A; more needs a USB-C 1.5 A source.
- **F1**: kh fp compare images looked at, with the datasheet pages: U1 (Espressif v1.8 p.45: 1.5x0.9, pitch 1.27, columns 17.5, thermal pad centre 7.5/10.29; one 3.9 mm copper area with the figure's nine 0.9 mm paste windows); J1 (GCT USB4105 p.1; ground pads 1.12 long for 1.15 +-0.05, for 0.2 mm to the locating holes); D3 (Worldsemi p.2: 0.7 pads, 1.13 and 0.40 gaps, pin order); U2 (TI p.23: same pitch, pads wider: 1.5 for 0.95); U3 (ST p.13); SW1/SW2 (Omron p.2: 4.2/2.6/1.7 +-0.1); D2 (Kingbright p.1, 1 = cathode); D1 (DS30217 p.4, pads 0.25 mm wider). 0402-1206 chips: stock IPC footprints.
- **L1**: Outline 28.5x62 mm of BRIEF.md, J1 mid bottom edge at its drawing's PCB edge line, J2/J3 25.4 mm apart, all locked. U1 at the top edge, antenna wholly past it, so no copper is under it on any layer. U3 right behind J1 on the pair (ST DS4260 p.6 optimized layout: lines run through the part), then R7/R8. U2 with C1 at IN and C2 at the tab, 3.3 V pour on the tab (TI p.15 fig 8-4). C4 then C3 at the module's 3V3 pin. Looked at the 3D render, top and bottom. Enclosure: none (brief).
- **R2**: USB full speed: module to R7/R8 10.48/10.55 mm, 2 vias each; to U3 25.23/25.56 mm on F.Cu; to J1 6.53/5.72 mm on F.Cu; skew 0.07, 0.33 and 0.82 mm. 0.25 mm lines 0.15 mm apart, 0.21 mm over solid ground on In1: about 92 ohm by the IPC-2141 formulas for a 90 ohm goal; not run through the house's calculator, and 1.2 mm of 0.2 mm links at J1. C4 (100 nF) at U1 pin 2 on one layer without a via; U2 to C1/C2 with 0.8-1 mm copper. No crystal, switch node or feedback net on the board.
- **M2**: Looked at both pictures made from the Gerbers: outline with 1 mm corners, mask open on every pad, no silkscreen on pads, pin names readable from the back and next to their pins. Zip: 4 copper layers, 2 masks, 2 pastes, 2 silkscreens, outline, plated and unplated drills. BOM: 18 lines, 23 parts, each with a maker's number that its datasheet covers. Placement file: 23 parts, all on top. Not checked: the assembly house's own rotation offsets for each package (its preview shows them) and stock.

## Datasheets
| Ref | Part | Maker |
|---|---|---|
| U1 | [ESP32-S3-WROOM-1-N8R2](https://documentation.espressif.com/esp32-s3-wroom-1_wroom-1u_datasheet_en.pdf) | Espressif |
| U2 | [TLV1117LV33DCYR](https://www.ti.com/lit/ds/symlink/tlv1117lv.pdf) | Texas Instruments |
| U3 | [USBLC6-2SC6](https://www.st.com/resource/en/datasheet/usblc6-2.pdf) | STMicroelectronics |
| J1 | [USB4105-GF-A](https://gct.co/files/drawings/usb4105.pdf) | GCT |
| J2, J3 | [TSW-121-07-G-S](https://suddendocs.samtec.com/catalog_english/tsw_th.pdf) | Samtec |
| D1 | [1N5819HW-7-F](https://www.diodes.com/assets/Datasheets/ds30217.pdf) | Diodes Incorporated |
| D2 | [APT1608SURCK](https://www.kingbrightusa.com/images/catalog/SPEC/APT1608SURCK.pdf) | Kingbright |
| D3 | [WS2812B-2020](https://cdn-shop.adafruit.com/product-files/4684/4684_WS2812B-2020_V1.3_EN.pdf) | Worldsemi |
| F1 | [0ZCJ0075FF2E](https://www.belfuse.com/resources/datasheets/circuitprotection/ds-cp-0zcj-series.pdf) | Bel Fuse |
| SW1, SW2 | [B3U-1000P](https://omronfs.omron.com/en_US/ecb/products/pdf/en-b3u.pdf) | Omron |
| R1 to R5, R7, R8 | [CRCW0402 series](https://www.vishay.com/docs/20035/dcrcwe3.pdf) | Vishay |
| C1 | [GRM21BR61E106KA73L](https://pim.murata.com/asset/pim4/ceramicCapacitorSMD/GRM21BR61E106KA73-01A-EN_PDF_CERAMICCAPACITORSMD) | Murata |
| C2 | [GRM21BR61C226ME44L](https://pim.murata.com/asset/pim4/ceramicCapacitorSMD/GRM21BR61C226ME44-01A-EN_PDF_CERAMICCAPACITORSMD) | Murata |
| C3 | [GRM188R60J226MEA0D](https://pim.murata.com/asset/pim4/ceramicCapacitorSMD/GRM188R60J226MEA0-01A-EN_PDF_CERAMICCAPACITORSMD) | Murata |
| C4, C6 | [GRM155R71C104KA88D](https://pim.murata.com/asset/pim4/ceramicCapacitorSMD/GRM155R71C104KA88-01A-EN_PDF_CERAMICCAPACITORSMD) | Murata |
| C5 | [GRM155R61C105KA12D](https://pim.murata.com/asset/pim4/ceramicCapacitorSMD/GRM155R61C105KA12-01A-EN_PDF_CERAMICCAPACITORSMD) | Murata |
