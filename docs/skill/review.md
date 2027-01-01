# Running a review, and reading it

Read this before the first review of a session. `SKILL.md` has the flow; this has what goes wrong in it.

## 0. Take the files in whatever order they arrive

**The user attaches things in the order that suits them, not in the order you
want them.** A board, a stackup code, three datasheets, a note about what the
firing channels do — all at once, in any order, some of it prose rather than a
file. That is the normal case.

**Never decide what a file is from its position in the message or from an
assumed convention.** A `.yaml` could be a stackup, a thermal manifest or a
net-intent manifest, and the top-level key says which (`layers:`, `parts:`,
`nets:`). A `.kicad_sch` handed over first is still the schematic.

You do not have to sort them out yourself. Put everything in one folder, point
the tool at the folder, and read the inputs card it prints — below.

## 1. Collect — and insist on the stackup

Ask for, in order of how much they change the answer:

| | |
|---|---|
| the board | `.kicad_pcb`. Required. |
| **the stackup** | **the fab stackup code they ordered** — `JLC04161H-7628`, and so on. If it is one this skill ships, that is the whole conversation. Otherwise a screenshot of the fab's stackup / impedance-calculator table. Required either way: the audit refuses without one. |
| the schematic | `.kicad_sch`, the root sheet. Without it, ground and differential pairs fall back to net-name guesses, six checks cannot run at all, and `pcbreview.parts` cannot attach a single datasheet to a designator. Push for it. |
| datasheets | PDFs. Drop them in the project folder; `pcbreview.parts` reads them. |
| the BOM | `.csv`, optional. |

**Put them in one folder and point the tool at the folder.** `pcbreview.run`,
`pcbreview.facts`, `pcbreview.parts` and `pcbreview.stackups` all take a
project directory and route what is in it by *reading* each file, so a `.yaml`
lands in the right slot whatever it is called and a `production/` folder full
of CSVs does not turn into three BOMs. The run prints what it decided, every
time:

```
inputs
  board      board.kicad_pcb
  stackup    board.stackup.yaml
  schematic  board.kicad_sch
  BOM        bom.csv
  datasheet  C1234567.pdf
  note: 2 other .csv file(s) were left alone (designators.csv, positions.csv)
```

**Read that block.** It is the one place a mis-routed file shows up, and a
silent reassignment would be worse than a refusal. Two files claiming the same
slot is refused by name rather than guessed at.

**Prose is an input too.** "The firing channels fire for about a second" and
"the 5 V rail feeds the actuators" are facts no file carries and no geometry
implies. They belong in the net-intent manifest — `pcbreview.facts --declare`
writes it — not only in your reply.

**Insist on the stackup and do not work around its absence.** Not KiCad's
Board Setup — that is an unedited default, and on real boards it has been
wrong by over 2x on copper thickness and 95–99% on dielectric heights. Not a
guess from the layer count. Not "assume 1.6 mm FR4". The refusal is the
feature: every impedance, coupling and return-path number depends on real
dielectric heights, and without them the report would be confident nonsense
rather than obviously absent.

## 3. Run the review — one command, both entry points

```bash
PYTHONPATH="$PCBREVIEW_HOME" python3 -m pcbreview.run project/ > review.txt 2>&1
```

**This is the whole review.** It runs the layout audit *and* the schematic
audit — they check disjoint things and neither runs the other's checks — then
applies the user's severity policy and prints the selection. The report's
section 0 states, in the one place a reader cannot miss, whether each entry
point ran: a review that stays silent about the schematic reads as saying the
schematic is clean, and one board shipped with `/SCL` and `/SDA` each driven by
two output pins because of exactly that.

**It writes nothing** unless you ask it to, and it reads `<board>.stackup.yaml`,
`<board>.thermal.yaml`, `<board>.netintent.yaml`, `<board>.severity.yaml` and
the BOM from beside the board.

Exit codes, and they are load-bearing:

| | |
|---|---|
| `0` | reviewed |
| `1` | **reviewed and refused** — Gate 1, a board that cannot be read. A correct outcome; the message says what to do. Do not "fix" the board over one |
| `2` | the command was not understood — a bad path, a bad flag |

### Reading a big one

The report starts with a `CONTENTS` block giving each section's size, so you
know what you have before scrolling it. On a dense board it is genuinely large
— one four-layer board selects **278 findings into section 1 and 11 groups into
section 2**, and section 1 alone is 1 800 lines.

Those 278 are 11 facts repeated. So on any board where section 1 runs past
about forty:

1. read **section 0** (what ran), **section 2** (the causes), and
   **sections 3, 3b, 4 and 5** — that is the whole shape of the review and it
   is a few hundred lines;
2. read the **render floor** and the **questions**;
3. then `grep` section 1 for the cause you are chasing, rather than reading it
   through.

**You still report all of it.** Grepping is how you read the file, not a
licence to leave findings out — lead with the cause and list its consequences
in full, exactly as section 2 does. `--problems` prints the same findings
grouped by cause and by check if you want that shape without the report around
it.

A line that several findings repeat, a basis or an assumption, is printed once, under
**NOTES** before section 1, and the findings name its letter: `notes b, d`. It is part of
each of them: when you quote a finding, quote the note that limits it too. In section 2 a
finding that is in section 1 is its title and *(in full in 1)*.

### Never pipe it through `tail`

**The head of the output is the part you cannot afford to lose.** The inputs
card, the entry-point states and every `critical` are in the first forty lines,
because the report is printed in rule order. Two outside sessions piped the
older command through `tail` and one was a step from reporting "no criticals"
on a board that has one. Redirect to a file and read it from the top;
`head -80 review.txt` is the right first look.

### What it costs

**Usually a minute or two; the field solver is most of it.** Measured: 39 s for
an 87 × 82 mm 4-layer board with 1033 tracks; well under a minute for a
185 × 59 mm 4-layer with 1045 tracks. One pathological case exists — a
37 × 23 mm *two-layer* board with 325 tracks took 125 s, because a 2-layer
board has no plane between its two signal layers and every net couples to every
other. **Do not background the first run.** The pictures add about half a
minute: 27 of them took 30 s on a 140 x 45 mm four-layer board, most of it one
browser screenshot each. That board takes 116 s the first time with everything,
78 s the second, and 46 s the second time without pictures.

**A second run is much cheaper — but only the solving is.** Every cross-section
the solver computes is cached on disk, keyed by a hash of the geometry, the
solver's own source and the numeric library versions, so a re-run of an
unchanged board reuses almost every solve. Measured 3–5x faster where solving is
all there is, and 1.5x on a dense board with its pictures. The cache is
shared between boards on the same stackup, so the second board of a project
starts warm. It holds `sha256 -> capacitance matrices` and no geometry at all,
which is why sharing it is safe.

What is *not* cached is the geometry walk, KiCad's DRC and the parity and
placement checks — seconds, not minutes, but not zero. **So the second run is
cheap, not free.** Re-run after the user answers something, not to re-read
something you already have in `review.txt`.

`--no-solve-cache` turns the cache off for a run. `--verify-cache` re-solves
everything the cache served and exits non-zero if any of it disagrees; use it
if you ever have cause to doubt a number, and never routinely.

### The older commands, and when to drop to them

`pcbreview.run` replaced a three-command flow — a grouped triage pass, an
`--all` coverage pass, and a separate schematic audit — and you should not go
back to it. Everything those three printed is in the one report, selected by
rule instead of by judgement.

Drop to `pcbreview.audit` when the question is narrower than a review:

```bash
python3 -m pcbreview.audit board.kicad_pcb --net "/FIRE_CH1_DRAIN"   # one net
python3 -m pcbreview.audit board.kicad_pcb --all                      # every info finding
python3 -m pcbreview.audit board.kicad_pcb --grouped --review         # and record the run
```

**`--all` and `--grouped` are two passes, never one command.** `--all` adds
every `info`, and on a real board most `info` findings are coverage statements
— so `--all --grouped` produces a grouped view that is mostly `[INFO]` headings
and buries the thing you were grouping to find. `--help` says so too; one
session ran the audit three times before working it out.

`--review` writes a `review/` folder beside the board and is how you get
run-to-run comparison (`N resolved, N new, N changed severity`). If the board
is in a git repository, offer to add `review/` to `.gitignore`.

**Run `pcbreview.schematic_audit` bare. `--report` emits no findings at all** —
it is a descriptive dump and is useful for reading a design, not for reviewing
it. Two outside sessions ran `--report`, searched its output for a findings
section, found none, and one was a step from reporting the schematic as clean.

## 4. What the report already decided — and what is left for you

Two Opus 5 sessions reviewed the same board with the same prompt and the same
datasheet, and reported **different things**. The engine did not vary — same
inputs give byte-identical findings, and that is tested. The *selection* did,
because nothing constrained it.

That selection is now code. `pcbreview/report/generate.py` implements these
rules and `pcbreview.run` prints the result, so **there is no triage left to do
by hand**:

| section | what is in it |
|---|---|
| 0 | **both entry points**, each with whether it ran and over what. A schematic that was not reviewed is a reported state with a reason, never an omission |
| 1 | **every `critical` and every `major`.** No exceptions and no summarising away |
| 2 | **every group of 5 or more**, by shared cause, each heading followed by *every* finding under it |
| 3 | **every check with zero coverage**, rendered as *could not run*. `impedance … (1 fab target(s), 0 net(s) examined)` is a blind check, not a clean one |
| 3b | **every found/measured pair that disagrees.** A non-zero count can mean "did not look", and it is far harder to spot because the number reads as evidence. One board reported `esd_clamps: 11` and no findings while thirteen of its fourteen clamped lines had never been compared |
| 4 | **every DRC error**, from KiCad's own rule engine — rule types *and* violation counts, because one rule type can carry fourteen violations |
| 5 | **every assumption the run made** |
| render floor | the largest group, plus every net a `critical` or `major` names |

Every section prints even when it is empty, and that is deliberate: *"no check
was blind"* is a result, and a missing section is indistinguishable from a rule
that never ran. A `rule trace:` line at the bottom says how many items each rule
contributed, so you can see that rule 3b found nothing rather than was not run.

**Report all of it.** Judgement decides **order and prose** — what to lead
with, what to explain, what to recommend. It does not decide what appears. If
you leave something out, you have made the review unrepeatable again, and the
generator existing has bought nothing.

**If you think a finding is insignificant, say so *and* report it.** That is
what section 1 means by no exceptions.

### The three things a program cannot do, which are your job

1. **Ask the questions the run raised.** Every finding carries `intent_needed`
   — the datum that would settle its severity — and `run` prints them
   deduplicated, with the evidence attached, under `QUESTIONS FOR THE USER`.
   **That block is your worklist.** `intent.md` is how the
   answers get written down.
2. **Supply the numbers only the designer has.** What a net actually carries,
   for how long, and what a part actually dissipates. None of these is in any
   file and no measurement produces them.
3. **Say what the findings have in common.** *"These 27 findings are all the
   +3V3/GND reference boundary; fixing it fixes all of them"* is the sentence
   the user needs, and the list under it is what lets them check you. The
   grouping key is a shared **measurement**, not a shared explanation — writing
   the explanation is "Explain", below.

`--problems` prints the same findings a second way, grouped by cause and by
check, which is the shape a fix list wants. Use it when the user asks *"what do
I change first"*; the report itself is in rule order, which is right for *"is
this the same review as yesterday"* and wrong for that question.

## Everything about one net, in one command

When the conversation turns to a particular net — and it always does — this is
the artefact:

```bash
PYTHONPATH="$PCBREVIEW_HOME" python3 -m pcbreview.audit board.kicad_pcb --net "/FIRE_CH1_DRAIN"
```

Widths and lengths per layer with each one's ampacity, the weakest stretch **by
capacity rather than by width**, via count and barrel ampacity, poured area per
layer, every pad **in the user's own designators** (`J8.1, J9.1, JP3.2`), and
every finding that names the net. Nothing in it is a new measurement; the value
is that it arrives together. Do not assemble this by hand. **Draw the net as
well** and show both — the user asked about copper, so show them the copper.

## 5. Explain

Every finding already carries `basis` (what was computed, from what geometry),
`assumption` (anything taken rather than measured) and `intent_needed` (the
datum that would settle its severity). Your job is to turn those into prose
and a recommendation — not to re-derive the conclusion.

Lead with what the user should act on. A ranked list is not a report. Put each
picture beside the cause it shows, as `pictures.md` says.

**End every report with what you can do next** — three to six offers chosen
from this run, as "Offer what else you can do" describes. Every check that
could not run is one: the datasheets that would give temperatures, the
currents that would give thermal maps, the BOM that would give assembler
parity.

## Offer what else you can do

Most users do not know what this can check, so they ask for less than it can
give. Offer, as suggestions, at two moments.

**When the user's ask is open** — "can you help with my PCB?", "what can you
do?", a board with no question attached — show the menu below before anything
else, then ask for the board and the stackup it was ordered on. Show the whole
list once; keep each line to what the user would *get*, not which command
gives it:

- **Review a board end to end** — layout and schematic together: return
  paths, impedance, crosstalk, current capacity, placement, board against
  schematic, and KiCad's own DRC, with a picture of every problem
- **Check a fab stackup** against the fab's own impedance figures, and against
  the stackup saved in your KiCad file
- **Voltage drop, via current and thermal maps** for the power paths you name,
  at the currents you give
- **Junction temperatures** from the datasheets you send, each figure cited to
  its page
- **Everything about one net** — widths, current capacity, vias, every finding
  on it — with a picture
- **A picture of any net, part or area** of the board
- **Board, schematic and BOM compared**, so what the assembler builds matches
  what you drew
- **What changed since the last review** — fixed, new, and changed severity
- **What an edit did** — two versions side by side with the new copper outlined,
  ground lost, power pours squeezed, and only the *new* KiCad messages
- **Will this clock ring, and does it need its resistor**
- **How wrong a current-sense chip reads** because of its layout, in per cent
- **How hot at each load, and for how long** it can take the highest one
- **Can this net still be routed, and if not, what is in the way**
- **Do two stacked boards collide**, and are two copies on a panel identical
- **Capacitor voltages, and merging parts** to save an assembler's fees
- **Which microcontroller pins to use**, before routing starts
- **Turn down a check** that does not apply to your design, on the record

**After every report**, end with three to six offers chosen from *this* run —
not the whole menu again. In order of how much they would add:

1. each check under *could not run*, as the thing that would unblock it
   (`thermal` → "send the datasheets for U3, U7 and Q2 and I'll give junction
   temperatures"; `power_path` → "tell me what the battery and servo rails
   carry and I'll map the drop and the heat"; `bom_parity` → "add the BOM");
2. the question that would change the most severities, asked as an offer;
3. "everything about" the net behind the worst finding, with its picture;
4. keeping the report and pictures in a `review/` folder beside the board, if
   there is not one already — and, if there is, what changed since last time.

Suggestions are offers, not a to-do list the user must answer, and they never
replace reporting what the run found.

## Rules that are not obvious and that you will otherwise get wrong

**The report is the artefact of record; your prose sits above it.** The order
`pcbreview.run` prints in is *rule* order, which is right for *"is this the
same review as it was yesterday"* and wrong for *"what do I change first"*. So
lead with the cause and the recommendation, and put the report under it — do
not reorder or abridge the report itself.

**One run, not three.** The old flow was a triage pass, a coverage pass and a
schematic audit; `pcbreview.run` is all three and it selects. Re-run when an
*input* changed — a manifest was written, the user answered something, the
board moved — and not to re-read something already in `review.txt`.

**Exit code `1` is a refusal, not a crash.** Gate 1 refusing a board with no
stackup is the feature working. `2` means the command was not understood. Read
stderr before deciding a board is broken.

**Read the coverage line before reporting a zero.** Every check says what it
had to look at, and each coverage line carries the number that makes a zero
readable: `impedance … (1 fab target(s), 0 net(s) examined)` means one target
was loaded and no net matched it — a blind check, not a pass. `differential_
pair … (0 pair(s) found …)` likewise. If coverage is zero, say the check could
not run, not that it passed.

**`verify` names which field it thinks you misread.** A failing impedance
target now prints `this residual is consistent with: …` — the single-field
perturbations that would reconcile it, including a flip of `kind` and of
`is_coplanar`, which no width or gap correction reaches. More than one usually
reconciles, which is itself the answer: go back to the screenshot rather than
applying the first one.

**Report `intent_needed` as a question to the user, not as a caveat to bury.**
When a finding says its severity depends on what a net is for, ask. A correct
measurement whose significance is nil is worse than no measurement, because it
costs the user attention. And when they answer, write it into the net-intent
manifest (see above) rather than only into your reply.

**`board_state: 0 findings` is not a clean board.** It measures connectivity
and file state. Rule violations — clearance, courtyard, silkscreen,
hole-to-hole — are the separate `drc` check, which reports KiCad's own engine.
Read both. A board with nothing unconnected and six DRC errors is a real and
common shape, and two of those errors were pads 0.11 mm apart on a switching
node.

**`render` is also the right way to get any picture of this board** — not just
findings. Do not hand-roll a `kicad-cli` SVG export: its default scale is
3.78 px/mm, so a 37 mm board comes out 140 px wide and you will end up
rewriting the width/height attributes and driving headless Chrome yourself.
`render` has done all of that. `--caption` carries the explanation and
`--layers` restricts the drawing; both are in the filename digest, so two
renders never overwrite each other.

**Never quote the item description from a `board_state` finding.** KiCad names
one of the two items either side of a missing connection and *which one varies
between identical runs*. Net names and per-net counts are stable; item text is
not. Quote the nets and counts.

**Re-run before believing that a number changed.** KiCad's zone filler is not
perfectly reproducible — roughly one run in five, some pours polygonise
differently in the last few decimals. If a value moved and nothing you did
should have moved it, run it again.

**`check_crystal_loop` has never caught a bad oscillator loop.** It has measured
one real crystal with its two load capacitors, and that loop was within limits.
A 3-pin ceramic resonator with *integrated* load capacitors has its own
measurement path (terminal lengths, their mismatch, and the centre ground pad's
distance to a plane via) and its own thresholds — and those thresholds are
judgement, stated as such on the finding.

**`check_missing_pullups` has never fired at all** — one open-drain pin across
seven designs, and it had its pull-up.

If either fires, say plainly that it is the first time this check has seen this
case on real hardware, and that the finding deserves a human's eye.

**A candidate that produces no finding at all is now impossible in
`placement`.** Every path out of `crystal_loop`, `kelvin_sense`, `esd_position`
and `regulator_feedback` emits something — a measurement, a "measured and
within limits", or a "NOT measured" naming the reason and what that reason is
normally expected for.

This started with crystals, where `crystals=1` read as proof the check had run
when it had silently declined. Auditing the other three by tracing which
`continue`s actually execute on five real boards found worse: one board
reported **`esd_clamps: 11` and no findings at all** while thirteen of its
fourteen clamped lines had never been compared — no connector pad sat on them,
so "is the clamp upstream of what it protects" had no answer. Read the
`_measured` count beside every count; where they differ, something was found
and not measured.

**Beware the reverse, too:** an `info` reading "measured, within limits" is a
positive statement that the check ran and found nothing wrong. It is not
filler, and it is the only thing distinguishing a clean result from a skipped
one.

**Do not claim EMC pass or fail.** Nothing here replaces a chamber. Crosstalk
and coupling numbers are a ranking of what to look at.

**Do not modify the user's board.** Nothing in the tool writes to a
`.kicad_pcb` and you should not either. Recommend changes; do not make them.

## What the checks are

Thirty-six, over three entry points. `python3 -m pcbreview.audit` needs a
stackup; the schematic entry point never touches that gate.

**Layout** — `board_state`, `drc` (KiCad's own rule engine, reported not
reimplemented), `stackup_mismatch`, `panelisation`, `impedance`,
`return_path`, `reference_split`, `layer_transition`, `differential_pair`,
`crosstalk`, `broadside`, `noisy_pour` (signals near a pour that switches),
`conductor_neck`, `current_capacity`, `heat_path`,
`power_path` (needs `<board>.powerpaths.yaml`), `thermal`, `parity`,
`bom_parity`, `placement`.

**Schematic** — `pin_type_coverage`, `unconnected_power_pin`, `floating_pin`,
`output_conflict`, `missing_pullup`, `decoupling`, `dnp_dependency`,
`field_hygiene`, `raised_ground` (a chip above a shunt whose timing parts are
not), `component_voltage` (needs the supplies' voltages to say much),
`supply_off` (needs `switched: true` on a supply), `gate_follower` (an N-channel
transistor on the high side, its gate on a logic pin: the load gets 1 to 2 V).

**Placement** (needs board *and* schematic) — `decoupling_loop`,
`regulator_feedback`, `kelvin_sense`, `esd_position`, `crystal_loop`.

Six things that were reworded because they misled somebody:

- **`kelvin_sense` is ranked by the error in per cent**, not by distance. When
  the shunt's value does not read as a resistance it falls back to distance and
  says so; a distance is not an error.
- **`crosstalk` gives two figures**, "2.8%, about 5.6% at a chip input". The
  first assumes a matched line; an ordinary input is open and sees twice as much.
  Quote the second for a chip. Its first finding is the worst over *every* net,
  against the user's own limit when there is one (`intent.md`).
- **`differential_pair` needs evidence of a line**: `D+`/`D-`, `CANH`/`CANL`,
  `TXP`/`TXN`, or nets the designer named as a pair on matching pins. Pins that
  only look alike are listed as *not judged*. If one is a real pair, record it.
- **Power nets are set apart** from `impedance` and `reference_split`, by name
  and count, never silently.
- **A gate drive returns to its transistor's source.** Over its own switch-node
  pour it is where it belongs, and the finding says that at `info`.
- **"The same in both copies"** marks a finding that a repeated block has twice.
  Report it once, with both places. A finding in *one* copy only means the copies
  differ, which is worth saying.

`REFERENCE.md` says what each one measures, what it was validated against, and
where its thresholds came from. Read it before you explain a threshold to the
user, and before you ever suggest changing one.

## Files you write, and files you never ask the user to write

You cause all of these to be written, and mostly by running a command rather
than by authoring YAML. **The user never edits one.**

| file | written by | from |
|---|---|---|
| `<board>.stackup.yaml` | `pcbreview.stackups … use CODE`, or `stackup_cli transcribe` | the fab's published table |
| `<board>.thermal.yaml` | `pcbreview.parts … --write` | the PDFs they supply, what you `--read` out of them, plus your `--watts` |
| `<board>.datasheets.yaml` | `pcbreview.parts … --attach` | which document belongs to which part, where the filename does not say |
| `<board>.netintent.yaml` | `pcbreview.facts … --declare` | what they say about which nets matter |
| `<board>.powerpaths.yaml` | you, from `pcbreview.ampacity … --template`, then `--validate` | which pads each current runs between, how much, for how long, and where the board sits |
| `<board>.severity.yaml` | by hand, rarely | the user asking for a check to be re-levelled or ignored |
| `<board>.levels.yaml` | you, from `pcbreview.heatlevels … --template` | watts per part at each load |

**Prefer the command to hand-authoring in every case.** Each of those writers
validates through the engine's own loader before the file lands, keeps a copy
of anything hand-written, and refuses the specific mistake that is silent when
made by hand — a stackup that does not describe this board, a thermal entry the
audit would reject, a net-intent declaration matching nothing.

The BOM `<board>.csv` is the one file they produce — it is whatever their
KiCad exporter or fabrication toolkit already emits, and it is compared
against the schematic as a third opinion.
