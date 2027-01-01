# Voltages, ratings and the parts list

Read this when the user asks about capacitor ratings, or about the cost of parts.

## What every net sits at

```bash
PYTHONPATH="$PCBREVIEW_HOME" python3 -m pcbreview.facts project/ \
  --declare "+12V=power,voltage=12,vmax=14.4" --declare "+5V_AUX=power,voltage=5,switched=yes"
PYTHONPATH="$PCBREVIEW_HOME" python3 -m pcbreview.voltages project/
```

**Ask for the maximum, not the nominal.** 12 V is 14.4 V with the charger on, and that is
what a capacitor has to stand. From the supplies the voltage is followed through the
schematic, and each net says how it is known: declared, from its name, or a *bound*,
which is a ceiling and not a value. Nothing that rests on a bound is ranked above
`minor`.

The review's `component_voltage` then lists capacitors above their rating, large X5R and
X7R ones so near it that they have lost much of their capacitance, and resistors past
their package's power. **Capacitors that state no rating are listed, not passed.**

`supply_off` needs to know which supplies can be off while others are on. Ask: *"which
rails can you switch off?"* A signal driven into a chip with no supply goes in through
its input diode, and one such chip held a processor's boot pin low.

## One better part instead of two

```bash
PYTHONPATH="$PCBREVIEW_HOME" python3 -m pcbreview.partmerge project/ --boards 5
```

An assembler charges a fee per *different* part. On a handful of boards one 50 V
capacitor everywhere can beat a 16 V and a 50 V one. The places, their tolerances and
the voltage each has to stand come from the schematic; the offers from a local
jlc-trawler catalogue, or `--offers FILE`.

- Declare the supplies first. A place whose voltage is unknown keeps the rating it was
  drawn with, and is marked.
- **Prices are as old as the catalogue**, whose date is printed. `--fee` is the
  assembler's; ask, because the default is a guess at it.
- It merges resistors and ceramic capacitors only. It is a suggestion about cost: a
  timing or filter capacitor may be there for its size or its bias curve.
