# Binding the fabrication stackup

Every impedance, coupling and return-path number rests on this. Read it when a board has no stackup, when nothing shipped fits, or when `verify` reports a residual.

## 2. Bind a stackup — the library first, transcription only if it must be

```bash
PYTHONPATH="$PCBREVIEW_HOME" python3 -m pcbreview.stackups project/
```

lists the fab stackups this skill ships that have **this board's copper layer
count**, each with its provenance, and names the ones that do not fit and why.
Every entry is a transcription of something a fab published — never an
estimate, and an entry that cannot prove that is dropped at load rather than
offered.

**Show the user the list and let them choose.** Which stackup a board is being
built on is a fact about an order somebody placed; nothing here knows it, and
picking the only candidate for them is how a board gets reviewed against the
wrong dielectric. Then:

```bash
PYTHONPATH="$PCBREVIEW_HOME" python3 -m pcbreview.stackups project/ use JLC04161H-7628
```

writes `<board>.stackup.yaml` and **immediately re-solves every impedance
target from its own stated geometry against the number the fab published.**
That verification is the point of the command, not a nicety: it is what catches
a misread dielectric before it becomes a whole review of wrong impedances.

**Judge the residual against the solver's known bias, not against zero.** It
reads about −1.5% versus JLCPCB, most likely unmodelled solder-mask thickness,
so a target landing at exactly 0.0% would be as suspicious as one at +16%. The
panel says so itself. Anything the report marks `[OK]` is fine.

A stackup already beside the board is **never quietly replaced** — `use`
refuses, and `--replace` copies the old one aside first. It may be a
transcription somebody checked by hand against a screenshot, and losing that to
a mis-click is only noticed much later, when a number is wrong for a reason
nobody can find.

**When nothing shipped fits**, transcribe the fab's own table. Never
hand-author a dielectric constant; the transcriber derives ε_r from the glass
style in the material string.

```bash
PYTHONPATH="$PCBREVIEW_HOME" python3 -m pcbreview.stackup_cli init board.kicad_pcb
PYTHONPATH="$PCBREVIEW_HOME" python3 -m pcbreview.stackup_cli transcribe board.kicad_pcb rows.txt \
  --out board.stackup.yaml --name "JLC04161H-7628" \
  --target ohm=50,kind=se,layer=L1,bottom_ref=L2,width=0.3424,to_copper=0.508 \
  --target ohm=90,kind=diff,layer=L1,bottom_ref=L2,width=0.2672,spacing=0.2032,to_copper=none
PYTHONPATH="$PCBREVIEW_HOME" python3 -m pcbreview.stackup_cli verify board.kicad_pcb board.stackup.yaml
```

**`--out` is what creates the file.** Without it the YAML goes to stdout and
nothing is written, so `verify` would have nothing to read.

**The targets are the check on your transcription.** `verify` solves each one
and compares against the fab's own stated impedance. **Anything inside ±3% is
`[OK]`** — that is the number to judge by. The often-quoted −1.4% to −1.7% is
the residual for a *single-ended* target on a 4-layer stackup, which is what it
was calibrated on; coplanar differential targets land elsewhere and **a
positive residual is normal there**. Do not re-read the screenshot over a sign.

**On a 2-layer JLC stackup, expect `STK006` on the core row and do not treat it
as a transcription mistake.** Their 2-layer calculator names the core by
thickness and copper weight only and never states a glass style, so there is
nothing to derive ε_r from and the default is used. This makes transcribing the
impedance target matter **more** on 2-layer boards, not less: the target is the
only thing that constrains the core.

Two transcription rules that are easy to get wrong and silent when wrong:

- **`to_copper=none` is not the same as omitting `to_copper`.** "Non coplanar"
  in the calculator is a physical difference, not a missing field. Omitting it
  is refused, deliberately, because an absent key cannot be told apart from a
  forgotten one.
- **Transcribe every row.** Stopping halfway down a six-layer screenshot
  produces a plausible-looking four-layer board. This is refused against the
  board's actual layer count, but only if you gave the real board.

A stackup you transcribe is worth keeping. `PCBREVIEW_STACKUPS` points at a
directory of your own entries, loaded beside the shipped ones — see
`pcbreview/stackup_library/README.md` for the two files an entry needs.
