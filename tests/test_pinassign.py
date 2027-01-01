"""The pin search on an invented board whose best answer is known.

No KiCad and no real design needed. `python3 -m tests.test_pinassign DIR` writes
the invented board to DIR, to try the commands on.
"""

import json, sys
from pathlib import Path

import pytest

from pcbreview import native
from pcbreview.pinassign import checks
from pcbreview.pinassign import search as pinassign
from pcbreview.pinassign.problem import ConfigError, Problem

pytestmark = [
    pytest.mark.slow,
    pytest.mark.skipif(native.find_compiler() is None, reason="no C++ compiler"),
]

# 32 pins, 8 a side, counter-clockwise from the top of the left side. Right side: 17 at the bottom to 24 at the top.
FUNC = {
    17: ["SPI1_SCK"],
    18: ["SPI1_MISO"],
    19: ["SPI1_MOSI"],
    20: ["TIM1_CH1"],
    22: ["SPI2_SCK"],
    23: ["SPI2_MISO"],
    24: ["SPI2_MOSI"],
    3: ["TIM1_CH1", "TIM2_CH1"],
    4: ["TIM2_CH1"],
    5: ["TIM2_CH2"],
    6: ["TIM1_CH1"],
}
NAME = {k: f'P{"AB"[(k - 1) // 16]}{(k - 1) % 16}' for k in range(1, 33)}
CONFIG = """
board: none.kicad_pcb
region: [5, 5, 45, 35]
layers: [F.Cu, B.Cu]
pitch: 0.4
chip: {ref: U1, symbol: chip.kicad_sym, reserved: [PA0]}
signals:
  PWM: {function: TIM1_CH1, weight: 3, net: /PWM}
  INT_A: {kind: input, stage: 2, weight: 0.5, net: /INT_A}
  INT_B: {kind: input, stage: 2, weight: 0.5, net: /INT_B}
buses:
  SPI:
    peripherals: [SPI1, SPI2]
    signals: {SCK: SCK, MISO: MISO, MOSI: MOSI}
    roles:
      TOP: {weight: 4, nets: {SCK: /TOP_SCK, MISO: /TOP_MISO, MOSI: /TOP_MOSI}}
      BOTTOM: {weight: 4, nets: {SCK: /BOT_SCK, MISO: /BOT_MISO, MOSI: /BOT_MOSI}}
rules:
  different_interrupt_lines: [[INT_A, INT_B]]
"""


def write_board(d, config=CONFIG):
    d = Path(d)
    d.mkdir(parents=True, exist_ok=True)
    pads = []

    def pad(ref, num, net, x, y, w, h, layer="F.Cu"):
        pads.append(
            dict(
                ref=ref,
                num=str(num),
                net=net,
                x=x,
                y=y,
                layers=[layer],
                hole=False,
                poly=[
                    [x - w / 2, y - h / 2],
                    [x + w / 2, y - h / 2],
                    [x + w / 2, y + h / 2],
                    [x - w / 2, y + h / 2],
                ],
            )
        )

    for k in range(32):
        side, o = k // 8, -2.8 + 0.8 * (k % 8)
        x, y, w, h = [
            (-4.5, o, 1.2, 0.4),
            (o, 4.5, 0.4, 1.2),
            (4.5, -o, 1.2, 0.4),
            (-o, -4.5, 0.4, 1.2),
        ][side]
        pad("U1", k + 1, "", 20 + x, 20 + y, w, h)
    for ref, y0, n in (("U2", 10, "TOP"), ("U3", 26, "BOT")):
        for i, s in enumerate(("MOSI", "MISO", "SCK")):
            pad(ref, i + 1, f"/{n}_{s}", 35, y0 + 1.6 * i, 1, 0.6)
    pad("Q1", 1, "/PWM", 35, 20, 1, 1)
    pad("SW1", 1, "/INT_A", 10, 12, 1, 1)
    pad("SW2", 1, "/INT_B", 10, 28, 1, 1)
    part = lambda x, y: dict(x=x, y=y, rot=0, sheet="/", back=False, pads=32)
    json.dump(
        dict(
            board="invented",
            region=[5, 5, 45, 35],
            layers=["F.Cu", "B.Cu"],
            pads=pads,
            tracks=[],
            vias=[],
            zones=[],
            edges=[[[6, 6], [44, 6], [44, 34], [6, 34], [6, 6]]],
            parts=dict(U1=part(20, 20), U2=part(35, 12), U3=part(35, 28)),
        ),
        open(d / "geometry.json", "w"),
    )
    (d / "chip.kicad_sym").write_text(
        "(kicad_symbol_lib\n"
        + "".join(
            f'  (pin bidirectional line (at 0 0 0) (length 1) (name "{NAME[k]}") (number "{k}")'
            + "".join(f' (alternate "{a}" bidirectional line)' for a in FUNC.get(k, []))
            + ")\n"
            for k in range(1, 33)
        )
        + ")\n"
    )
    (d / "config.yaml").write_text(config)
    return d / "config.yaml"


def solve(P, tmp, stage="fast", start=None, rot=0, secs=1.5, n=3):
    return pinassign.run(
        P,
        [(rot, start, "fresh", 10 + k) for k in range(n)],
        secs,
        stage,
        tmp,
        quiet=True,
    )[0]


def test_finds_the_known_answer(tmp_path):
    P = Problem(write_board(tmp_path))
    R = solve(P, tmp_path)
    assert R["roles"] == {"TOP": "SPI2", "BOTTOM": "SPI1"}  # each bus on its own side
    assert (
        R["pins"]["PWM"]["port"] == NAME[20]
    )  # the right-hand one of three possible pins
    assert (R["clashes"], R["vias"], R["uturns"]) == (0, 0, 0)
    bad, notes = checks.verify(P, R)
    assert not bad


def test_turning_the_chip_is_worse(tmp_path):
    P = Problem(write_board(tmp_path))
    assert solve(P, tmp_path)["score"] < solve(P, tmp_path, rot=180)["score"]


def test_slow_signals_keep_the_fast_ones_and_the_interrupt_rule(tmp_path):
    P = Problem(write_board(tmp_path))
    a = solve(P, tmp_path)
    b = solve(P, tmp_path, "slow", a)
    assert (
        all(b["pins"][s] == a["pins"][s] for s in a["pins"]) and b["rule_penalty"] == 0
    )
    assert int(b["pins"]["INT_A"]["port"][2:]) != int(b["pins"]["INT_B"]["port"][2:])
    assert len({v["number"] for v in b["pins"].values()}) == len(b["pins"])


def test_timers_need_different_channels(tmp_path):
    # M1 could be TIM1_CH1 or TIM2_CH1, M2 only TIM2: together on one timer they must use both channels of TIM2
    c = (
        CONFIG.replace(
            "  INT_A: {kind",
            "  M1: {kind: pwm, weight: 1, net: /INT_A}\n  M2: {function: TIM2_CH1|TIM2_CH2, weight: 1, net: /INT_B}\n  INT_X: {kind",
        )
        .replace("INT_X: {kind: input, stage: 2, weight: 0.5, net: /INT_A}", "")
        .replace("  INT_B: {kind: input, stage: 2, weight: 0.5, net: /INT_B}\n", "")
        .replace(
            "  different_interrupt_lines: [[INT_A, INT_B]]", "  own_timer: [[M1, M2]]"
        )
        .replace("  \n", "")
    )
    P = Problem(write_board(tmp_path, c))
    R = solve(P, tmp_path)
    used = {s: set(FUNC[R["pins"][s]["number"]]) for s in ("M1", "M2")}
    assert R["rule_penalty"] == 0 and any(
        x in used["M1"] and y in used["M2"]
        for x, y in (("TIM2_CH1", "TIM2_CH2"), ("TIM2_CH2", "TIM2_CH1"))
    )


def test_check_finds_planted_faults(tmp_path):
    P = Problem(write_board(tmp_path))
    R = solve(P, tmp_path)
    a, b = "TOP_SCK", "BOTTOM_SCK"
    R["nets"][a]["route"] = [["F.Cu", [[26, 14], [32, 20]]]]
    R["nets"][b]["route"] = [
        ["F.Cu", [[26, 20], [32, 14]]]
    ]  # two diagonals that cross between grid points
    assert any("touch" in x and a in x and b in x for x in checks.verify(P, R)[0])
    R["pins"][a] = dict(R["pins"][b])
    assert any("used 2 times" in x for x in checks.verify(P, R)[0])


def test_compare_counts_real_tracks(tmp_path):
    P = Problem(write_board(tmp_path))
    R = solve(P, tmp_path)
    R["baseline"] = {}
    now = json.loads(json.dumps(P.geo))
    s = "PWM"
    for q in now["pads"]:
        if q["ref"] == "U1" and q["num"] == "20":
            q["net"] = "/PWM"
    row = lambda: next(r for r in checks.compare(P, R, now) if r["signal"] == s)
    assert row()["missing"] == "not started"
    now["tracks"] = [
        dict(net="/PWM", layer="F.Cu", a=[24.5, 20.4], b=[30, 20.4], w=0.2, len=5.5),
        dict(net="/PWM", layer="F.Cu", a=[30, 20.4], b=[35, 20], w=0.2, len=5.02),
    ]
    r = row()
    assert (
        r["done"]
        and r["pin"] == NAME[20]
        and r["mine"][1:] == (0, 0)
        and abs(r["mine"][0] - 10.5) < 0.1
        and abs(r["mine"][0] - r["model"][0]) < 1.5
    )


# ---- two boards joined by a 20-contact connector: held, taken and guarded contacts
def write_pair(d, extra=""):
    c = (
        CONFIG.split("signals:")[0]
        + """signals:
  A: {pins: [17], net: /A, weight: 5, connector: true}
  B: {pins: [18], net: /B, weight: 5, connector: true, contact: 9}
  C: {pins: [19], net: /C, weight: 5, connector: true}
connector:
  ref: J1
  layer: B.Cu
  contacts: [1, 20]
  fixed_ground: [1, 2]
  taken: [5]
  guard: [C]
  mate: {ref: J2, layer: F.Cu, region: [5, 5, 45, 35], geometry: geometry2.json, targets: {A: {point: [40, 14]}, B: {point: [40, 20]}, C: {point: [40, 26]}}}
"""
        + extra
    )
    f = write_board(d, c)
    g = json.loads((Path(d) / "geometry.json").read_text())
    g["pads"] = [q for q in g["pads"] if q["ref"] == "U1"]
    con = lambda ref, l: [
        dict(
            ref=ref,
            num=str(k),
            net="",
            x=33 + 2.8 * (k % 2 == 0),
            y=24 - 0.4 * ((k - 1) // 2) * 2,
            layers=[l],
            hole=False,
            poly=[
                [32.4 + 2.8 * (k % 2 == 0), 23.9 - 0.8 * ((k - 1) // 2)],
                [33.6 + 2.8 * (k % 2 == 0), 23.9 - 0.8 * ((k - 1) // 2)],
                [33.6 + 2.8 * (k % 2 == 0), 24.1 - 0.8 * ((k - 1) // 2)],
                [32.4 + 2.8 * (k % 2 == 0), 24.1 - 0.8 * ((k - 1) // 2)],
            ],
        )
        for k in range(1, 21)
    ]
    (Path(d) / "geometry.json").write_text(
        json.dumps({**g, "pads": g["pads"] + con("J1", "B.Cu")})
    )
    (Path(d) / "geometry2.json").write_text(
        json.dumps({**g, "pads": con("J2", "F.Cu"), "parts": {}})
    )
    return f


def test_held_and_taken_contacts(tmp_path):
    P = Problem(write_pair(tmp_path))
    a = solve(P, tmp_path)
    assert a["contacts"]["B"] == 9
    b = pinassign.run(P, [(0, a, "warm", 5)], 3, "connector", tmp_path, quiet=True)[0]
    k = b["contacts"]
    assert (
        k["B"] == 9
        and len(set(k.values())) == 3
        and not {1, 2, 5} & set(k.values())
        and b["clashes"] == 0
        and not checks.verify(P, b)[0]
    )
    assert not {k["C"] - 2, k["C"] + 2, k["C"] + (1 if k["C"] % 2 else -1)} & {
        k["A"],
        k["B"],
        5,
    }  # the guarded one has no signal beside it


def test_boxed_in_target_is_reported(tmp_path):
    f = write_board(tmp_path)
    g = json.loads((tmp_path / "geometry.json").read_text())
    wall = [[33, 18], [37, 18], [37, 22], [33, 22], [33, 18]]
    g["tracks"] = [
        dict(net="/WALL", layer=l, a=a, b=b, w=0.5, len=4)
        for l in ("F.Cu", "B.Cu")
        for a, b in zip(wall, wall[1:])
    ]
    (tmp_path / "geometry.json").write_text(json.dumps(g))
    P = Problem(f)
    R = solve(P, tmp_path)
    assert (
        R["nets"]["PWM"]["unrouted"] == 1
        and any("PWM could NOT be routed" in x for x in checks.verify(P, R)[0])
        and R["nets"]["PWM"]["length"] < 100
    )


def test_uturn_rule():
    assert (
        checks.uturns([(0, 0), (20, 0)]) == 0
        and checks.uturns([(0, 0), (10, 0), (10, 10)]) == 0
        and checks.uturns([(0, 0), (10, 0), (10, 3), (0, 3)]) == 1
    )


def test_config_mistakes_are_named(tmp_path):
    with pytest.raises(ConfigError, match="no pin offers"):
        Problem(write_board(tmp_path, CONFIG.replace("TIM1_CH1", "TIM9_CH1")))


if __name__ == "__main__":
    print("wrote", write_board(sys.argv[1] if len(sys.argv) > 1 else "example"))
