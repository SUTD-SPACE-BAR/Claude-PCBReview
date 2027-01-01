# Routing: a board, a bus, or one net

**You set goals, the tool iterates, you show what came of it.** Do not steer a router by
hand: no loop of trying a setting, reading the answer and trying the next. That is what
`autoroute` does by itself, and it says in about twenty lines what it found.

| they want | do |
|---|---|
| these nets, or the whole board, routed or routed better | `autoroute`, below |
| can one net still get through, and what is in the way | `router`, at the end |
| which microcontroller pins to use first | `pins.md` |

## Set the goals once

```bash
PYTHONPATH="$PCBREVIEW_HOME" python3 -m pcbreview.autoroute board.kicad_pcb --start goals.yaml
PYTHONPATH="$PCBREVIEW_HOME" python3 -m pcbreview.autoroute goals.yaml
```

`--start` writes a goals file with today's numbers in it: the nets it takes for fast, the
ones that are wide, the ground layers, and as requirements no more vias and no more track
in a ground layer than now. Put the file where the user keeps such things, not in their
KiCad project. Then set what matters:

```yaml
board: board.kicad_pcb
region: whole                  # or [x0, y0, x1, y1] in board mm
nets: ["*"]                    # * and ? work. Ground stays as it is
leave: ["/ANT"]                # an antenna feed, a crystal: not for a grid router
layers: [F.Cu, In2.Cu, B.Cu]   # a layer left out is never touched
parallel: 0.7                  # how much lying side by side is worth, 0 to 0.85
via_mm: 5                      # the track one via is worth
solutions: 3                   # stops at this many different ones,
tries: 24                      # or after this many tries, or minutes
minutes: 10
require: {vias: 40, in_ground_mm: 0, parallel: 60%}
important:
  "/SPI_* | /CLK": {ground: 90%, vias: 2}
  "/SENSE_P": {layers: F.Cu, mm: 30}
  "+12V": {width: 1.5, average_width: 1.0}
```

- `require` is for all nets together, `important` for each net that matches. Both take
  `vias`, `mm`, `in_ground_mm` and `average_width` (at least) as numbers, `parallel` and
  `ground` (fast track with ground beside it) as shares. `layers` and `width` are for
  single nets; `width` is a wish, met where there is room.
- **Ask for what the design needs, not for what would be nice.** A requirement costs
  solutions. Weights are for everything else.
- **Ask the user** which nets are important and which layers are for ground, when the file
  has it wrong. `fast:` and `slow:` take patterns.
- Start with the part that matters. One bus in its region takes a minute, a dense whole
  board ten or more: run that in the background, and do not watch it.

## Read what it says

It prints today's board and then the solutions, best first, in one line each, with how
much of each runs elsewhere than the ones above it. Every one meets every requirement,
was checked against true shapes, and **was laid on a copy of the project and judged by
KiCad's DRC**: no new clearance error, short or open connection. Pads it says have fewer
thermal spokes than asked are joined, and worth a look. The board itself is never written
to.

With no solution it says what stopped it: which requirement was missed how often, the best
it got and what today's board has, which nets want the same spot, or what walls one in.
When no order could ever help, it stops after the first round and says so. Then it is a
choice, and the user's: **relax that requirement, move that part, or give it more tries.**

Every try is kept in `goals.record/`, so the next question is cheap:

```bash
... autoroute goals.yaml                    # after changing a requirement: judges the tries there are first
... autoroute goals.yaml --show 7           # one try: important nets, what it misses. --net /CLK: its tracks
... autoroute goals.yaml --picture 7,3      # the board now and these two, side by side
... autoroute goals.yaml --save 7 folder/   # a copy of the KiCad project with that one on it
... autoroute goals.yaml --more 12          # goes on looking
```

A near miss can be shown, drawn and saved like a solution. **Show the picture: which one
looks right is the user's to say**, and a person's own routing on a crowded board is often
the tidier one. Say so when it is. After `--save`, review the copy and compare it with
today's board (`changes.md`) before anybody orders it.

## What decides between routes

- **Length and vias.** A via costs 5 mm. Corners do not count.
- **The ground.** A layer that ground covers and little is routed on is a ground layer,
  found by itself. A track may use it, at double cost, but **never where a fast trace runs
  over it**, and a fast trace never goes into one. Fast is clocks, SPI, USB, CAN, RF, SDIO,
  LCD and the like, by the chips' pin names.
- **Side by side.** A step beside another track that goes the same way on the same layer is
  that share cheaper. It is what makes routing look drawn by a person. One even spacing
  hardly counts. Tidy tracks couple a little more, so they aim for a wider gap than the
  smallest.
- `keep: 0.4` makes it cheaper to stay where a net runs today, for a board whose routing is
  good and breaks a rule in one place.

Parts are not moved. Where the record shows the same few nets stuck at the same spot, try
after try, a part there is in the way: say which.

## One net: can it get through, and what is in the way?

```bash
# what blocks a via here, and by how much
PYTHONPATH="$PCBREVIEW_HOME" python3 -m pcbreview.router board.kicad_pcb --why 32.5,18 \
  --region 10,10,50,40 --layers F.Cu,In2.Cu,B.Cu
# route these nets around everything that is there, or say why not
PYTHONPATH="$PCBREVIEW_HOME" python3 -m pcbreview.router board.kicad_pcb /CLK /DATA \
  --region 10,10,50,40 --layers F.Cu,In2.Cu,B.Cu --picture out/
```

**The explanation is the useful half.** With no path it says how far each end gets,
where the two areas nearly meet, and which copper leaves too little room for a via
there and by how many hundredths. "Move this track 0.4 mm" is an answer somebody can
use.

- Keep `--region` small, with a few millimetres to spare around the pads.
- Track, clearance and via come from the nets' own net class, and with `--reroute` from
  the track and via the nets have now. Tracks at exactly the smallest gap, off any grid,
  need `--pitch 0.05`.
- Where a supply is poured on a signal layer, add `--through-pours` or that pour is a wall.
- `--why` and `--explain` need no compiler. Finding a route needs a C++17 one, and says so
  if there is none. The same measures work on routing that is there:
  `pcbreview.returns.measure` and `pcbreview.tidy.measure`.
