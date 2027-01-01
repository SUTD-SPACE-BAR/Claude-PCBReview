---
name: pcbreview
description: Deterministic design review of KiCad PCB layouts and schematics. Use whenever the user asks to review, audit, or check a PCB — a `.kicad_pcb` or `.kicad_sch` file, a board's return paths, impedance, crosstalk, current capacity, voltage drop, board temperature, junction temperatures, decoupling placement, or board-versus-schematic parity. Also use after an edit to a board, to say what changed and whether it broke anything; to ask whether a clock will ring, whether a net can still be routed, to route nets or a whole board to stated goals, whether two stacked boards collide, or which microcontroller pins to use; and when the user shares a KiCad board and asks "what's wrong with this", "is this routed properly", "will this overheat", or "review my layout".
---

# pcbreview

**The tool computes and selects. You ask, show and explain.** Never re-derive a
conclusion it computed, never compute one it did not, never decide what appears in
the report, and never modify the user's board: nothing here writes to a design, and
you do not either. Routes are laid on a copy.

This file is the core. **The rest is in `docs/skill/`, beside this file. Read a
topic when you reach it, and not before.**

**Solving current or heat? Use `pcbreview.ampacity`, or `dcflow` and `boardheat`
from Python (`docs/skill/power.md`).** Do not write a solver.

## Find the tool, once

```bash
export PCBREVIEW_HOME="${PCBREVIEW_HOME:-$(ls -d "$HOME/.claude/skills/pcbreview" ".claude/skills/pcbreview" 2>/dev/null | head -1)}"; echo "$PCBREVIEW_HOME"
```

Then prefix **every** command with `PYTHONPATH="$PCBREVIEW_HOME"`: a fresh shell keeps
the directory and not the variables. `No module named 'pcbreview'` means that path is
empty or wrong, never a broken install. An empty line above, Windows, or two KiCads →
`docs/skill/trouble.md`.

## What did the user ask?

| they want | do | read |
|---|---|---|
| a review, or "what's wrong with this" | the flow below | `review.md`, first time in a session |
| **something about an edit** — two versions, "did I break anything" | `pcbreview.against <project> <old file, folder or git revision>` | `changes.md` |
| what a net carries, drops or heats; how hot at each load | `pcbreview.ampacity`, `pcbreview.heatlevels` | `power.md` |
| will a clock ring; how wrong is a sense chip; what is near a switching pour; the field at a magnetometer | `ringing`, `sense`, `noise`, `strayfield` | `signals.md` |
| **route these nets or the whole board**, another way, tidier, without cutting the ground | `pcbreview.autoroute`: set goals, it iterates | `routing.md` |
| can one more net get through; what is in the way | `pcbreview.router` | `routing.md` |
| one board of a panel; two copies the same; stacked boards; a footprint against its drawing | `run --region`, `twins`, `stackclash`, `landpattern` | `boards.md` |
| capacitor ratings, voltages, fewer different parts | `voltages`, `partmerge` | `parts.md` |
| which microcontroller pins, before routing | `pcbreview.pinassign` | `pins.md` |
| junction temperatures; they gave you a datasheet | `pcbreview.parts` | `thermal.md` |
| what one net is, everything about it | `pcbreview.audit board.kicad_pcb --net NAME`, and draw it | `review.md` |
| what is on every layer at one point | `pcbreview.probe board.kicad_pcb x,y` | `changes.md` |
| a picture of a net, a part or an area | `pcbreview.render` | `pictures.md` |
| "what can you do?" | show the menu | `review.md`, "Offer what else" |

If the ask is open and there is a board, do the review.

## The review

```bash
# 1. bind the fab's stackup. Show the user the list; THEY say which one was ordered
PYTHONPATH="$PCBREVIEW_HOME" python3 -m pcbreview.stackups project/
PYTHONPATH="$PCBREVIEW_HOME" python3 -m pcbreview.stackups project/ use JLC04161H-7628

# 2. the review: layout and schematic, selected by rule, with pictures
PYTHONPATH="$PCBREVIEW_HOME" python3 -m pcbreview.run project/ > review.txt 2>&1

# 3. datasheets → docs/skill/thermal.md
PYTHONPATH="$PCBREVIEW_HOME" python3 -m pcbreview.parts project/

# 4. ask the questions the run raised, and write down the answers
PYTHONPATH="$PCBREVIEW_HOME" python3 -m pcbreview.facts project/ \
  --declare "/FIRE_CH*=power,current=5.0,rise=60,note=igniter, ~1 s each" \
  --declare "+12V=power,voltage=12,vmax=14.4"

# 5. run again: the manifests are inputs
PYTHONPATH="$PCBREVIEW_HOME" python3 -m pcbreview.run project/ > review-2.txt 2>&1
```

**Take files in any order.** Put them in one folder and point the tool at the folder: it
reads each one to see what it is, and prints an `inputs` block saying what it decided.
Read that block; it is the only place a mis-routed file shows.

**Insist on the stackup.** Without one the run refuses, exits `1`, and names the shipped
ones that fit. Not KiCad's Board Setup, not a guess from the layer count, never
"assume 1.6 mm FR4". Nothing shipped fits → `docs/skill/stackup.md`.

**Push for the schematic.** Without it, ground and pairs are guessed from names, and the
placement, parity and circuit checks do not run.

If `<board>.*.yaml` files or a `review/` folder are already there, an earlier session
wrote them: read them, say you did, never regenerate one → `docs/skill/second-review.md`.

### Reading it

- **From the top, never through `tail`.** The inputs, the entry points and every critical
  are in the first lines.
- Section 1 is every critical and major, 2 every group of five or more by shared cause,
  **3 the checks that could not run**, 3b what was found and not measured, 4 KiCad's own
  DRC errors, 5 the assumptions. When section 1 is long, read 0, 2, 3, 3b, 4 and 5 first,
  then `grep` section 1 for the cause you are after.
- **A zero is only good when something was looked at.** `0 net(s) examined` is a blind
  check. Say *could not run*, never *passed*.
- Exit `0` reviewed, `1` reviewed and refused, `2` the command was not understood.

### Your part

1. **Show the pictures.** The run ends with a `PICTURES` list. Open each one, check that
   it shows what its caption says, and put it in front of the user beside its finding. A
   path in your reply is not showing it.
2. **Ask the questions** under `QUESTIONS FOR THE USER`, by net name, before you write
   conclusions. What a net carries, for how long, and what a part dissipates is in no
   file. Record each answer with `pcbreview.facts … --declare` → `docs/skill/intent.md`.
3. **Say what the findings have in common.** *"These 27 are all the +3V3/GND boundary;
   fixing it fixes all of them"*, with the list under it.
4. **Report all of it.** You decide order and words, never what is left out. A finding you
   think is insignificant is reported and called that.
5. **End with three to six offers** from this run: what each check that could not run
   needs, the question that would change the most, the net behind the worst finding.

## Rules that cost somebody something

- **Never invent an input.** Not a stackup, a thermal resistance, a height, a current. A
  datasheet is a PDF the user handed you; a link in a symbol field is not one.
- **Only the user lowers a severity**, by a declaration or a policy. You never do, and
  you say when one was in force.
- **A temperature is a bracket, not a number.** Name the environment, and say it has never
  been compared with a thermometer.
- **A limit on accuracy travels with the number.** Each tool prints what it does not
  model. Repeat it.
- **After every edit, compare before you review again** (`pcbreview.against`). KiCad's
  zone filler is not perfectly reproducible, so a number that moved by a hair may not be
  the edit.
- **No EMC pass or fail.** Nothing here replaces a chamber.
- Before writing Python against `Board`, read `docs/skill/code.md`. Before explaining a
  threshold or suggesting another, read `REFERENCE.md`.
