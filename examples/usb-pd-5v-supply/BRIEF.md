# USB PD to 5 V, 3 A supply: brief

A small bench supply that asks a USB-C charger for 20 V and steps it down to 5 V.

## What it does
- USB-C receptacle, power only, with a PD sink controller set by resistors: 20 V at up to 1.5 A,
  and what the charger has when it can't give that.
- Synchronous buck converter, 5 V at 3 A, laid out as its datasheet's example shows.
- Output on a 5.08 mm screw terminal. LEDs for "input" and "output good".

## Electrical
- Input 9 to 21 V. The output stays off below 8 V.
- Output 5.0 V +/- 2 %, 3 A continuous, ripple under 50 mV peak to peak.
- Survives a shorted output for as long as it lasts. TVS diode at the input.
- Ambient up to 40 degrees C, still air: no part above 100 degrees C at full load.

## Mechanical
- 50 x 30 mm, four M3 holes 3.5 mm from the edges. Input on the left edge, output on the right one.
- All parts on top, nothing higher than 12 mm.

## Making it
- 2 layers, 1.6 mm, 1 oz copper, the bottom one ground.
- Limits: JLCPCB's. Prefer 0.25 mm tracks for signals and 0.3 / 0.6 mm vias.
- Assembled by a house that buys by manufacturer part number. Terminals are soldered by hand.
- Bench: PD charger of 45 W or more, electronic load, oscilloscope, thermal camera. No enclosure.
