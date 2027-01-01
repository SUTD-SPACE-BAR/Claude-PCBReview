"""Choose MCU pins and connector contacts for the cleanest routing.

    python -m pcbreview.pinassign search  config.yaml [--out DIR] [--seconds 60]
    python -m pcbreview.pinassign table   out/result.json
    python -m pcbreview.pinassign compare config.yaml out/result.json board.kicad_pcb
    python -m pcbreview.pinassign verify  config.yaml out/result.json
    python -m pcbreview.pinassign reroute config.yaml out/result.json
    python -m pcbreview.pinassign draw    config.yaml out/result.json out.png

search   find the best pins, and write result.json and result.png
table    the answer as a table: signal, pin, function, connector contact
compare  your finished routing against the model's answer
verify   the independent check: true shapes, double-used pins, broken rules
reroute  keep the pins and only route again, which takes luck out of a score

  --rotations 0,90,180,270   also try the chip turned; 0 alone is four times faster
  --seconds 60 --rounds 3 --jobs N   the length of a search
  --start result.json        search on from an earlier answer
  --stage all|fast|slow|connector
  --seed N

The config file is described in docs/skill/pins.md.
"""

import argparse, json, os, subprocess, sys, tempfile
from pathlib import Path

from pcbreview import native
from pcbreview.pinassign import checks
from pcbreview.pinassign.problem import ConfigError, Problem, export  # noqa: F401


def router():
    """The compiled router. `-march=native` because it is built and run here."""
    try:
        return native.build("pinassign", ("-O3", "-march=native"))
    except native.CompilerError as exc:
        sys.exit(str(exc))


def run(P, jobs, seconds, stage, work, quiet=False):
    """jobs = [(rotation, start result or None, mode, seed)], all at once. Returns decoded results, best first."""
    procs = []
    exe = router()
    for k, (rot, start, mode, seed) in enumerate(jobs):
        text = P.build(rot, stage, start)
        boards, nx, ny = P.boards, P.NX, P.NY
        f = work / f"p{k}.txt"
        f.write_text(text)
        procs.append((rot, boards, nx, ny, mode, work / f"r{k}.json", f, seed))
    live = [
        (
            p,
            subprocess.Popen(
                [str(exe), str(p[6]), str(seconds), str(p[7]), str(p[5]), p[4]],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            ),
        )
        for p in procs
    ]
    out = []
    for p, q in live:
        o, e = q.communicate()
        if q.returncode:
            sys.exit(e.strip() or "the router stopped")
        P.boards, P.NX, P.NY = p[1:4]
        R = P.decode(json.loads(p[5].read_text()), p[0], stage)
        R["layers"] = P.layers
        R["placed"] = [
            dict(row=b.row, origin=[b.x0, b.y0], size=[b.nx, b.ny]) for b in p[1]
        ]
        out.append(R)
        if not quiet:
            print(f"  {stage:9} rotation {p[0]:3} {p[4]:6} {o.strip()}", flush=True)
    return sorted(out, key=lambda r: r["score"] + (1000 if r["clashes"] else 0))


def search(P, a):
    out = Path(a.out or P.dir / "out")
    out.mkdir(parents=True, exist_ok=True)
    n = a.jobs
    first = json.loads(Path(a.start).read_text()) if a.start else None
    best = first
    pool = []
    with tempfile.TemporaryDirectory() as w:
        w = Path(w)
        rots = [int(x) for x in a.rotations.split(",")]
        if a.stage in ("all", "fast"):
            if not first:
                pool = run(
                    P,
                    [
                        (r, None, "fresh", a.seed + k)
                        for k, r in enumerate(rots * max(1, n // len(rots)))
                    ],
                    a.seconds,
                    "fast",
                    w,
                )
                print(
                    "best score per rotation:",
                    {
                        r: min(x["score"] for x in pool if x["rotation"] == r)
                        for r in rots
                    },
                )
            else:
                pool = [first]
            for q in range(a.rounds):
                top = [x for x in pool if x["rotation"] == pool[0]["rotation"]][:3]
                rot = pool[0]["rotation"]
                pool = sorted(
                    pool
                    + run(
                        P,
                        [
                            (
                                (
                                    rot,
                                    top[k % len(top)],
                                    "warm",
                                    a.seed + 100 * (q + 1) + k,
                                )
                                if k < n * 3 // 4
                                else (rot, None, "fresh", a.seed + 100 * (q + 1) + k)
                            )
                            for k in range(n)
                        ],
                        a.seconds,
                        "fast",
                        w,
                    ),
                    key=lambda r: r["score"] + (1000 if r["clashes"] else 0),
                )
            best = pool[0]
        if a.stage in ("all", "slow") and any(
            v["stage"] != 1 for v in P.signals.values()
        ):
            keep = {
                **best,
                "pins": {
                    s: v for s, v in best["pins"].items() if P.signals[s]["stage"] == 1
                },
            }
            best = run(
                P,
                [
                    (best["rotation"], keep, "fresh", a.seed + 1000 + k)
                    for k in range(n)
                ],
                a.seconds,
                "slow",
                w,
            )[0]
        if a.stage in ("all", "connector") and P.mate:
            pool = [best]
            for q in range(max(1, a.rounds)):
                got = run(
                    P,
                    [
                        (
                            best["rotation"],
                            pool[[0, 0, 0, 1, 1, 2, 3, 0][k % 8] % len(pool)],
                            "warm",
                            a.seed + 2000 + 100 * q + k,
                        )
                        for k in range(n)
                    ],
                    a.seconds,
                    "connector",
                    w,
                )
                pool = sorted(
                    [x for x in pool if x["stage"] == "connector"] + got,
                    key=lambda r: r["score"] + (1000 if r["clashes"] else 0),
                )[:4]
            best = pool[0]
    save(P, best, out / "result.json")
    report(P, best)
    draw(P, best, out / "result.png")
    print("saved", out / "result.json")


def save(P, R, f):
    R["baseline"] = checks.baseline(P)
    Path(f).write_text(json.dumps(R, separators=(",", ":")))


def report(P, R):
    bad, notes = checks.verify(P, R)
    print(
        f"score {R['score']}  clashes {R['clashes']}  vias {R['vias']}  U-turns {R['uturns']}  length {R['length']} mm  rotation +{R['rotation']}  {R['roles']}"
    )
    print("independent check:", "clean" if not bad else f"{len(bad)} PROBLEMS")
    [print("  ", x) for x in bad]
    if notes:
        print(
            f"{len(notes)} tight spots against existing copper (usually the last step into a fine-pitch pad):"
        )
        [print("  ", x) for x in notes[:12]]
    return bad


def table(R):
    print("| Signal | Pin | Function | Contact |\n|---|---|---|---|")
    for s, v in R["pins"].items():
        print(
            f"| {s} | {v['port']} ({v['number']})"
            + (f", {v['second_port']} ({v['second']})" if v.get("second") else "")
            + f" | {v['function']} | {R['contacts'].get(s, '')} |"
        )


def draw(P, R, f, s=20):
    from PIL import Image, ImageDraw

    geos = [P.geo] + ([P.geo2] if len(R["placed"]) > 1 else [])
    W = [g["region"] for g in geos]
    w = [r[2] - r[0] for r in W]
    h = max(r[3] - r[1] for r in W)
    im = Image.new("RGB", (int((sum(w) + 3 * len(w)) * s), int((h + 4) * s)), "white")
    d = ImageDraw.Draw(im)
    X = 1
    fill = dict(
        zip(
            P.layers,
            [(246, 214, 214), (214, 222, 246), (214, 240, 240), (235, 225, 245)],
        )
    )
    ink = dict(
        zip(P.layers, [(205, 20, 20), (25, 70, 225), (0, 150, 150), (130, 60, 170)])
    )
    turn = R["rotation"]
    tf = []
    for g, r, wd in zip(geos, W, w):
        T = lambda x, y, r=r, X=X: ((x - r[0] + X) * s, (y - r[1] + 3) * s)
        tf.append(T)
        X += wd + 3
        for q in g["pads"]:
            if r[0] - 1 < q["x"] < r[2] + 1 and r[1] - 1 < q["y"] < r[3] + 1:
                d.polygon(
                    [T(*z) for z in q["poly"]],
                    fill=(222, 222, 222) if q["hole"] else fill[q["layers"][0]],
                )
        for t in g["tracks"]:
            if t["layer"] in fill and t["net"] not in P.fresh_copper:
                d.line([T(*t["a"]), T(*t["b"])], fill=fill[t["layer"]], width=3)
        for e in g["edges"]:
            d.line([T(*z) for z in e], fill=(90, 90, 90), width=3)
    for n, v in sorted(R["nets"].items(), key=lambda x: x[1]["weight"]):
        T = tf[int(n.endswith("~mate"))]
        pair = R["pins"][n.split("~")[0]].get("second")
        big = v["weight"] >= 1.5
        last = None
        for l, Q in v["route"]:
            c = ink[l] if big else tuple(int(k * 0.45 + 140) for k in ink[l])
            if len(Q) > 1:
                d.line([T(*z) for z in Q], fill=c, width=9 if pair else 4 if big else 2)
            if last and last[0] != l and last[1] == Q[0] and big:
                x, y = T(*Q[0])
                d.ellipse([x - 5, y - 5, x + 5, y + 5], fill=(20, 20, 20))
            last = (l, Q[-1])
    d.text(
        (10, 6),
        "   ".join(
            f'{["red", "blue", "teal", "purple"][i]} = {l}'
            for i, l in enumerate(P.layers)
        )
        + "   black dot = via   thick = pair   pale = slow signal"
        + (f"   (chip turned +{turn}, pads drawn as placed)" if turn else ""),
        fill=(0, 0, 0),
    )
    im.save(f)


def compare(P, R, board):
    with tempfile.TemporaryDirectory() as w:
        w = Path(w)
        export(board, w / "a.json", P.c["region"], P.layers)
        now = json.loads((w / "a.json").read_text())
        now2 = None
        if P.mate:
            export(board, w / "b.json", P.mate["region"], P.layers)
            now2 = json.loads((w / "b.json").read_text())
    rows = checks.compare(P, R, now, now2)
    done = [r for r in rows if r["done"]]
    todo = [r for r in rows if not r["done"]]
    print(
        f'{"signal":18}{"pin":>10}{"model":>8}{"mm":>8}{"vias":>5}{"U":>3}   {"mm":>6}{"vias":>5}{"U":>3}{"yours":>9}{"model":>8}{"diff":>8}'
    )
    print(
        f'{"":18}{"":18}{"--- yours ---":>16}   {"-- model --":>14}{"------ score ------":>25}'
    )
    for r in sorted(done, key=lambda r: r["model_score"] - r["mine_score"]):
        m, o = r["mine"], r["model"]
        print(
            f"{r['signal']:18}{r['pin'] or '':>10}{r['model_pin'] or '':>8}{m[0]:8}{m[1]:5}{m[2]:3}   {o[0]:6}{o[1]:5}{o[2]:3}{r['mine_score']:9}{r['model_score']:8}{r['mine_score'] - r['model_score']:+8.0f}"
        )
    a, b = sum(r["mine_score"] for r in done), sum(r["model_score"] for r in done)
    print(f"\nfully routed: {len(done)} of {len(rows)}")
    if done:
        print(
            f"on those: yours {a:.0f}, model {b:.0f} ({100 * (a - b) / max(b, 1):+.1f}%; lower is better); vias {sum(r['mine'][1] for r in done)} against {sum(r['model'][1] for r in done)}, U-turns {sum(r['mine'][2] for r in done)} against {sum(r['model'][2] for r in done)}"
        )
    idle = [
        r["signal"] for r in todo if r["missing"] in ("not started", "not on the pin")
    ]
    part = [r for r in todo if r["signal"] not in idle]
    if part:
        print(
            "part routed: " + "; ".join(f"{r['signal']} ({r['missing']})" for r in part)
        )
    if idle:
        print("not started:", ", ".join(idle))
    return rows


def main():
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    p.add_argument(
        "command", choices=["search", "reroute", "verify", "draw", "table", "compare"]
    )
    p.add_argument("files", nargs="+")
    p.add_argument("--out")
    p.add_argument("--start")
    p.add_argument("--rotations", default="0,90,180,270")
    p.add_argument("--seconds", type=float, default=60)
    p.add_argument("--rounds", type=int, default=3)
    p.add_argument("--jobs", type=int, default=max(1, (os.cpu_count() or 4) - 2))
    p.add_argument("--seed", type=int, default=1)
    p.add_argument(
        "--stage", choices=["all", "fast", "slow", "connector"], default="all"
    )
    a = p.parse_args()
    F = a.files
    if a.command == "table":
        return table(json.loads(Path(F[0]).read_text()))
    try:
        P = Problem(F[0])
    except FileNotFoundError as missing:
        sys.exit(f"{F[0]} names a file that is not there: {missing.filename}. "
                 f"Its paths count from the folder the config is in")
    R = json.loads(Path(F[1]).read_text()) if len(F) > 1 else None
    if a.command != "search" and not R:
        sys.exit(f"{a.command} needs a result file")
    if a.command == "search":
        search(P, a)
    elif a.command == "reroute":
        with tempfile.TemporaryDirectory() as w:
            best = run(
                P,
                [
                    (R["rotation"], {**R, "stage": None}, "routes", a.seed + k)
                    for k in range(a.jobs)
                ],
                a.seconds,
                R["stage"],
                Path(w),
            )[0]
        report(P, best)
        a.out and save(P, best, a.out)
    elif a.command == "verify":
        sys.exit(1 if report(P, R) else 0)
    elif a.command == "draw":
        draw(P, R, F[2])
    elif a.command == "compare":
        compare(P, R, F[2])


if __name__ == "__main__":
    main()
