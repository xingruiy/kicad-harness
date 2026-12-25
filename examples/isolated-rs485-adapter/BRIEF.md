# USB to isolated RS-485 adapter: brief

A USB adapter for an RS-485 bus whose ground is not the computer's.

## What it does
- USB-C receptacle, USB-UART bridge, half-duplex RS-485 up to 500 kbit/s.
- Works with the operating system's own CDC-ACM driver. Nothing to program, on the bench or in
  production. The bridge switches the bus driver on and off by itself.
- The bus side is powered through the isolation barrier. No supply on the bus is needed.
- A, B and the isolated ground on a 3-way screw terminal. 120 ohm termination that a jumper connects.
- LEDs for transmit, receive and "bus side powered".

## Electrical
- Input 4.75 to 5.25 V from a USB port. Suspend current and inrush within USB 2.0's limits.
- The bus driver stays off until the computer has set the bridge up, and while USB is suspended.
- An open, shorted or idle bus reads as idle.
- A resettable fuse behind the connector, ESD protection on USB, a TVS for RS-485 on the bus.
- Isolation: at least 8 mm between the two sides on every copper layer and along the surface, with
  nothing but the isolator across it. For ground differences on extra-low-voltage equipment, not
  for mains.

## Mechanical
- 70 x 30 mm, four M2.5 holes 3 mm from the edges. USB-C on the left edge, the bus on the right one.
- All parts on top.

## Making it
- 2 layers, 1.6 mm, 1 oz copper. Each side has its own ground on the bottom.
- Limits: JLCPCB's. Prefer 0.2 mm tracks and 0.3 / 0.6 mm vias.
- Assembled by a house that buys by manufacturer part number. Terminal and jumper are soldered by hand.
- Bench: USB port, second RS-485 adapter, multimeter, oscilloscope. Room temperature, no enclosure.
