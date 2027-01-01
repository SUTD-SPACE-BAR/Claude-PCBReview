# What did this edit change, and did it break anything?

Read this after every edit, and whenever there are two versions of one board.
It is the question that comes up most, and a review does not answer it: a review
looks at one board and lists what is wrong, not what *became* wrong.

```bash
# the old version is a file, a project folder, or a git revision
PYTHONPATH="$PCBREVIEW_HOME" python3 -m pcbreview.against project/ HEAD
PYTHONPATH="$PCBREVIEW_HOME" python3 -m pcbreview.against project/ ../before/ --net /CLK

# the same block, above a full review
PYTHONPATH="$PCBREVIEW_HOME" python3 -m pcbreview.run project/ --against HEAD
```

A revision is read with `git show` into a temporary folder. **Nothing is checked
out and nothing in the project is touched.** It costs two reviews, with KiCad
running beside them; `--no-review` and `--no-kicad` leave out the slow halves.

## What it prints, and how to read it

1. **What changed** — tracks, vias, pads, parts, pours, nets. Read this first: a
   change nobody meant is the commonest thing it finds. *Pads now on another net*
   once showed three capacitors that had moved to another supply together with the
   one pin that was meant to.
2. **Ground** — tracks and vias that were *not* touched and lost theirs to the ones
   that were. It says which tracks to look at; whether 0.4 mm matters is
   `return_path`'s verdict.
3. **Power pours that now resist more** — a track through a plane leaves it
   connected, so DRC is content while the current goes round. Without a power-path
   manifest the terminals are inferred, the same way on both boards, and it says so.
4. **KiCad** — only the NEW messages. "88 violations" says nothing on a board in
   progress; "two new, sixteen gone" does.
5. **Findings** — new, worse, better, gone. Matched by what they are about, so one
   whose number moved by a hundredth is not one gone and one new.
6. **Pictures** — before and after for each place that changed. **Show every one**,
   after looking at it. Somebody approves an edit by looking at it.

`NOT COMPARED` is not a pass. Say it.

Both boards are reviewed with the **new** project's stackup and manifests, so that
only the design differs.

## The parts of it, on their own

```bash
python3 -m pcbreview.boarddiff old.kicad_pcb new.kicad_pcb        # the list
python3 -m pcbreview.grounddiff old.kicad_pcb new.kicad_pcb --connector J5
python3 -m pcbreview.kicaddiff old.kicad_pcb new.kicad_pcb        # NEW messages, moved pins
python3 -m pcbreview.probe board.kicad_pcb 12.5,30                # what is here, on every layer
```

`--connector` also compares how far each signal contact is from a ground contact,
which a pin swap changes and nothing else shows.

**`probe` answers "is this layer really ground HERE?"** A layer that was ground by
intention carried battery copper at the spot in question. Ask the copper, not the
layer's name.
