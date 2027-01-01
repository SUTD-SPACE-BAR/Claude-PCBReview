"""Which microcontroller pin each signal should use, so that the board routes well.

    python -m pcbreview.pinassign search config.yaml

The pin choice decides how many vias and crossings a board needs, and it is made
before routing starts. Every signal can go to several pins, and buses can swap
peripherals. This also orders the contacts of a board-to-board connector, for
both boards at once, and compares a finished routing with its best answer. It
works for any QFP or QFN whose KiCad symbol lists alternate functions, as KiCad's
own STM32 symbols do.

How it works
------------
**Simulated annealing around a real grid router.** One answer is kept and changed
a little at a time: another legal pin for a signal, two pins or two contacts
swapped, a bus moved to another peripheral. Only the nets that touches are routed
again, on a 0.4 mm grid holding the board's own copper, and a worse result is kept
with a probability that falls over time. A genetic algorithm suits this badly:
half of one pin map joined to half of another puts two signals on one pin.

    score = sum of weight x (length + 5 x vias + 12 x U-turns) + 90 x clashes + rules

Clashes start cheap and get dear, so nets may overlap while the arrangement takes
shape. Fast signals are placed first, then slow ones around them, then connector
contacts with both boards routed together. Several searches start from different
random places; when unrelated starts agree the answer is probably near the best.
That is evidence and not proof.

`checks.py` measures the result with true shapes and shares no code with the
router. An early version reported "no crossings" with nine of them, because two
diagonals can cross between grid points without sharing one.

Limits
------
The grid is coarser than real routing, so vias and lengths compare pin choices and
do not forecast a board. A pin it calls boxed in may not be: ask `pcbreview.router`
at 0.1 mm. **A legal pin map is not a working one** — reset states, bootloader pins,
analogue switches and DMA are the reader's to check.

`problem.py` reads the config and the board, `native/pinassign.cpp` searches,
`checks.py` judges, `export_kicad.py` runs on KiCad's Python.
"""
