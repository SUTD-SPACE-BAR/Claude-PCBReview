# Which microcontroller pins to use

Read this before routing starts, when the parts are placed and the pin map is still
open. It chooses the pins of an STM32 or any QFP or QFN whose KiCad symbol lists its
alternate functions, and the contacts of a board-to-board connector for both boards at
once, by routing every guess.

**A legal pin map is not a working one.** Before you hand one over, check with the
user: what each pin does during reset and in the bootloader, pins behind an analogue
switch, DMA limits, and the map in the vendor's own tool. Put what you find in `avoid`
and `reserved`, and search again.

## Use

This needs a C++17 compiler, and `pillow` for the picture (`python3 -m pip install pillow`).
**The parts must be placed first**: pins are judged by where their traces have to go.

| Step | Command |
|---|---|
| 1. Describe the board | write `config.yaml` (below) |
| 2. Search | `python3 -m pcbreview.pinassign search config.yaml` |
| 3. Read the answer | `python3 -m pcbreview.pinassign table out/result.json`, and open `out/result.png` |
| 4. Search on from an answer | `python3 -m pcbreview.pinassign search config.yaml --start out/result.json` |
| 5. Check your own routing | `python3 -m pcbreview.pinassign compare config.yaml out/result.json board.kicad_pcb` |

- `search` uses all but two processor cores. The defaults (60 s a round, 3 rounds) take about 8 minutes for a
  144-pin chip and two boards. `--seconds`, `--rounds`, `--jobs` and `--rotations 0` make it shorter.
- The board is copied to `geometry.json` once, so the study does not shift while you route. Delete it to refresh.
- Nothing here writes to a KiCad file. `geometry.json` and `out/` are written beside the config,
  so make a folder for the study and put the config there.

## The config file

```yaml
board: ../my_board.kicad_pcb
region: [20, 30, 80, 90]          # mm: x0, y0, x1, y1 around the chip and what it connects to
layers: [F.Cu, B.Cu, In3.Cu]      # layers the traces may use; leave ground planes out
chip:
  ref: U1
  symbol: ../my_chip.kicad_sym
  sheet: /MCU/                    # parts of this sheet turn with the chip
  reserved: [105, 109, 23, 24]    # debug and crystal; pin numbers or port names
  avoid: {output: [7, 8, 9], pwm: [], select: []}
keepouts: [{beside_pins: [23, 24], from: 1.2, to: 6.7, width: 5}]      # room for a crystal
weights: {usb: 18, clock: 8, data: 5}

signals:                          # net = where it goes; the chip's own pads are never a target
  USB:   {pins: [103, 104], pair: true, group: usb, nets: [/USB_D-, /USB_D+]}      # fixed pins
  LCD_R5: {function: LTDC_R5, group: data, net: /LCD_R5, connector: true}            # any pin with this function
  OC:     {kind: input, stage: 2, weight: 0.3, net: /OC}                             # any pin of this kind
  FAN:    {kind: pwm, stage: 2, weight: 0.5, net: /FAN, target: {area: [21, 40, 23, 45]}}

buses:                            # roles compete for the peripherals
  SPI:
    peripherals: [SPI1, SPI2, SPI3]
    signals: {SCK: SCK, MISO: MISO, MOSI: MOSI}
    roles:
      ADC: {weight: 4, nets: {SCK: /ADC_CLK, MISO: /ADC_DO, MOSI: /ADC_DI}, avoid: {SPI2: 60}}
      SD:  {weight: 4, nets: {SCK: /SD_CLK, MISO: /SD_DO, MOSI: /SD_DI}}

rules:
  different_interrupt_lines: [[OC, FAULT]]      # an STM32 has one interrupt per port pin NUMBER: A3 and B3 collide
  own_timer: [[M1_A, M1_B], [FAN]]              # each list gets one timer, on different channels

connector:                        # optional
  ref: J1
  layer: B.Cu
  contacts: [3, 38]
  fixed_ground: [1, 2, 39, 40]
  power: {"+5V": [3, 4], "+3.3V": [5, 6]}
  taken: [32, 34]                 # already used by a net outside this study, such as one you have routed
  guard: [LCD_CLK, USB_A]         # want ground on every side
  pair_contacts: even             # keep a pair in one column, first line on the lower number
  mate:                           # the other board; leave out to optimise one board only
    ref: J2
    region: [100, 30, 160, 90]
    pair_start: [-0.8, 0]         # side on which a pair leaves the connector
    targets: {LCD_R5: {net: /B_LCD_R5}, LCD_CLK: {point: [150, 60]}}
```

- `kind`: `gpio`, `input`, `output`, `select` (chip select), `adc`, `pwm`.
- `stage: 2` signals are placed after the others and may not disturb them. Use it for slow signals.
- `reach`: `all` (default) connects every separate piece of the net, `any` one of them, `largest` the biggest.
- `target`: a `point` or an `area` for a part that is not placed yet or lies outside the region.
- `contact: 28` on a signal keeps it on that connector contact.
- **Half-routed board:** list only the unrouted nets as signals, with fixed `pins`. Everything else counts as solid copper.
- `ignore_parts`: patterns for parts that are not placed yet. `ignore_own_routing: true` drops tracks that the
  listed nets already have.

## How it works

**The method is simulated annealing, not a genetic algorithm.** A genetic algorithm keeps a population of answers
and mixes pairs of them. Here that works badly: half of one pin map joined to half of another usually puts two
signals on one pin, or splits a bus over two peripherals. Annealing keeps one answer and changes it a little at a time.

1. **Every guess is really routed.** The board's copper goes onto a 0.4 mm grid. Each net gets its cheapest path (A*)
   from the pin to its parts. No straight-line estimates: a pin that looks close may be boxed in.
2. **Score**, lower is better:

   `sum of weight x (length in mm + 5 x vias + 12 x U-turns) + 90 x clashes + rule penalties`

   A clash is two traces in one place. The weights say which nets matter.
3. **One change at a time.** Move a signal to another legal pin (pushing its occupant on), swap two pins, swap two
   peripherals, swap two contacts, or route a net again. Only the nets it touches are routed again.
4. **Keep or undo.** A better score is kept. A worse one is kept with probability `exp(-worse / T)`. The temperature
   `T` starts high, so the search can climb out of a poor arrangement, and falls until only improvements pass.
5. **Clashes start cheap and get dear**, so early on nets may overlap while the arrangement takes shape.
   A search that starts from an answer first routes everything in passes, where contested spots cost more each pass
   (negotiated congestion, or PathFinder, the method FPGA routers use).
6. **Order of work:** fast signals in every rotation, then the best rotation in several rounds, then slow signals,
   then connector contacts with both boards routed together.
7. **Many starts.** Each round runs one search per core from different random starts. When unrelated starts agree, the
   answer is probably near the best. This is evidence, not proof: annealing cannot prove an optimum.
8. **A second opinion.** `checks.py` measures the result with true shapes and shares no code with the router.

## Limits

- The grid is coarser than real routing, so treat the vias and lengths as a comparison between pin choices, not a
  forecast. A person can often do better on a single bus. `compare` shows where.
- Routing the same pins twice can give scores up to about 5% apart, and `compare` itself is good to about 3%. Do not
  read anything into smaller differences.
- Vias are 0.5 mm, traces 0.15 mm, clearance about 0.19 mm; the constants are at the top of `pinassign/problem.py`.
- A net that cannot be routed is reported as such, and costs 3,000 points in the search. First ask
  `pcbreview.router` at 0.1 mm: this grid can miss a gap that a real via fits through.
- Ground pours do not block a trace; other pours do. BGA packages are not supported.
- A legal pin map is not a working one. Check the pins in CubeMX, and think about what each pin does during reset and
  in the bootloader, pins behind an analog switch (names ending in `_C`), and DMA limits. Put what you find in `avoid` and `reserved`.
- `compare` counts copper added since the model was made. A negative length means old copper was removed.
