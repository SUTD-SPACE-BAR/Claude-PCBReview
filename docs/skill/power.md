# Current, voltage drop and temperature

Read this when the user says what something carries. **Never write a current or a heat solver of your own**: `dcflow` and `boardheat` are here, validated, and callable from Python.

## Power paths — drop, via current and board temperature at a stated current

`current_capacity` compares a net's feeds with each other and needs no
current. The moment the user says **what a path carries** — "the servo rail
pulls 6 A", "we might draw near the connector's maximum", "will this get hot
in the bay" — the questions become absolute, and this is the tool for them.

```bash
# a skeleton listing every power net's pads by part — PRINTED, never written
PYTHONPATH="$PCBREVIEW_HOME" python3 -m pcbreview.ampacity project/ --template

# write <board>.powerpaths.yaml from what the user said, then check it
PYTHONPATH="$PCBREVIEW_HOME" python3 -m pcbreview.ampacity project/ --validate

# the analysis: ~1 min for a dozen paths on a six-layer board
PYTHONPATH="$PCBREVIEW_HOME" python3 -m pcbreview.ampacity project/ \
  --check-grid --images out/ > ampacity.txt 2>&1
```

`pcbreview.run` picks the manifest up on its own, beside the board, and its
findings land in the main report as check `power_path`. Without one, the
report lists `power_path` under *checks that could not run* — the same
treatment `thermal` gets, for the same reason: **a current is intent**.

**`pcbreview.run` also draws the maps** — a temperature map for each scenario,
in the environment the board's temperature is judged in (`enclosed` unless one
is declared), and a current-density map for each path — and
lists them with the review's other pictures. **Show both every time you report
a power path.** The temperature map is where the heat is; the current map is
why, with the busiest vias marked. Say which environment the temperature map
was drawn in, because it is one end of the bracket, not the board's
temperature.

### What it computes, and from what

* **DC current flow** over the path's copper on *every* layer at once —
  pours, tracks, pads — joined by every via and plated hole as a plated
  barrel. Copper thickness and layer spacing come from the bound stackup.
  Out of it: the drop to each sink, the I²R, **each via's share of the
  current**, and where the loss concentrates.
* **Board temperature** from that loss and from the thermal manifest's
  `dissipation_w`, through a conduction model with one sheet per copper
  layer, the laminate between them, every via as a vertical heat path, and
  the two faces cooling to ambient. Steady state, and a transient for pulses.

### Writing the manifest

```yaml
environment: enclosed        # enclosed | still_air | forced_air | W/m^2K
ambient_c: 40
paths:
  - name: servo_rail
    net: "+VSERVO"
    from: [L2.2]                               # U3.17-24 is a range
    to:
      - {pads: [J10.2], current_a: 6.0}
    rise_c: 20                                 # allowed; default 10
  - name: igniter
    net: "/FIRE_OUT"
    from: [Q3.5]
    to: [{pads: [J7.3], current_a: 7.6}]
    pulse_s: 1.0
    rise_c: 60
scenarios:
  - {name: flight, paths: [servo_rail]}
```

Five rules, each of which changes a number:

1. **One path per net, with every load of that net as a sink.** Two paths on
   one net are solved apart and their heat added, which misses the cross term
   of `(I1 + I2)²`; the run says so when it happens.
2. **Terminals are pads, and the right pads.** `from` is where the current
   enters the net (a regulator's output pins, a connector's power pin), `to`
   is where it leaves. A wrong pad is refused by name with the pads that part
   *does* have on the net — read the list rather than guessing again.
3. **A ground return is a path too.** The return from a 6 A load to its
   regulator's ground pin is often the hottest via on the board.
4. **Ask what runs together.** Without `scenarios` every continuous path runs
   at once, which is the worst case the declared currents allow — correct as
   a default, pessimistic as a description of flight.
5. **A pulse is `pulse_s`, not a smaller current.** It is solved as a
   transient on top of the continuous load, and its vias are judged as a pulse.
6. **Switching current is given as RMS.** The solve is DC, and I²R is right
   for any waveform only at its RMS value. In a buck, the copper from the
   switch pin to the inductor carries the inductor current all the time —
   about `I_out` RMS, a little more with ripple — while the input pins carry
   pulses of it, about `I_out * sqrt(D)` RMS rather than the average
   `I_out * D`. Say in the path's `note` which one you used.

**Maximum-current questions** ("what if we draw the connector's rating") are
paths too: one path per connector at its contact rating times its power pins,
**capped by what the regulator behind it can deliver**, which the run does not
know — say which of the two is the limit.

### Temperatures are a bracket. Report them as one.

Every temperature is solved in three environments — `enclosed` (5 W/m²K per
face), `still_air` (8.1), `forced_air` (30) — and printed as a bracket.
**`still_air` is fitted to IPC-2152's measured baseline**, so it is the IPC
answer; `enclosed` is a stated worse case and `forced_air` a textbook one.
With an environment declared in the manifest, every verdict is taken there.
Without one, the two temperatures below are judged in different places, and
each finding asks which environment it really is:

* a conductor's **own rise** in `still_air` — where IPC-2152 defines a rise
  and where the default +10 °C allowance comes from;
* the **board's temperature** against its absolute limits in `enclosed`, the
  worst case.

**Never quote one of the three as "the board temperature".** Say the bracket
and which end the verdict used: *"+8 °C in a sealed bay, +5 °C in open still
air, +3 °C with airflow — the board judged at the sealed-bay end because you
have not said where it sits."* `heatsink.py` explains why: the surroundings
move this more than anything on the board does.

Two temperatures per path, and they answer different questions:

* **its own current** heating its own copper — the IPC sense of "rise", and
  what `rise_c` is judged against, in still air;
* **the whole board** — copper loss plus part dissipation, absolute, against
  laminate and connector limits (major at 90 °C, critical at 105 °C).

A path whose own heating is +2 °C can sit on a board that is +20 °C from
everything else. Report both, and do not let one stand in for the other.

**A part's own rise under its pads is not a junction temperature** and must
not be added to `theta_JA * P` — `theta_JA` already contains the board under
it. What *does* belong in a junction estimate is the `neighbour` finding: how
much everything else raises the board the part sits on.

### What it does not model — say this when you report a temperature

Packages as solids (heat enters at the pads; nothing leaves the package top),
conduction out through harness wires and connectors, an enclosure's walls
warming, and — unless `--coupled` is given — copper resistance rising with
temperature (about 4% per 10 °C; `--coupled` re-solves hot). It has never been
compared with a thermocouple on a real board. **A bench measurement settles
what this estimates**: load the path, read the drop with a meter and the
temperature with a probe or an IR camera, and believe those over this.

### How far to trust the numbers

* Resistance and drop: closed-form strip and annulus to 0.5% and 1.7% at the
  default 0.1 mm grid. On a real board `--check-grid` halves the pitch and
  reports the change for every path — 0.3% to 7% on a six-layer board, and
  always downward, because a coarse grid can only overstate resistance.
* Via currents: exact sharing in symmetric cases; on a real board each share
  carries the grid's error.
* Temperatures: the solver is exact against closed form, and `still_air`
  reproduces IPC-2152's measured baseline — a single trace on a 1.78 mm board
  with no planes — within 0.86-1.19x on 54 outer-trace cases and 0.93-1.50x
  (hot, the safe side) on 36 inner ones. **The environment is not known**,
  which is the whole point of the bracket. IPC-2221's working point (1 mm,
  1 oz, 2.39 A, +10 °C) now comes out near IPC-2152's +13.1 °C; it used to
  read +8.7 °C, a third too cool.
* Current capacity, everywhere — tracks, necks, via barrels — is IPC-2152's
  still-air chart, one curve for inner and outer layers, with no credit for
  planes. On a board under 3 x 3 in the run says IPC-2152 would use its
  conservative chart instead, and gives that number.

`REFERENCE.md`, *Power paths*, has the full validation table and where every
threshold came from.

---

## How hot at each load, and for how long

`ampacity` judges one declared load. For *"how hot at 2, 5 and 10 A, and how long can it
take 10 A?"*:

```bash
PYTHONPATH="$PCBREVIEW_HOME" python3 -m pcbreview.heatlevels project/ --template
PYTHONPATH="$PCBREVIEW_HOME" python3 -m pcbreview.heatlevels project/ --images out/
```

Fill the template with **watts per part at each load**, which you work out with the user
as for the thermal manifest, and optionally amps per declared power path. It prints the
settled temperature of each level in still air and in a closed case, and the time until
the limit is passed for a level that does not settle below it.

- Cooling grows with the temperature, about one and a half times stronger at a 100 C
  rise. `ampacity` holds it fixed, so on a hot board **this one is nearer the truth and
  `ampacity` reads high**. At a 20 C rise the two agree by construction.
- `region` keeps the heat in one board of a panel. `heat_capacity_j_per_k` is the mass of
  big parts, and only changes the time.
- The same limits apply: within about 30%, never compared with a thermometer. Give the
  two environments as a bracket, and say which one the user's box is nearer to.

## From Python, when neither command asks your question

```python
from pcbreview import probe, dcflow, boardheat
board = probe.load("project/")                     # the stackup beside it is bound
flow = dcflow.solve_path(board, "+5V", ["U3"], [(["J2"], 6.0), (["U9.1"], 0.0)])
flow.drop_v, flow.loss_w, flow.worst_barrel()      # a pad drawing 0 A is a voltmeter
model = boardheat.HeatModel(boardheat.sheets_for(board, 8.1))
q = model.zeros(); boardheat.deposit_flow(model, q, flow)
model.steady(q).max_rise()                         # (C above ambient, layer, x, y)
```

Somebody once wrote both solvers again because they did not know these were here. Rerun
on these, the answers agreed.
