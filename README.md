# pcbreview

**A design review of your KiCad board, computed rather than guessed.**

Thirty-five checks measure your copper — return paths, impedance, crosstalk,
current capacity, junction temperatures, placement, board-versus-schematic
parity — and hand back a ranked list of findings, each carrying the number it
came from, the geometry it was measured on, and what would change its
severity.

You do not run it. **Claude runs it for you** when you ask for a review, and
shows you the handful of things that matter with the offending trace drawn in
a picture. You supply the board, the schematic, which fab stackup you ordered,
and datasheets when it asks for them.

It also answers what comes up before and after a review: which microcontroller
pins to use, whether a clock will ring, what your last edit broke. **And it
routes.** You say what matters, it works out different ways to get there, and
KiCad's own rule check has the last word, on a copy of your board.

![The top copper of the four-layer demo board, as pcbreview draws it](docs/demo/board-top.png)

**[See it run](#see-it-run-a-review-of-a-real-board)** ·
**[More you can ask](#more-you-can-ask)** ·
**[Install](#download-and-install)** ·
**[Use](#how-to-use-it)** ·
**[How it works](#how-it-works)** ·
**[Why trust it](#why-you-can-trust-it)**

---

## See it run: a review of a real board

This is what a review looks like in Claude Code. The board is real: four
layers, 140 x 45 mm, 210 parts, 195 nets, built on JLCPCB's JLC04161H-7628
stackup. Claude's replies are shortened here, but every number and picture in
them comes from the run. The board's name is left out, as it is from every
file this skill ships.

---

> **You:** Can you review the board in `~/boards/demo/`?

**Claude:** Your board has four copper layers. Before I can measure anything
I need the stackup you ordered from the fab. KiCad's Board Setup won't do: it
is a default that almost nobody edits. One stackup in my library fits a
four-layer board:

- **JLC04161H-7628**: JLCPCB's standard 4-layer, 1.6 mm finished, a 1.065 mm
  core with 7628 prepreg outside it.

Is that the one you ordered? If not, send me a screenshot of your fab's
stackup table and I'll transcribe it.

> **You:** Yes, that one. Here's the impedance table from the order page too.

**Claude:** Bound. Before using it, I checked it against JLCPCB's own
impedance figures:

| JLCPCB's figure | the field solver gets | |
|---|---|---|
| 90 Ω differential pair on L1 | 88.2 Ω | −2.0% |
| 50 Ω single-ended, 14.12 mil on L1 (from your screenshot) | 48.5 Ω | −3.0% |

Both are within the solver's normal margin; it reads about 1.5% low against
JLCPCB.

**One problem straight away: the stackup saved inside your KiCad file is
wrong.** It has every dielectric at 0.01 mm, where the real ones are 0.21 mm
and 1.065 mm, and the inner copper at 35 µm instead of 15 µm. My numbers use
the fab's stackup, so they are unaffected. But every impedance and
length-tuning figure KiCad itself shows you comes from the wrong one. Fixing
it in *Board Setup → Physical Stackup* takes a minute.

Running the review now. It covers the layout and the schematic and takes
about two minutes.

---

**Claude:** 18 of the 19 layout checks and all 12 schematic checks ran; the
19th needs to know what your power paths carry. They found **92 major
findings**, but most of them share a few causes. Here they are by cause, most
important first.

**1. All five current-sense amplifiers read far too high.** U12, U13, U14, U15
and U17 connect their sense inputs to the shunt somewhere other than the
shunt's own pads, so the reading includes copper that carries the load
current. **U13 is the best of them and reads 71% too high**: a trip set to
10 A would act at 5.8 A. Below is one of its two sense lines (pink). It joins
R89's copper 16.6 mm from the shunt (circled), while the load joins 3 mm from
it. The other line is worse: 12.9 mΩ of loaded copper, beside a shunt of
20 mΩ. To fix it, run each sense pair straight from the shunt's pads.

![The current-sense line joins the shunt's copper 16.6 mm from the shunt, while the load joins 3 mm from it](docs/demo/kelvin.png)

**2. Signal traces on the inner layers break up the ground planes.** Both
inner layers carry a ground pour, but both also carry signal traces through
it. That is the likely common cause of two groups of findings:

- **60 nets have stretches with no plane beneath them** (20 major). On /SERVO4
  that is 47.5 mm of its 78 mm, drawn in red below.
- **51 traces run directly over unrelated traces on the next layer**, 0.21 mm
  apart with no plane in between (24 major). /TX1 picks up 18% of the swing
  of the five nets under it when they switch together.

![/SERVO4, with the stretches that have no reference plane beneath them in red](docs/demo/return-path.png)

![/TX1 on the top layer running directly over five nets on the layer below](docs/demo/broadside.png)

**3. /VIN runs 165 mm on the top layer with no plane under it at all.** It
crosses onto the top layer at 13 vias, and nothing beneath that copper gives
its return current a path to follow. To rank this I had to assume 1000 ps
edges. If /VIN is plain DC, this matters much less than its severity says.

![The /VIN net, with the stretches on top copper that have no plane beneath them in red](docs/demo/no-plane.png)

**4. Same-layer crosstalk: 23 traces pick up noise from their neighbours**
(9 major). The worst is the radio's MISO line, which picks up 11.5% of the
swing of its four neighbours when they switch together.

![The radio's MISO line and its four neighbours on the bottom layer](docs/demo/crosstalk.png)

**5. A net KiCad named for you.** `Net-(J21-Pin_2)` runs over /VIN copper
for 4.9 mm instead of over ground. The name won't mean much, so here it is:

<img src="docs/demo/unnamed-net.png" width="420" alt="Net-(J21-Pin_2), with the stretch that runs over /VIN copper in red">

**6. KiCad's own DRC reports 31 violations of 3 rules:** 28 solder-mask
bridges, 2 starved thermal reliefs and 1 courtyard overlap.

**What I could not check, so don't read these as passes:**

- **Temperatures.** I found 30 parts that can dissipate heat but have no
  datasheet for any of them. Send the PDFs for the ones you care about and I
  will read their thermal figures, citing the page each number came from.
- **Voltage drop and copper temperature on your power paths.** Tell me what
  each one carries, for example "the servo rail pulls 6 A", and I will work
  out the drop, the current in every via, and how hot the copper and the
  board get.
- **What the assembler will build.** There is no BOM in the folder.
- **Crystals and decoupling loops.** The placement check found none it could
  measure on this board, so those parts of it did not run. The rest of it
  did, with 21 findings.

**Questions only you can answer.** Each one changes the severity of findings
above:

1. Is /VIN plain DC, and how much current does it carry?
2. What edge rates do /TX1, /RX1 and the radio's SPI lines run at?
3. What load current flows through each of the four shunts?
4. Were the inner layers meant to carry signals, or meant to be solid ground?

**What I can do next:**

- Tell me what /VIN and the other supplies carry, and I'll map the voltage
  drop and where the board gets hot.
- Send datasheets for the parts you're worried about, and I'll work out their
  junction temperatures.
- Add the BOM, and I'll check it against the schematic.
- Show you everything about U13's sense lines, with pictures.
- Look for routing that keeps signals out of the two ground layers, on a copy
  of the board.
- Save this report and the pictures in a `review/` folder beside the board.

---

> **You:** /VIN is DC, about 2 A, split between J21 and J22.

**Claude:** Recorded as a power path: 2 A into /VIN at U5, 1 A out at each
of J21 and J22. I re-ran the review with it. At that current:

- **The copper heats itself by +18.0 °C in still air**, against the +10 °C
  allowed by default. Still air is where IPC-2152 defines a conductor's rise;
  sealed in an enclosure it is +22.2 °C, and with a fan +11.9 °C. The hottest
  stretch is on the first inner layer, where this stackup's copper is less
  than half as thick as on the outer layers.
- **Four 0.3 mm vias each carry the full 2 A**, above their 1.71 A IPC-2152
  rating for a 10 °C rise.
- **The board itself stays well within its limits**: 47 °C at the hottest,
  even sealed in an enclosure.
- **The drop from U5 to the connectors is 304 mV**, and the copper turns
  560 mW into heat.

Moving that inner-layer stretch to an outer layer would cut the heating; a
second via beside each of those four would bring them under their rating.

![Board temperature with 2 A on /VIN in a sealed enclosure: the hottest stretch, 47 °C, is on the first inner layer](docs/demo/power-temperature.png)

![Current per millimetre of copper width along /VIN: the full 2 A to the split, then 1 A to each connector](docs/demo/power-current.png)

I assumed the board sits at 25 °C; tell me if it runs somewhere warmer. The
other 35 power nets have no current declared yet, so this covers /VIN only.

---

Claude saves your answers in small files beside the board, so the next review
starts from what you said.

---

## More you can ask

A review is where most boards start, and not where the questions end. These
are five examples, about the same board. As above, the replies are shortened,
and every number and picture comes from the run.

### Can you route it without cutting up the ground?

> **You:** You said the traces on the inner layers break up the ground planes.
> Can you route the board without them? Leave every part where it is.

**Claude:** Almost. I asked for no traces at all in the first inner layer, at
most 500 mm in the second, no more vias than today, and ground beside the radio
and memory lines. In 18 minutes it made 24 tries, and 13 of them routed all
144 nets. This is the best one that meets every goal, and KiCad finds no new
clearance error, short or open connection in it:

| | today | routed |
|---|---|---|
| traces in the first inner layer | 671 mm | none |
| traces in the second inner layer | 496 mm | 460 mm |
| fast lines with no ground beside them | 92 mm | 12 mm |
| vias | 286 | 211 |
| those 144 nets, end to end | 5142 mm | 4247 mm |
| connections still open | 2 | 0 |

![The traces in the two ground layers, today and as routed: the first inner layer is empty, and the second carries a little less](docs/demo/routed.png)

Two things to look at before you use it. Three ground pads are joined by fewer
thermal spokes than your rules ask for. And I asked for 1.5 mm on the
high-current copper, but between these parts there is room for 0.3 to 0.8 mm on
average. It is on a copy of your project; your board has not changed.

> **You:** Can the second layer have less still?

**Claude:** Yes: 406 mm instead of 460, for 19 more vias. One of the 24 tries
had that already, so nothing had to be routed again.

### Did my edit break anything?

> **You:** I took your advice and moved /VIN's inner stretch to the outer
> layers, 0.8 mm wide. Did I break anything?

**Claude:** Nothing that KiCad calls an error: no new clearance problem, short
or open connection. None of my own findings got worse either. And it does what
you wanted, at the same 2 A:

| | before | after |
|---|---|---|
| the copper's own rise, in still air | +18.0 °C | +12.1 °C |
| the drop to the connectors | 304 mV | 213 mV |
| ground in the first inner layer | 4290 mm² | 4309 mm² |

The ground plane has closed where the stretch was, and the radio's reset line
no longer crosses from ground to /VIN copper.

![The first inner layer before and after the edit: the stretch of /VIN is gone, and the ground has filled in where it was](docs/demo/edit.png)

Two things are left to do:

- **One more via is overloaded than before, and no rule check will tell you.**
  One of the four is out of the path now, but the two new ones carry the full
  2 A each, above their 1.71 A. That makes five. Each needs a second via beside
  it.
- **A via was left behind** at (167.2, 114.6). It leads nowhere now, so you can
  delete it. That is KiCad's only new warning; the 395 messages it had before
  your edit, I left out.

The copper is also still a little over the +10 °C allowed by default.

### Will this clock ring?

> **You:** The radio's SPI clock runs at 10 MHz. Will it ring? The driver's
> edge is 1.5 ns, and the radio's input is 5 pF.

**Claude:** Yes, and by enough to matter. I simulated the line as it is routed,
89 mm at 63 Ω:

| at the radio's input, on a 3.3 V line | highest | lowest |
|---|---|---|
| as it is | 4.07 V | −0.77 V |
| as it is, with a faster chip (0.6 ns) | 4.71 V | −1.41 V |
| 33 Ω at the driver, with the faster chip | 3.38 V | −0.08 V |

I ran the faster one too because a datasheet gives the slowest edge you may
get, and the fast chip is the one that fails in the field. The clock is never
read twice. But it goes well past both supply rails, so check what the radio's
input survives. The board has no resistor in this line. A 33 Ω one at the
driver settles it. I assumed the driver itself has 25 Ω; its datasheet will say.

### Does my supply current disturb the compass?

> **You:** U4 has a compass in it. How much does that 2 A disturb it? It comes
> back through the ground, from J1 to U5.

**Claude:** About as much as the Earth does. At U4 the two together make
45 µT, and the Earth's own field is 25 to 65 µT. /VIN itself is not the
problem, at 3.9 µT. The return current is, at 47 µT, most of it in the first
inner layer. It moves with the load, so a calibration at one load is wrong at
the next. I took the sensor to sit 0.5 mm above the board.

### Can I use fewer different parts?

> **You:** I'm having five of these built, and the assembler charges for every
> different part. Can some of them be the same?

**Claude:** Yes. Picking the resistors and capacitors for five boards together
costs 19.61; the cheapest part for each place by itself costs 48.92. The
difference is nearly all loading fees, which I took as 3.00 a part. One part
can often do for several places: all 14 of the 100 nF capacitors in 0603 can be
the same 50 V one. And where a part without a fee is good enough, it wins over
a cheaper one that has one.

Six capacitors are left out, because I could not read a value and a size for
them. The prices come from your local copy of the parts catalogue, dated 13
September, so check them before you order.

---

## Download and install

You need:

| | |
|---|---|
| **Claude Code** | the CLI, the desktop app or an IDE extension. The skill runs on your machine, beside your board files |
| **KiCad 7 or newer** | installed normally. The skill finds KiCad's bundled Python and `kicad-cli` by itself |
| **Python 3.10 or newer** | with `pip`. Validated on 3.13 |
| a Chromium-family browser | optional. Chrome, Edge or Brave turns the pictures into PNG; without one you get SVG |
| a C++ compiler | optional. Only routing and choosing microcontroller pins need one. On macOS, `xcode-select --install` |

### Get it from GitHub

The skill must end up in a folder called **`pcbreview`** inside your Claude
skills directory, because that is where it looks for itself. If you already
have an older copy there, move it aside first:

```bash
mv ~/.claude/skills/pcbreview ~/.claude/skills/pcbreview.old
```

**With git (recommended, so you can update with `git pull`).** Copy the
repository URL from the green **Code** button at the top of this page. The
repository is private, so you need access to it, and git will ask you to sign
in (`gh auth login` sets that up once).

```bash
git clone <repository URL> ~/.claude/skills/pcbreview
```

To update later:

```bash
git -C ~/.claude/skills/pcbreview pull
```

**Without git.** Click **Code → Download ZIP**. The archive unpacks to a
folder named after the repository and its branch, so rename it as you move it
into place:

```bash
unzip -q ~/Downloads/Claude-PCBReview-main.zip -d ~/.claude/skills && mv ~/.claude/skills/Claude-PCBReview-main ~/.claude/skills/pcbreview
```

**On Windows**, in PowerShell:

```powershell
git clone <repository URL> "$HOME\.claude\skills\pcbreview"
```

### Then install the dependencies and check the install

On macOS and Linux:

```bash
python3 -m pip install -r ~/.claude/skills/pcbreview/requirements.txt
```

```bash
cd ~/.claude/skills/pcbreview && python3 -m pytest tests/ -q
```

On Windows, in PowerShell:

```powershell
python -m pip install -r "$HOME\.claude\skills\pcbreview\requirements.txt"
```

```powershell
cd "$HOME\.claude\skills\pcbreview"; python -m pytest tests/ -q
```

A correct install prints **`1157 passed, 88 skipped`**, or `1152 passed, 93
skipped` if you have not installed the optional `pdfplumber`. Those 1157 need
no board of yours: they are closed-form physics (analytic limits, IPC-2152,
exact crosstalk identities, a Laplace solve against a rectangle) plus the
tool's own refusals. The skips are opt-in tests that run against a board *you*
register, plus a handful that want `pdfplumber`. Each skip says why in its own
message. See [tests/boards.py](tests/boards.py).

Start a new Claude Code session and the skill is available as `pcbreview`.

**Were you sent `pcbreview-skill.zip` instead?** That is the release archive
built by `packaging/build.py`. [INSTALL.md](INSTALL.md) walks through
installing it step by step on macOS, Linux and Windows, with fixes for the
errors people actually hit. To build one yourself, run
`python3 packaging/build.py`. It refuses to build if anything in the archive
identifies a board or an owner.

---

## How to use it

Ask Claude in your own words, and say where the board is:

> Review my layout in `~/boards/sensor/`.
>
> Is this routed properly? `~/boards/sensor/sensor.kicad_pcb`
>
> Will U3 overheat?
>
> Check the board against the schematic.
>
> I moved the clock and added a debug header. Did I break anything?
>
> Is there room to route `/DATA` to J4, and if not, what is in the way?
>
> Route the display bus again, tidier, and keep it off the ground layers.

Claude asks which fab stackup you ordered, runs the review, and comes back
with the findings grouped by cause, pictures of the copper they name, what it
could not check, the questions only you can answer, and a few things it could
do next. Answer the questions and it re-runs. For temperatures it asks for
datasheets.

**Not sure what to ask?** Ask Claude what it can do. It offers a list like
this one:

- Review a board end to end: layout and schematic together, with a picture of
  every problem
- Check a fab stackup against the fab's own impedance figures, and against the
  stackup saved in your KiCad file
- Voltage drop, via current and thermal maps for the power paths you name
- Junction temperatures from the datasheets you send
- Everything about one net, with a picture
- A picture of any net, part or area of the board
- Board, schematic and BOM compared
- What changed since the last review
- **What an edit did**: two versions side by side with the new copper outlined,
  ground lost, planes squeezed, and only the *new* KiCad messages
- Whether a clock will ring, and whether it needs its series resistor
- How wrong a current-sense chip reads because of its layout, in per cent
- How hot at each load, and for how long it can take the highest
- **Route a bus, or the whole board**, to goals you set
- Whether one more net can get through, and what blocks it if not
- Whether two stacked boards collide, and whether two copies on a panel are
  really identical
- Capacitor voltages, and fewer different parts to pay loading fees for
- Which microcontroller pins to use, before you route
- Turn down a check that doesn't apply to your design

### When you ask it to route

Say which nets, and what matters: "the SPI lines need ground beside them and
at most two vias each; the rest should just look tidy". Claude writes that
down as goals. The solver then tries by itself, and every try that falls short
shapes the next one. You get one of two answers:

- **Different solutions that all meet your goals**, drawn side by side with
  the board as it is now. Which one looks right is yours to say.
- **Or what stopped it**: the limit it missed, how close the best try came,
  and what your board manages today. Sometimes that is a limit worth relaxing,
  and sometimes one part in the way.

Every try is kept, the near misses included. So when you change your mind
about a limit, the tries that are already there are judged first, and the
answer may be back within a minute, as it was in
[the example above](#can-you-route-it-without-cutting-up-the-ground).

One bus takes a few minutes. A crowded whole board takes a quarter of an hour
or more, and may need a second go. When you like one, ask for it: you get
a copy of the KiCad project with that routing on it.

### What you hand over

| | | |
|---|---|---|
| the board | `.kicad_pcb` | required |
| the schematic | `.kicad_sch` | strongly recommended — without it, ground and differential pairs fall back to net-name guesses, and several checks cannot run at all |
| **the stackup** | the fab stackup code you ordered, or a screenshot of your fab's stackup/impedance table | **required.** Nothing else is accepted |
| datasheets | PDFs | for the parts it asks about, after the first run |
| the BOM | `.csv` | optional; compares what the assembler will build against the schematic |

Anything you say about which nets matter — "the firing channels are the ones
to watch" — Claude writes into a manifest so it survives the next run.

The same goes for what your power paths carry. Say "the servo rail pulls 6 A"
or "we may draw the connector's full rating", and Claude writes the pads and
currents into a power-path manifest; the review then reports each path's
voltage drop, how much current each via carries, and how hot the copper and
the board get — as a range over sealed, still-air and ventilated surroundings,
because that is where the real uncertainty lives.

### What comes back

Findings ranked by severity, each with the measurement, the derivation, and
what was assumed rather than measured. For anything that names a trace, a
rendered picture of that trace on the board — which matters most for the nets
KiCad auto-named, where "`Net-(C29-Pad2)` has a problem" is useless and a
picture is not.

**Every review comes with pictures, without asking:** the board, one for each
group of findings that share a cause, the worst findings on their own, and
temperature and current maps for any power path you have declared. They are
kept in your system's cache folder, not beside your board; ask Claude to keep
them in a `review/` folder if you want them.

A first review takes a minute or two on a four-layer board, pictures included,
and a few minutes on a large dense one; most of that is the field solver. It is
not hung. Declaring power paths adds about a minute or more, because each one
is a current and heat solve over the whole board.

**A second review is quicker.** The demo board took 116 s the first time and
78 s the second, or 130 s with its power path declared. Every cross-section
the solver computes is cached on disk and reused — across runs, and across boards built on
the same stackup, so the second board of a project starts warm. The cache holds
hashes and capacitance matrices and no geometry at all, which is why sharing it
is safe.

---

## How it works

KiCad's DRC already tells you what violates a design rule. This is not that,
and it does not reimplement it — where DRC is the right tool, it calls DRC.

What it does instead is **compute the physics**:

- a **2D electrostatic field solver** for the real routed cross-section, not a
  closed-form approximation of it, so an impedance answer accounts for solder
  mask, plane spacing, and the copper actually beside the trace;
- **crosstalk** from that solver's mutual capacitance and inductance, both
  same-layer and broadside — traces stacked on adjacent layers with nothing
  between them, which is the coupling people forget;
- **return paths**, by looking at the copper under the trace layer by layer,
  including what happens at every via;
- **current capacity** by eroding the conductor to find its narrowest real
  channel, rated by IPC-2152's measured chart, and a Laplace solve for a
  plane's true two-terminal resistance;
- **junction temperatures** from datasheet numbers you supply, plus how far
  your board is from the JEDEC card those numbers assume;
- **whether a line rings**, by sending the driver's edge down the net as it is
  routed, branches and vias included;
- **how wrong a current-sense chip reads**, from the resistance of the copper
  between where it taps and the shunt itself;
- **voltage drop, via current and board temperature** for the power paths you
  declare, from a DC current-flow solve through every layer and via at once
  and a heat model of the whole board, calibrated to IPC-2152's measured
  trace temperatures. Temperatures come back as a range over three kinds of
  surroundings, never as a single number.

**Routing** is computed too. All the nets look for their cheapest path at once,
and where two want the same spot it gets dearer for both until one goes round:
the method FPGA routers use. A track may not cut the ground under a fast signal
at any price. Lying beside another track is cheaper, and that is what holds a
bus together.

Every conclusion is computed in code — and so is **what gets reported**. Which
findings must appear in a review is a set of rules in `pcbreview/report/`, not
a judgement call, because two sessions given identical inputs once reported
different things. Claude's job is to ask you the questions the run raised,
write down the answers only you have, explain, and draw. It never eyeballs a
coordinate, it never steers a route by hand, and it never decides what to leave
out.

---

## Why you can trust it

### What it refuses to do

These are deliberate, and they are the reason to trust the rest.

**It refuses to run without a stackup.** Not KiCad's Board Setup — that is a
default nobody edits, and on real boards it has been wrong by more than 2x on
copper thickness and by 95–99% on dielectric heights (the demo above is one of
them). Everything KiCad shows you (length tuning, impedance hints, the 3D
view) is computed from those numbers. So it ships a **library of fab
stackups** — each one a transcription of a table a fab published, with its
provenance recorded — and picking the code you ordered is the whole
conversation. If yours is not in it, you send a screenshot and Claude
transcribes it. Either way the result is then **checked against the fab's own
impedance targets through the field solver** rather than trusted. If a digit
was misread, that check catches it.

**It never reads a thermal number out of a symbol field, and never follows a
datasheet URL found in one.** Measured across 782 symbols in eight real
designs: zero usable thermal fields, and two "datasheet" fields containing a
part number instead of a link. Thermal data comes from a PDF you hand over —
read by pattern-matching the datasheet's own tables first, and by Claude for
whatever those miss — and **every number carries the document and the page it
came from**. Any value Claude offers must also quote the line it read it out
of, and that quote is checked against that page, and against the symbol beside
it, before the value is kept. An unattributed thermal number is
indistinguishable from a guess.

**It does not claim EMC pass or fail.** Nothing here replaces a chamber.

**It does not decide what your nets are for.** It infers buses and rails from
manufacturer pin names, and a net it *cannot* classify keeps full severity —
custom symbols under-name their pins, so silence is not evidence that a net
does not matter. Where your judgement is needed the finding says so and names
the datum it wants. You tell Claude in a sentence, Claude records it, and that
record is the only thing that quietens anything.

**It never writes to your design.** Reading a board does not modify it, and a
test asserts the file's timestamp is unchanged. Routes are laid on a copy of
the project in a folder of its own, and the code that lays them refuses to open
the original. The only files it adds beside the board are small ones that
record what you told it: the stackup you chose, your answers about nets, the
currents your power paths carry, and the datasheet figures it read. Findings
are shown and then gone. If you want them kept, it offers to make a `review/`
folder beside your board — every run's data, yours to read, commit or delete.

### How it is checked

- **1,157 tests that need no board of yours**: closed-form physics, IPC-2152,
  exact crosstalk identities, a Laplace solve against a rectangle, current
  flow and heat spreading against their exact answers, a ringing line against
  the bounce diagram, invented boards whose answers can be worked out by hand,
  plus the tool's own refusals. Run them yourself; the count to expect is above.
- **The heat model is calibrated to measured data.** On IPC-2152's own test
  board (one trace, 1.78 mm, no planes, still air) its still-air temperatures
  land within 14% below to 19% above IPC-2152 across 54 outer-trace cases, and
  run hot — the safe side — on inner traces. Every current capacity is
  IPC-2152's chart too. An earlier version read a third too cool, against the
  older IPC-2221; the test that now pins it is in
  [tests/test_boardheat.py](tests/test_boardheat.py).
- **Every route is judged twice by code that did not find it**: against the true
  shapes of the copper, and then by KiCad's own DRC on the copy. Neither is a
  formality. An early version reported no crossings with nine of them, and it
  was KiCad that noticed vias drilled through tracks on a layer the router had
  not been told about.
- **[tests/mutation_check.py](tests/mutation_check.py)** breaks the contracts on
  purpose and checks that the tests notice.
- **[tests/validate_all_boards.py](tests/validate_all_boards.py)** re-measures
  every board you point it at against KiCad's own geometry engine. It borrows
  nothing from this code, so it is the strongest check available.
- **Every stackup is checked against the fab's own impedance figures** before
  it is used, as in the demo above: −2.0% and −3.0% against JLCPCB, whose
  calculator this solver is known to read about 1.5% below.
- **Every release is scanned before it is built.** `packaging/build.py` refuses
  to produce an archive that contains a board file or anything that names a
  board, a project or an owner.

### Honesty about coverage

Two checks ship having **never caught a fault on real hardware**. The
open-drain pull-up check has not met its case: across seven designs exactly one
pin was typed open-drain, and it had its pull-up. The crystal-loop placement
check has measured one real oscillator loop, and that one was within limits.
Both have synthetic tests. Shipping a check that has never seen its fault is
defensible; shipping one silently is not.

**No board it routed has been built.** Its routes pass KiCad's DRC and the
checks here, and that is all anybody can say about them yet. It does not move
parts, so a part in the way stays in the way. Copper you wanted wide gets the
width there is room for, and it tells you where that is less than you asked.
And on crowded boards the designer's own routing has often been the tidier one.

More generally: **a zero is not a pass unless the check had something to look
at.** Every check reports what it had to look at, and Claude tells you which
ones had nothing, as it did for crystals and decoupling loops in the demo. One
check went four boards before anyone noticed it was blind.

---

## Going deeper

- [SKILL.md](SKILL.md) — the instructions Claude follows, and
  [docs/skill/](docs/skill/) the topics it reads when it reaches them.
- [REFERENCE.md](REFERENCE.md) — how each module works, what it was validated
  against, and where every threshold came from. Read this before changing one.
- [INSTALL.md](INSTALL.md) — installing from the release archive, per platform,
  with troubleshooting.
- [tests/](tests/) — the validation, shipped in full and meant to be run and
  extended.
