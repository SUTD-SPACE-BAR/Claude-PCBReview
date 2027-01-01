# Asking the board something from Python

Read this before writing a line that touches `Board`.

## Going beyond the CLIs

The audit runs every layout check in one call and no measurement anywhere is
produced by you. But triage raises side questions — which nets carry pours,
was this pair detected — and those are answered in process:

```python
from pcbreview.model import Board
board = Board.from_kicad("board.kicad_pcb")     # the only loader you need
```

**Read `REFERENCE.md`'s *"The object model — a cheat-sheet"* before you write
the second line.** Every attribute name on `Board`, `Footprint`, `Pad`, `Track`,
`Via`, `Zone` and `Net` is in that table, along with the plausible-looking names
that do not exist. It is short. `fp.reference` cost one session three round
trips when `fp.ref` is in that table twice — and an `AttributeError` here looks
like a broken install rather than a typo.

`Board.from_kicad(path)` shells out to KiCad's own Python, caches the
extraction and returns a plain `Board`. There is no `Board.from_file`.

**Never `import pcbreview.extract`.** It imports `pcbnew` at module scope, so
it fails under every interpreter you will actually run — and the traceback,
`ModuleNotFoundError: No module named 'pcbnew'`, looks exactly like the
broken-install failure below while having a completely different cause.

`stackup.load_and_validate(path, board.copper_layers)` takes the **layer name
list**, not the board. Passing a `Board` raises `TypeError: object of type
'Board' has no len()` from inside `validate`, which says nothing useful.

## The names that are easy to get wrong

```python
from pcbreview.model import Board            # the only loader; never import extract
board = Board.from_kicad("board.kicad_pcb")
board.tracks / .vias / .pads / .zones / .footprints / .copper_layers / .outline
board.net(name_or_code); board.tracks_on_net(code); board.zone_fill(layer, net)
board.nets                                            # {code: Net} — the VALUES have .name
board.cropped((x0, y0, x1, y1))                       # one board of a panel
track.width_mm  track.length_mm  track.layer          # not .width
pad.ref  pad.number  pad.designator  pad.copper       # not .polygon, not .key
pad.pin_function  pad.pin_type                        # the symbol's own pin name and type
pad.opening("mask", "front")                          # or "paste", "back"
via.pos  via.drill_mm  via.width_on(layer)            # .pos is a plain TUPLE
fp.ref  fp.value  fp.pos  fp.body  fp.courtyard       # not .reference, not .x/.y
zone.fill_on(layer)  zone.forbids                     # what a rule area forbids; None = not extracted
from pcbreview.schematic import netlist               # no Schematic.from_kicad
pin.reference  pin.number  pin.name  pin.key          # not pin.ref
finding.title  finding.detail  finding.measurement    # not .message
from pcbreview import pipeline                        # discover() + review(), as `run` uses
result = pipeline.review_path("project/")             # .report .layout .schematic .project
from pcbreview import probe
probe.load("project/")                                # a Board with its stackup bound
probe.pour_names(board, x, y)                         # {layer: net poured there}
```
