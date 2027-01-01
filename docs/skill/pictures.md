# Pictures

Every run draws them, and you show them. Read this when you draw one yourself, or when one does not show what its caption says.

## Pictures — every run draws them, and you show them

**`pcbreview.run` draws the review's pictures itself**, after the report, and
ends its output with a `PICTURES` block listing each file in the order to show
it. What it draws, chosen by code like everything else in the report
(`pictures.py`):

1. **the board** — top copper, whole, so every crop after it has a context;
2. **one picture per group of five or more**, from the group's most severe
   member that has copper to draw. Its note says how many findings it stands
   for;
3. **every `critical`, then every `major`** outside those groups, up to twelve.
   The rest are counted, never dropped silently;
4. **a temperature map per scenario and a current map per path**, whenever a
   power-path manifest is declared.

**Show every one of them to the user, beside the finding it illustrates.** Use
whatever your harness gives you for putting a file in front of the user — a
send-file or attachment tool if you have one; otherwise a Markdown image with
the full path, `![caption](/full/path/02-group-return_path.png)`, and the path
itself. "Pictures were written to a folder" is not showing them.

**Look at each picture yourself before you describe it.** Open the PNG. If it
does not show what its caption claims — a highlight off the edge of the crop,
a map that is all one colour — say so and draw a better one; never describe the
picture you expected.

They go to the OS cache, one folder per board, emptied at the start of each
run so a picture of an older revision can never be shown as this one. Nothing
is written beside the board. `--pictures review/img` keeps them where the user
wants them; `--no-pictures` is for when the user asks for text only.

**Then draw what the conversation needs.** The run draws the picture of each
cause; you draw the rest — the net the user asks about, a finding you explain
that has no picture yet, a part they point at. Do not hand-render every
finding: a dense board has three hundred, and that is minutes spent on
pictures nobody looks at. The report's **render floor** (the largest group,
plus every net a `critical` or a `major` names) is the minimum you should be
able to show on request.

```bash
PYTHONPATH="$PCBREVIEW_HOME" python3 -m pcbreview.render board.kicad_pcb out/ NET_NAME [NET_NAME…] \
  --caption "what this picture shows" --layers F.Cu,In1.Cu
```

`--caption` prints in a band **above** the image, outside the crop, and is
where the explanation goes — it wraps to as many lines as it needs, so write a
sentence.
`--layers` restricts the drawing. Output filenames are built from every net's
leaf name plus a digest covering the nets, the layers, the caption and the
region, so two renders never overwrite each other.

**A named net's pours are tinted in its colour.** Without that nobody can tell
from one picture whether the pour around a track is ground or the battery.
`--no-pours` draws tracks, vias and pads only.

**To show an edit, draw both versions:**

```bash
PYTHONPATH="$PCBREVIEW_HOME" python3 -m pcbreview.render new.kicad_pcb out/ NET \
  --against old.kicad_pcb --layers F.Cu --caption "what the edit was for"
```

Before on the left, after on the right, the same crop and colours, and red
around everything new, changed or gone. With no region the crop is everything
that changed. `changes.md` has the whole comparison, which draws these itself.

**A finding that names no net can be drawn too, by region:**

```bash
PYTHONPATH="$PCBREVIEW_HOME" python3 -m pcbreview.render board.kicad_pcb out/ \
  --around 367,42,12 --layers F.Cu,In1.Cu,In2.Cu \
  --caption "the +BATT plane necks to 0.755 mm2 of copper here, carrying 26 A"
```

`--around x,y,r` and `--bbox x0,y0,x1,y1` crop to a box in board millimetres
instead of to a net's copper, so `thermal`, `placement` and `stackup_mismatch`
— which name no net and are precisely the findings that most want a picture —
are no longer unillustratable. A finding's `location` is the natural centre.
You may name nets **as well**, in which case they are still highlighted and
only the crop changes; with no net named nothing is dimmed, because dimming
exists to make a highlight stand out and there is none.

`render_finding` still refuses a netless finding by default — pass `radius_mm=`
to crop around its `location` instead. The refusal is deliberate: guessing a
crop scale for someone else's board is the kind of invented number this project
refuses, so you have to say how much of the board to show. The run lists those
findings under *not drawn* for the same reason; if one is a `critical` or a
`major` and carries a `location`, choose the region and draw it with
`--around`.

**Rendering matters most for the nets nobody named.** A board is full of
`Net-(U1-USB_D+)`, `Net-(R12-Pad2)`, `Net-(C29-Pad2)`. Telling a user
"`Net-(C29-Pad2)` has a problem" is useless. Showing them the trace is not.
That is the strongest reason the renderer exists — do not skip it because a
net "has no real name".
