"""Is one better part everywhere cheaper than two parts of the same value?

    python -m pcbreview.partmerge <project> --boards 5
    python -m pcbreview.partmerge --needs needs.csv --offers offers.csv --boards 5

An assembler charges a loading fee for every *different* part. On a handful of
boards that fee is often more than the parts, so one 50 V capacitor in every
place beats a 16 V and a 50 V one. For each value and package this tries every
combination of offers, gives each place the cheapest part that is good enough
for it, and counts fees and price breaks — including buying up to the next
break when that is cheaper than the number needed.

What a place needs
------------------
With a project, the places come from the schematic: value, package, how many
per board, the tolerance the part states, and **the voltage it has to stand**,
from `voltages` with a margin. A place whose voltage is not known keeps the
rating it was drawn with, and the output says so. With `--needs`, from a CSV:

    value,package,per_board,volts,tolerance_pct

What is on offer
----------------
From `--offers`, a CSV, or from a local jlc-trawler catalogue, where only parts
in stock count. Prices there are as old as the catalogue, whose date is printed.

    code,value,package,volts,tolerance_pct,prices[,fee]
    C1525,100nF,0402,16,10,"1:0.0060 1000:0.0051",0

Only resistors and ceramic capacitors are merged from a catalogue. Anything
else is more than a value, a voltage and a tolerance, and saying two regulators
are the same part is not this tool's call.
"""

from __future__ import annotations

import csv
import json
import math
import re
import sqlite3
import sys
from collections import defaultdict
from dataclasses import dataclass
from itertools import combinations
from pathlib import Path

from pcbreview import datasheets
from pcbreview.sense import parse_ohms
from pcbreview.voltages import (across, parse_farads, parse_volts, solve,
                                two_nets)

#: Loading fee per different "extended" part, and per part from the assembler's
#: basic library, in the catalogue's currency. Both can be given.
FEE = 3.0
BASIC_FEE = 0.0
#: A capacitor is bought for this many times the voltage it sees.
VOLTAGE_MARGIN = 1.5
#: Offers of one value that are considered, cheapest first, and how many
#: different ones a value may be split over.
MAX_OFFERS = 14
MAX_SPLIT = 3
MIN_STOCK = 200

_TOLERANCE = re.compile(r"[±+\-/ ]*(\d+(?:\.\d+)?)\s*%")
_SIZE = re.compile(r"(?<!\d)(0201|0402|0603|0805|1206|1210|1812|2010|2512)(?!\d)")
_DIELECTRIC = re.compile(r"\b(C0G|NP0|X[5678][RSTU]|Y5V|Z5U)\b", re.I)


@dataclass(frozen=True)
class Need:
    """One kind of place: how many, and the least that is good enough."""
    value: str
    package: str
    per_board: int
    volts: float = 0.0
    tolerance_pct: float = 100.0
    refs: tuple[str, ...] = ()
    note: str = ""
    dielectric: str = ""


@dataclass(frozen=True)
class Offer:
    code: str
    value: str
    package: str
    volts: float
    tolerance_pct: float
    #: ((from quantity, each), ...) in rising quantity
    prices: tuple[tuple[int, float], ...]
    #: `None` takes the run's own fee
    fee: float | None = None
    dielectric: str = ""


@dataclass
class Merged:
    value: str
    package: str
    needs: list[Need]
    #: offer -> the needs it serves
    plan: dict[Offer, list[Need]]
    cost: float
    #: the cost when every kind of place takes its own cheapest part
    apart: float


def price(offer: Offer, quantity: int) -> float:
    """The cheapest total for at least `quantity`; buying more is allowed."""
    return min(max(start, quantity) * each for start, each in offer.prices)


def good_enough(offer: Offer, need: Need) -> bool:
    """Rated for it, tight enough, and no worse a dielectric than was drawn."""
    if offer.volts < need.volts or offer.tolerance_pct > need.tolerance_pct + 1e-9:
        return False
    if not need.dielectric:
        return True
    return _grade(offer.dielectric) >= _grade(need.dielectric)


def _grade(dielectric: str) -> int:
    """C0G above X7R and its kind, those above X5R, and Y5V last."""
    name = dielectric.upper()
    if name in ("C0G", "NP0"):
        return 4
    if name[:2] in ("X7", "X8"):
        return 3
    if name[:1] == "X":
        return 2
    return 1 if name else 0


def cheapest(needs: list[Need], offers: list[Offer], boards: int, fee: float,
             most: int = MAX_SPLIT) -> tuple[float, dict[Offer, list[Need]]] | None:
    """The best split of one value and package over at most `most` parts.

    `None` when some place has no offer that is good enough.
    """
    best = None
    for count in range(1, min(most, len(offers), len(needs)) + 1):
        for group in combinations(offers, count):
            plan: dict[Offer, list[Need]] = defaultdict(list)
            for need in needs:
                fits = [o for o in group if good_enough(o, need)]
                if not fits:
                    break
                plan[min(fits, key=lambda o: price(
                    o, need.per_board * boards))].append(need)
            else:
                if len(plan) < count:
                    continue               # one of them was bought for nothing
                total = sum(price(o, boards * sum(n.per_board for n in served))
                            + (fee if o.fee is None else o.fee)
                            for o, served in plan.items())
                if best is None or total < best[0] - 1e-9:
                    best = total, dict(plan)
    return best


def merge(needs: list[Need], offers: list[Offer], boards: int,
          fee: float = FEE) -> tuple[list[Merged], list[Need]]:
    """Every value and package, and the needs nothing on offer serves."""
    wanted: dict[tuple, list[Need]] = defaultdict(list)
    stock: dict[tuple, list[Offer]] = defaultdict(list)
    for need in needs:
        wanted[need.value, need.package].append(need)
    for offer in offers:
        stock[offer.value, offer.package].append(offer)
    done, unserved = [], []
    for key, places in sorted(wanted.items()):
        served = []
        for need in places:
            (served if any(good_enough(o, need) for o in stock[key])
             else unserved).append(need)
        if not served:
            continue
        # A quantity nobody needs cannot win, so only the cheapest few that can
        # serve something are combined.
        choices = sorted((o for o in stock[key]
                          if any(good_enough(o, n) for n in served)),
                         key=lambda o: price(o, boards * sum(
                             n.per_board for n in served)) + (o.fee or 0))
        keep = choices[:MAX_OFFERS]
        for need in served:
            # ... and always one that serves each place, however dear.
            if not any(good_enough(o, need) for o in keep):
                keep.append(next(o for o in choices if good_enough(o, need)))
        cost, plan = cheapest(served, keep, boards, fee)
        # What it would cost to give every kind of place its own cheapest part.
        # Two kinds that would pick the same one share its fee.
        own: dict[Offer, int] = defaultdict(int)
        for need in served:
            fits = [o for o in keep if good_enough(o, need)]
            own[min(fits, key=lambda o: price(o, need.per_board * boards))] += (
                need.per_board * boards)
        apart = sum(price(o, count) + (fee if o.fee is None else o.fee)
                    for o, count in own.items())
        done.append(Merged(*key, served, plan, cost, apart))
    return done, unserved


# ---------------------------------------------------------------------------
# From a schematic
# ---------------------------------------------------------------------------

def _plain(value: float, unit: str) -> str:
    """One spelling per value, so `0.1uF`, `100nF` and `100n` are one part."""
    steps = ([("p", 1e-12), ("n", 1e-9), ("u", 1e-6)] if unit == "F" else
             [("m", 1e-3), ("", 1.0), ("k", 1e3), ("M", 1e6)])
    name, scale = max((s for s in steps if value >= s[1] * 0.9999),
                      key=lambda s: s[1], default=steps[0])
    return f"{value / scale:.6g}{name}{unit}"


def needs_of(schematic, net_intent=None, margin: float = VOLTAGE_MARGIN
             ) -> tuple[list[Need], list[str]]:
    """What every R and C place needs, and the parts that could not be read."""
    volts = solve(schematic, net_intent)
    places: dict[tuple, list[str]] = defaultdict(list)
    unread = []
    for prefix, unit in (("C", "F"), ("R", "Ohm")):
        for component, a, b in two_nets(schematic, prefix):
            text = " ".join([component.value, component.description or "",
                             *component.properties.values()])
            size = _SIZE.search(component.footprint) or _SIZE.search(text)
            amount = (parse_farads(component.value) if prefix == "C"
                      else parse_ohms(component.value))
            if not size or amount is None or component.dnp:
                unread.append(component.reference)
                continue
            stated = _TOLERANCE.search(text)
            tolerance = float(stated[1]) if stated else (20.0 if prefix == "C"
                                                         else 5.0)
            need, note, kind = 0.0, "", ""
            if prefix == "C":
                drawn = parse_volts(component.value, component.description,
                                    *component.properties.values())
                applied, exact = across(volts[a], volts[b])
                found = _DIELECTRIC.search(text)
                kind = found[1].upper() if found else ""
                if applied is not None and exact:
                    need = applied * margin
                elif drawn is not None:
                    need, note = drawn, "kept at the rating it was drawn with"
                elif applied is not None:
                    need, note = applied * margin, "from an upper bound"
                else:
                    unread.append(component.reference)
                    continue
            places[_plain(amount, unit), size[1], round(need, 2), tolerance,
                   note, kind].append(component.reference)
    return [Need(value, size, len(refs), need, tolerance, tuple(sorted(refs)),
                 note, kind)
            for (value, size, need, tolerance, note, kind), refs
            in sorted(places.items())], unread


# ---------------------------------------------------------------------------
# From a catalogue or a file
# ---------------------------------------------------------------------------

def offers_from_catalogue(needs: list[Need], path=None) -> tuple[list[Offer], str]:
    """In-stock parts of the values that are needed, and the catalogue's date."""
    path = Path(path) if path else datasheets.catalogue_path()
    if path is None or not path.exists():
        raise FileNotFoundError(
            "no parts catalogue: give --offers, or point "
            "PCBREVIEW_LCSC_CATALOGUE at a jlc-trawler database")
    wanted = {(n.value, n.package) for n in needs}
    sizes = sorted({n.package for n in needs})
    out, newest = [], 0
    connection = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=10.0)
    try:
        rows = connection.execute(
            "SELECT c.lcsc, c.package, c.basic, c.preferred, c.price, c.extra, "
            "c.last_update FROM components c "
            "JOIN categories k ON k.id = c.category_id "
            "WHERE (k.subcategory LIKE 'Multilayer Ceramic Capacitors%SMT' "
            "       OR k.subcategory = 'Chip Resistor - Surface Mount') "
            f"AND c.stock >= ? AND c.package IN ({','.join('?' * len(sizes))})",
            (MIN_STOCK, *sizes))
        for lcsc, package, basic, preferred, prices, extra, updated in rows:
            try:
                attributes = (json.loads(extra) or {}).get("attributes") or {}
                steps = tuple(sorted((int(p["qFrom"]), float(p["price"]))
                                     for p in json.loads(prices)))
            except (TypeError, ValueError, KeyError):
                continue
            farads = parse_farads(attributes.get("Capacitance"))
            ohms = (None if farads is not None
                    else parse_ohms(attributes.get("Resistance")))
            tolerance = _TOLERANCE.search(str(attributes.get("Tolerance", "")))
            if not steps or not tolerance or (farads is None and ohms is None):
                continue
            value = (_plain(farads, "F") if farads is not None
                     else _plain(ohms, "Ohm"))
            if (value, package) not in wanted:
                continue
            newest = max(newest, int(updated or 0))
            out.append(Offer(
                f"C{lcsc}", value, package,
                parse_volts(attributes.get("Voltage Rated")) or
                (math.inf if ohms is not None else 0.0),
                float(tolerance[1]), steps,
                BASIC_FEE if basic or preferred else None,
                str(attributes.get("Temperature Coefficient") or "").upper()
                if farads is not None else ""))
    finally:
        connection.close()
    import time

    when = (time.strftime("%Y-%m-%d", time.gmtime(newest)) if newest
            else "of unknown date")
    return out, when


def _breaks(text: str) -> tuple[tuple[int, float], ...]:
    return tuple(sorted((int(q), float(p)) for q, p in
                        (step.split(":") for step in text.split())))


def read_needs(path) -> list[Need]:
    with open(path, newline="", encoding="utf-8") as handle:
        return [Need(r["value"], r["package"], int(r["per_board"]),
                     float(r["volts"] or 0), float(r["tolerance_pct"] or 100))
                for r in csv.DictReader(handle)]


def read_offers(path) -> list[Offer]:
    with open(path, newline="", encoding="utf-8") as handle:
        return [Offer(r["code"], r["value"], r["package"],
                      float(r["volts"] or 0), float(r["tolerance_pct"]),
                      _breaks(r["prices"]),
                      float(r["fee"]) if r.get("fee") else None)
                for r in csv.DictReader(handle)]


def text(done: list[Merged], unserved: list[Need], boards: int) -> str:
    out = []
    for m in sorted(done, key=lambda m: -(m.apart - m.cost)):
        saved = m.apart - m.cost
        out.append(f"{m.value} {m.package}: {m.cost:.2f} with {len(m.plan)} "
                   f"part(s)" + (f", {saved:.2f} less than the cheapest for each"
                                 if saved > 0.005 else ""))
        for offer, served in m.plan.items():
            rating = f", {offer.volts:g} V" if math.isfinite(offer.volts) else ""
            count = sum(n.per_board for n in served)
            refs = [r for n in served for r in n.refs]
            shown = ", ".join(refs[:8]) + (f" +{len(refs) - 8}" if len(refs) > 8
                                           else "")
            out.append(f"    {offer.code}{rating}, {offer.tolerance_pct:g}%: "
                       f"{count} per board" + (f" — {shown}" if shown else ""))
            out += [f"        {', '.join(n.refs) or n.value}: {n.note}"
                    for n in served if n.note]
    for need in unserved:
        out.append(f"{need.value} {need.package}: NO OFFER is good enough for "
                   f"{', '.join(need.refs) or f'{need.per_board} place(s)'} "
                   f"({need.volts:g} V, {need.tolerance_pct:g}%"
                   + (f", {need.dielectric}" if need.dielectric else "") + ")")
    total, apart = sum(m.cost for m in done), sum(m.apart for m in done)
    out.append(f"total {total:.2f} for {boards} board(s), fees included; "
               f"{apart:.2f} with the cheapest part for each kind of place")
    return "\n".join(out)


USAGE = """\
usage: python -m pcbreview.partmerge <project> [--boards N] [options]
       python -m pcbreview.partmerge --needs FILE --offers FILE [--boards N]

  --boards N     how many are built (5)
  --fee X        the assembler's loading fee per different part (3.00), in the
                 same currency as the prices. Parts the catalogue marks basic or
                 preferred carry none
  --margin X     a capacitor is bought for this many times its voltage (1.5)
  --needs FILE   value,package,per_board,volts,tolerance_pct
  --offers FILE  code,value,package,volts,tolerance_pct,prices[,fee]
                 with prices as "1:0.0157 500:0.012"

Nothing is ordered and no price is looked up online.
"""


def main(argv: list[str]) -> int:
    from pcbreview import console_utf8, netclass, pipeline
    from pcbreview.schematic import netlist

    console_utf8()
    options, positional, index = {}, [], 1
    valued = ("--boards", "--fee", "--margin", "--needs", "--offers")
    while index < len(argv):
        if argv[index] in valued and index + 1 < len(argv):
            options[argv[index]] = argv[index + 1]
            index += 2
            continue
        positional.append(argv[index])
        index += 1
    if ("--help" in positional or "-h" in positional
            or len(positional) + ("--needs" in options) != 1):
        sys.stderr.write(USAGE)
        return 0 if "--help" in positional or "-h" in positional else 2
    boards = int(options.get("--boards", 5))
    unread: list[str] = []
    try:
        if "--needs" in options:
            needs = read_needs(options["--needs"])
        else:
            project = pipeline.discover(positional[0])
            if project.schematic is None:
                sys.stderr.write("no schematic was found to take the parts "
                                 "from; give --needs\n")
                return 1
            needs, unread = needs_of(
                netlist(project.schematic),
                netclass.load_intent(project.netintent)
                if project.netintent else None,
                float(options.get("--margin", VOLTAGE_MARGIN)))
        if "--offers" in options:
            offers = read_offers(options["--offers"])
        else:
            offers, when = offers_from_catalogue(needs)
            print(f"{len(offers)} offers from the local catalogue, prices "
                  f"{when}; check them before ordering")
    except (OSError, KeyError, ValueError, pipeline.PipelineError) as exc:
        sys.stderr.write(f"{type(exc).__name__}: {exc}\n")
        return 2
    print(text(*merge(needs, offers, boards, float(options.get("--fee", FEE))),
               boards))
    if unread:
        print(f"not read as a value and a package, left out: "
              f"{', '.join(unread)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
