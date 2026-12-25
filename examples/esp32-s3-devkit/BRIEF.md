# ESP32-S3 devkit: brief

A breadboard-style development board round an ESP32-S3-WROOM-1 module.

## What it does
- ESP32-S3-WROOM-1-N8R2: 8 MB flash, 2 MB quad PSRAM, so IO35 to IO37 stay free.
- USB-C receptacle for power and for the ESP32-S3's own USB (IO19, IO20): programming, serial
  console and JTAG without a USB-UART chip.
- 3.3 V from USB through a linear regulator. 5 V may also come in on the header.
- BOOT and RESET buttons, a power LED, one addressable RGB LED on IO48.
- Two 1 x 21 headers, 2.54 mm pitch, rows 25.4 mm apart, with every free IO, in the order of the
  module's pins. RESET, 3.3 V, 5 V and ground are on them too.

## Electrical
- Input 4.75 to 5.25 V. Load on 3.3 V: 0.5 A peak for the module, 0.6 A in all.
- A resettable fuse behind the connector. A diode keeps 5 V on the header from feeding the USB host.
- ESD protection on D+ and D-. USB is full speed; 90 ohm differential.

## Mechanical
- 28.5 x 62 mm, corners rounded 1 mm, no mounting holes: it sits on its headers.
- The module at the top edge, its antenna past the board edge as Espressif recommends.
- The USB-C connector in the middle of the bottom edge. All parts on top.

## Making it
- 4 layers, 1.6 mm, 1 oz outer and 0.5 oz inner copper, JLC04161H-7628 stack-up. The inner layers
  are ground.
- Limits: JLCPCB's. Prefer 0.2 mm tracks, 0.15 mm spacing and 0.3 / 0.6 mm vias.
- Assembled by a house that buys by manufacturer part number. The headers are soldered by hand.
- Chip parts 0402 or larger. Parts from makers that publish their datasheets.
- Bench: USB cable, multimeter. Room temperature, still air, no enclosure.
