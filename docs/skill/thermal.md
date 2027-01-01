# Datasheets and junction temperatures

Read this when the user gives a datasheet, or when the run lists parts that need one.

Thermal is **off by default and that is correct.** With no manifest the check
emits one `info` finding listing the parts worth a datasheet. That output is
the point: it is what tells you which PDFs to ask for.

So the loop is: run once, read the shortlist, ask the user for exactly those
datasheets, **let `pcbreview.parts` read them**, supply the one number it
cannot, and run again.

### `pcbreview.parts` — two stages of code, then you

```bash
PYTHONPATH="$PCBREVIEW_HOME" python3 -m pcbreview.parts project/
```

One row per part that dissipates: what it is, what its datasheet states, **the
page each number came from**, and — for the ones that cannot be written yet —
exactly what is missing and why.

Two deterministic stages fill what they can:

1. **the LCSC catalogue.** Datasheets are usually named for their LCSC code
   (`C1234567.pdf`) and schematic symbols usually carry one, so a part's class,
   package and ratings resolve with nothing else needed. Looked for at
   `~/jlc-trawler-data/jlcpcb-components.sqlite3`; `PCBREVIEW_LCSC_CATALOGUE`
   moves it.
2. **the datasheet's own tables.** `pdfplumber` plus patterns on `RθJA` /
   `RthJA` / `Theta-JA` and `°C/W`. Every value carries its page.

**You are the third stage.** There is no local model here — the app this came
from grew one because it has no Claude in it, and on the one case a model is
actually needed for (a scanned page) it answered about one time in seven, with
a wrong page cite when it did. You have the document. So:

```bash
# what is still open, and which document to open
python3 -m pcbreview.parts project/

# the document's text, page by page — no PDF tooling of your own needed
python3 -m pcbreview.parts project/ --pages C1234567.pdf

# offer a value, with the page and the exact line you read it from
python3 -m pcbreview.parts project/ \
  --read "C1234567:theta_ja=36,page=1,quote=RthJA ThermalResistance --- 36 C/W"
```

**Quote the line exactly as `--pages` printed it**, run-together spacing and
all — the check compares against that text, not against a rendered page.

**Five audits stand over what you offer, and they did not change when the
reader did.** A value must (1) carry a page cite, (2) cite a page that exists,
(3) quote a line that is really on it *and contains the number*, (4) pass the
same range checks the table path uses, and (5) not quote a line whose **symbol**
names a different quantity — `RθJC` beside a value offered as θJA is refused,
because one real vendor labels a row `RθJC` and calls it "Junction to Ambient"
in the prose, and 3 °C/W to still air does not exist for a 3 mm package.

A refused value is **kept and shown** with its reason, not dropped silently: a
field that stayed empty and a field that was offered 3.0 and refused need
different work from you.

**`--pages` printing zero characters on every page means it is a scan.** Open
the PDF and read the image yourself, then offer it with `--vision`. That marks
the values `vision` rather than `read`, because audit 3 cannot run without
text — a real weakening, recorded rather than smoothed over.

Readings are cached by the PDF's **content hash**, so a datasheet is read once
ever — including the part you read.

**Then write the manifest:**

```bash
PYTHONPATH="$PCBREVIEW_HOME" python3 -m pcbreview.parts project/ --write --watts U3=0.62
```

`--watts` is the one number nothing can read. **`dissipation_w` is not in the
datasheet** — it is an operating-point calculation: *0.62 W is (5.0 − 3.3) ×
365 mA at the worst-case load*. Work it out with the user, or leave it out.
Leaving it out is a real answer: the part is written `dissipation_stated:
false`, the loader's own third state, and the check then reports **how much the
part can dissipate** before it reaches its rating rather than reading a missing
load as nought watts.

The manifest is validated by `thermal.load` **before** it lands — a file this
wrote that the audit then refused would be worse than none — and a hand-written
one is copied aside once before the first overwrite, because a YAML round trip
does not keep comments and the comments are where the reasoning lives.

**Writing it makes the review on screen stale.** The manifest is an *input* to
the audit, so re-run `pcbreview.run`; do not patch findings in your head.

### What `parts` cannot do, and what you do about it

**A blocked row is a specific question with the evidence attached.** Read them
and put each to the user by designator. Four shapes, and each needs a different
answer:

| the row says | what you do |
|---|---|
| *no datasheet for `C…` was supplied* | ask for that PDF, by LCSC code |
| *this symbol carries no LCSC code* | ask the user what the part is. Nothing can resolve it |
| *this document has no text layer at all* | it is a scan. `--pages` it to confirm, read the image yourself, then `--read … --vision` |
| *no designator to attach it to* | its filename carries no LCSC code that anything on the board matches. If you can see which part it is, `--attach <pdf>=<REF>` records that; if it belongs to no part on this board, say so and do not drop it |
| *this part dissipates and has no junction* | an inductor, a shunt, a fuse. `thermal.load` has no entry shape for it and **no check here computes its temperature** — size it from its own datasheet and say so in the review |

That last one is not hypothetical: on one project, of three datasheets and four
semiconductors, the **one document that read completely belonged to no part on
the board**. One of three documents and zero of four parts, and the two counts
point at different work.

### What is in the parts table, and why that is not a designator prefix

Two doors, and they answer different questions:

* **it has a junction** — a `U`, `Q`, `D` and friends, by designator. These need
  θJA and Tj(max), and the thermal manifest has an entry shape for them;
* **it dissipates** — either its own description says so (`shunt`, `current
  sense`, `regulat`, `mosfet`, …) or it is a passive with a **stated current
  rating of an amp or more**. `L4  1.5 µH 2.7 A` is somebody sizing a part for
  current; `L1  33 nH` is not.

The second door was missing and its absence was expensive. On one four-layer
board it adds **five 1 W 20 mΩ current-sense resistors**, and on a six-layer
one a 2.7 A power inductor — parts whose I²R and I²·DCR losses are among the
commonest thermal problems there are, and which had no row, no question and no
mention.

**A part with no junction is listed and said to be unmodelled.** Nothing here
computes its temperature rise, and saying that is the whole reason it is in the
table. Size it from its own datasheet and put the number in your report.

### The parts nothing could classify — resolve them before you ask

Beside the shortlist, the same finding lists the parts nothing could classify
**either way**: their symbol carries no description, or a description that is
only a catalogue number, or a class word with no rating in it — the last is why
a part described as `Schottky diode` could be a 3 A rectifier or a 200 mA
signal part and nothing here can tell. They are neither on the shortlist nor
excluded from it, and the whole point of the list is that a silence about them
is not a pass.

`pcbreview.parts` resolves the ones carrying an LCSC code, if you have a local
catalogue. For the rest, **tell the user by designator that the part needs them
to say what it is before it can be reviewed** — not as a footnote. These are
parts whose thermal behaviour is unknown, and reporting the board's thermals
without saying so presents an incomplete analysis as a complete one.

A catalogue lookup is not a datasheet and does not become one. If it gives a
class and a current rating but no θ_JA, the part still goes in with
`theta_ja_stated: false`, and you still ask for the PDF if it turns out to
matter.

### Four rules, each of which exists because it was got wrong

**Never read a thermal number from a symbol field.** Measured across 782
symbols in eight real designs: zero usable thermal fields. People are careless
about those fields and will not know they are wrong.

**Never follow a datasheet URL found in a symbol field.** Two of them held a
part number instead of a link. Ask the human for the PDF.

**A datasheet means a PDF the user handed you directly. Nothing else counts.**
Not a link in a symbol field, not one you found on the web, not your own
recollection of the part. If the number did not come out of a document they
gave you, the part has no entry — and *"no datasheet was supplied for U7"* is
the correct output, not a failure.

**Every datasheet the user gives you gets a row — all of them, not just the
ones the shortlist asked for.** The shortlist says which PDFs to go and *find*;
it has no authority over one that has already arrived. Parts with thin
datasheets are second-source parts, which is exactly where the risk is.

Entering a part that turns out to dissipate almost nothing costs you nothing:
below 10 mW the check reports it as `info` — "entered, thermally negligible" —
rather than demanding a θ_JA that cannot matter. So enter it and move on.

**A conclusion that exists only in your reply will not survive the next run.**
If you notice in prose that a part dissipates 1.78 W and do not write it into
the manifest, the next audit will not know.

**Use `--pages` rather than your own PDF tooling.** It is the same text the
audit checks your quote against, so a quote copied from it matches and a quote
retyped from a rendered page may not. Your harness will probably suggest `Read`
with a `pages` parameter; on a machine without poppler that fails immediately,
and on a machine with it you get a *rendering* rather than the extracted text.
`Read` the PDF directly only when `--pages` says the document is a scan — then
the image is the only thing there is.

See `fixtures/example.thermal.yaml` for the format and both entry styles.
