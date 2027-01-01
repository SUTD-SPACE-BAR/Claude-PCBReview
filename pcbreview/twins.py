"""Are two copies of a block on one board really the same?

    python -m pcbreview.twins <board.kicad_pcb> --box 5,5,45,30 --shift 50,0
    python -m pcbreview.twins <board.kicad_pcb> --box 5,5,45,30 --shift 0,26 --turn 180

A fab charges for each *different* design on a panel, and two copies drift apart
whenever one of them is edited. After every edit to one module somebody had to
prove that the other was still the same, and neither DRC nor the netlist can
say it: both copies are legal, and both match the schematic.

This moves the first box by `--shift`, after turning it about its own centre by
`--turn` (two modules set edge to edge are usually turned 180 degrees, so that
their connectors face outwards), and compares every copper, mask, paste
and silkscreen layer and every hole, **as finished shapes** — pours filled,
openings grown. Differences thinner than 2 um are how two arcs were rounded and
are ignored. Reference and value texts are left out: two copies are called
U3 and U7.

The comparison itself runs on KiCad's Python (`twins_kicad.py`), because it
needs layers the extraction does not carry.
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

from pcbreview.model import BoardError, find_kicad_python
from pcbreview.probe import parse_box, parse_point

TIMEOUT_S = 300.0
#: A layer differs when more than this is left after the slivers are gone.
AREA_MM2 = 1e-6


@dataclass
class Twins:
    layers: list[dict]
    holes: tuple[int, int]
    holes_different: list[dict]

    @property
    def different_layers(self) -> list[dict]:
        return [l for l in self.layers if l["different_mm2"] > AREA_MM2]

    @property
    def identical(self) -> bool:
        return not self.different_layers and not self.holes_different

    @property
    def empty(self) -> bool:
        """Nothing in either box, which is a wrong box and not a match."""
        return not any(l["mm2"] for l in self.layers) and self.holes == (0, 0)


def compare(board_path, first, shift, kicad_python: str | None = None,
            turn: float = 0.0) -> Twins:
    """Compare the box `first` with itself moved by `shift`, in mm, and turned
    by `turn` degrees, counter-clockwise as KiCad counts."""
    if turn % 90:
        raise ValueError("--turn takes 0, 90, 180 or 270")
    board_path = Path(board_path)
    if not board_path.exists():
        raise BoardError(f"board not found: {board_path}")
    script = Path(__file__).with_name("twins_kicad.py")
    with tempfile.TemporaryDirectory(prefix="pcbreview-twins-") as directory:
        out = Path(directory) / "twins.json"
        done = subprocess.run(
            [find_kicad_python(kicad_python), str(script), str(board_path),
             ",".join(map(str, first)), ",".join(map(str, shift)), str(out),
             str(int(turn) % 360)],
            capture_output=True, text=True, timeout=TIMEOUT_S)
        if done.returncode or not out.exists():
            raise BoardError(f"KiCad could not compare {board_path.name}:\n"
                             f"{done.stderr.strip()}")
        data = json.loads(out.read_text(encoding="utf-8"))
    return Twins(data["layers"], tuple(data["holes"]), data["holes_different"])


def text(result: Twins, places: int = 5) -> str:
    if result.empty:
        return ("NOTHING COMPARED — neither box has copper, mask or a hole in "
                "it. Check --box and --shift")
    out = ["IDENTICAL" if result.identical else "NOT IDENTICAL",
           f"  {'layer':14s} {'in the box':>12s} {'different':>13s}"]
    for row in result.layers:
        out.append(f"  {row['layer']:14s} {row['mm2']:8.2f} mm2 "
                   f"{row['different_mm2']:9.4f} mm2")
        if row["different_mm2"] <= AREA_MM2:
            continue
        for place in row["places"][:places]:
            out.append(f"      only in the {place['only_in']} copy: "
                       f"{place['mm2']:.4f} mm2 at ({place['x']:.2f}, "
                       f"{place['y']:.2f}) on the second")
        if len(row["places"]) > places:
            out.append(f"      and {len(row['places']) - places} more place(s)")
    out.append(f"  holes: {result.holes[0]} and {result.holes[1]}, "
               f"{len(result.holes_different)} different")
    for hole in result.holes_different[:places]:
        out.append(f"      only in the {hole['only_in']} copy: "
                   f"{hole['drill_mm']:.2f} mm at ({hole['x']:.2f}, "
                   f"{hole['y']:.2f}) on the second")
    return "\n".join(out)


USAGE = """\
usage: python -m pcbreview.twins <board.kicad_pcb> --box x0,y0,x1,y1 --shift dx,dy
                                [--turn 90|180|270]

--box is the first copy and --shift moves it onto the second, in board
millimetres. --turn turns it first, about the box's own centre. Exits 0 when every layer and every hole is the same, 1 when not.
The board's saved zone fills are compared, so refill and save it first.
"""


def main(argv: list[str]) -> int:
    from pcbreview import console_utf8

    console_utf8()
    options, positional, index = {}, [], 1
    while index < len(argv):
        # `--shift=-50,0`, because a bare -50 reads as another option
        name, equals, value = argv[index].partition("=")
        if name in ("--box", "--shift", "--turn"):
            if not equals:
                index += 1
                value = argv[index] if index < len(argv) else ""
            options[name] = value
        elif argv[index].startswith("--"):
            options[argv[index]] = True
        else:
            positional.append(argv[index])
        index += 1
    if len(positional) != 1 or not {"--box", "--shift"} <= set(options):
        sys.stderr.write(USAGE)
        return 0 if "--help" in options else 2
    try:
        result = compare(positional[0], parse_box(options["--box"]),
                         parse_point(options["--shift"]),
                         turn=float(options.get("--turn", 0)))
    except (ValueError, BoardError) as exc:
        sys.stderr.write(f"{exc}\n")
        return 2
    print(text(result))
    return 0 if result.identical and not result.empty else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
