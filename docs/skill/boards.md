# Panels, stacks, copies and footprints

Read this when there is more than one board in the question, or when a footprint has
to be held against its drawing.

## One board of a panel

```bash
PYTHONPATH="$PCBREVIEW_HOME" python3 -m pcbreview.run project/ --region 0,0,50,40
```

Reviews only what is in the box, in board millimetres: its copper, its parts, KiCad's
messages with a position inside it. The schematic review still covers the whole
schematic, and the report says so. `--region` works with `--against` too.

## Are two copies really the same?

```bash
PYTHONPATH="$PCBREVIEW_HOME" python3 -m pcbreview.twins panel.kicad_pcb \
  --box 5,5,45,30 --shift 50,0
```

A fab charges for each different design on a panel, and two copies drift apart
whenever one is edited. This compares every copper, mask, paste and silkscreen layer
and every hole, as finished shapes. The saved zone fills are what is compared, so the
board has to be refilled and saved first. Exit 0 is identical.

Two copies set edge to edge are often turned: add `--turn 180`, about the box's own
centre, before the shift.

A repeated block in a *review* needs nothing from you: findings that are the same in
each copy say so.

## Do two stacked boards collide?

```bash
PYTHONPATH="$PCBREVIEW_HOME" python3 -m pcbreview.stackclash lower.kicad_pcb upper.kicad_pcb --template
PYTHONPATH="$PCBREVIEW_HOME" python3 -m pcbreview.stackclash lower.kicad_pcb upper.kicad_pcb --stack stack.yaml
```

KiCad checks one board at a time. The template lists every footprint that needs a
height. **Heights are maximum heights from the parts' own drawings.** KiCad has none, so
ask for the ones you cannot read, and never estimate one: a part with no height is
listed as not checked, which is the honest state. A part is its drawn body, or the box
around its pads when the footprint draws none; those are named. On a panel give each
board its box; the scrap between them is inside the outline, so a board that is not a
rectangle needs several: `lower_box: [[0, 0, 40, 20], [40, 0, 55, 8]]`.

## Does a footprint match the maker's drawing?

```bash
PYTHONPATH="$PCBREVIEW_HOME" python3 -m pcbreview.landpattern board.kicad_pcb J3
```

Prints pad, mask opening, paste opening, pitch and span the way a drawing dimensions
them. Then **open the drawing yourself and compare**, line by line. The two that get
missed are a mask that must cover part of a pad, so solder cannot wick into a
fine-pitch contact, and a span measured to pad centres in one and edges in the other.
Write the drawing's numbers in a file and `--drawing` compares them.

Offer this for every fine-pitch connector and every part with a home-made footprint.
