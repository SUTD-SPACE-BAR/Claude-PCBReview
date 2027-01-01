# What the nets are for: the net-intent manifest, and the severity policy

Read this when the run has raised questions, or when the user says what a net carries, what it sits at, or that a check does not matter to them.

## The net-intent manifest

`<board>.netintent.yaml`, beside the board. **This is the only place the
user's own judgement enters the audit**, and you write it from what they said.

The auditor sorts every net into `protocol`, `power` or `other`. That
inference is good at buses and rails and blind to anything else — on a real
board, more than half of all nets land in `other` for no better reason than
that nothing identified them.

**So an unidentified net is ranked at full severity, deliberately.** Custom
symbols under-name their pins constantly, and absence of evidence is not
evidence that a net does not matter. Nothing in the tool lowers a severity on
its own; the only thing that does is the user's own declaration here. Say so
if they ask why the list is long: the alternative was quietly demoting half
the board on no evidence.

What classification still decides is which nets reach the **power-scoped**
checks — `current_capacity` and `heat_path`. Those need real evidence of being
power: a pin name, a rail, a track over 0.2 mm wide, or the user saying so.

The standard case the inference gets wrong is a firing channel or any power
*output* that no power symbol drives — structurally invisible, and often the
most safety-relevant net on the board.

### Ask, then write it down with `pcbreview.facts`

**The questions are already written for you.** `pcbreview.run` ends with a
`QUESTIONS FOR THE USER` block: every finding's `intent_needed`, deduplicated
by (check, question) with the nets unioned and the evidence attached. On one
board that turns 103 rows into about a dozen — and each one is a question the
engine knows how to ask because the check that raised it knows what would
settle it.

```bash
PYTHONPATH="$PCBREVIEW_HOME" python3 -m pcbreview.facts project/
```

prints the same thing beside the **shortlist**: the nets nothing identified
that findings actually name. On a 229-net board that is 9 to 13 rows, and they
are the only rows where an answer changes a severity. `--all-nets` prints the
rest; `--measured` fills in what the copper actually carries, which is worth
having before you ask somebody what a net *must* carry.

**Ask about those nets, by name, before you draw conclusions.** Asking after
you have written the report is a wasted round trip — in one case on a
deployment burn wire.

Then record the answer:

```bash
PYTHONPATH="$PCBREVIEW_HOME" python3 -m pcbreview.facts project/ \
  --declare "/FIRE_CH*=power,current=5.0,rise=60,note=igniter, ~1 s per flight" \
  --declare "/TP*=other,note=test points, probed once at bring-up"
```

The spec is `net=class` plus any of the fields below; the note is taken off the
end, so its commas are its own. The classes are `power`, `protocol` and `other`.

| field | says | used by |
|---|---|---|
| `,current=5` | amps it carries | `current_capacity`: a verdict instead of a fact |
| `,rise=60` | the rise allowed on it, C | the same |
| `,voltage=12` `,vmax=14.4` | what it sits at, and the most it reaches | `component_voltage`, `partmerge` |
| `,switched=yes` | this supply can be off while others are on | `supply_off` |
| `,kind=switching` | it swings hard, though no pin name says so | `noisy_pour` |
| `,kind=quiet` | it does not, though a pin name says so | the same |
| `,note=…` | why, in the user's words | whoever reads the report |

An edit keeps what it does not mention: adding a current today does not erase a
voltage stated yesterday.

Two more things go in the same file and are not about one net:

```yaml
limits: {crosstalk_pct: 9}      # noise at a chip's INPUT, % of the neighbours' swing
pairs: [["/RF_A", "/RF_B"]]     # a differential pair nothing recognised
```

`pcbreview.facts … --limit crosstalk_pct=9` writes the first. It is a limit on a
measurement, so findings are then ranked against the user's number and not the
built-in 2%. **Ask for it when crosstalk findings are what the review turns on.**

What `--declare` guarantees, and why each clause is there:

* **the merge is safe.** An exact match updates in place; a net covered by a
  glob gets its own line inserted *above* that glob, so declaring one of eight
  `/FIRE_CH*` nets does not silently re-declare the other seven;
* **it is validated by the engine's own loader before it lands**, so a file the
  audit would refuse never becomes your file;
* **a hand-written manifest is copied aside once** before the first overwrite,
  because a YAML round trip drops the comments the reasoning lives in;
* **a declaration matching no net on the board is refused, not written.** It
  would write cleanly, load cleanly and change nothing — so the next review
  reports the same severity and the user concludes their file was ignored.
  `--force` overrides.

**On Windows, quote the whole argument or a POSIX-emulating shell will eat the
leading slash.** Git Bash rewrites a bare `/GND` into `C:/Program
Files/Git/GND` before Python sees it. The refusal above catches it and says so,
but quoting is cheaper: `--declare "/GND=power"`, or `MSYS_NO_PATHCONV=1`.

**Writing marks the review stale.** The manifest is an *input* to the audit, so
re-run `pcbreview.run`; the facts table shows an edit immediately and still
reports `declared: false` until a run has actually read it, which is the honest
state and not a bug.

**You may write a first cut yourself, provided every inferred entry says so in
its `note`.** The user correcting a concrete file beats them answering an
abstract question. Infer **promotions only** — never infer a demotion, because
that is the one direction that hides findings.

```bash
--declare "/BURN_A=power,note=INFERRED, NOT STATED BY THE USER: runs to a 2-pin JST labelled BURN over ~110 mm of 0.25 mm track. Confirm or delete this entry."
```

Then ask about the specific nets, by name, with what you inferred and why.

Patterns are `fnmatch` against **board** net names — schematic and board net
names do not round-trip through KiCad, so match on what the board calls them.
First match wins. A pattern matching nothing is reported rather than ignored,
and `--declare` refuses one outright.

The file itself is plain YAML and you may hand-edit it; `--declare` is the
route that cannot get the merge wrong. See `fixtures/example.netintent.yaml`.


### Current, and the temperature rise it is allowed to cause

**Ampacity is now reported for every power net, always.** With no declared
current it is an `info` — *"this net carries 1.65 A at a 10 C rise"* — because
that is a fact about the copper. Declare the current and it becomes a verdict.

```yaml
nets:
  - match: "/FIRE_CH?_DRAIN"
    net_class: power
    current_a: 5.0            # what it actually carries
    rise_c: 60                # what rise is acceptable ON THIS NET
    note: "igniter firing current, ~1 s, once per flight"
```

`current_a` is **the one fact only the designer can supply**, and it is what
turns a number into a pass or a fail. Ask for it on anything that carries
power.

**`rise_c` defaults to 10 C and the default is deliberately strict.** Every net
is judged against a continuous 10 C rise unless the user has said it may run
hotter. That will produce false positives on pulsed conductors, and that is the
intended trade — the ruling, in the user's words: *"We must ALWAYS prefer false
positives and pestering the user with questions and clarifications, than
silently pass something."*

**So when a net might not be continuous, ask.** A firing channel, a burn wire,
an inrush path, a solenoid — infer what you can from the schematic and the net
name, and where you cannot, put the question to the user:

> `/FIRE_CH1_DRAIN` is 0.600 mm throughout, which carries 1.65 A continuously at a
> 10 °C rise — a third of the 5 A you mentioned. If these fire briefly rather
> than continuously, how long, and what rise is acceptable? At 60 °C the same
> copper carries about 4 A.

Then write the answer down. **Continuous nets need no `rise_c`** — the 10 C
default is the right judgement for them.

One thing this does *not* model: a genuine thermal transient. A 1 s pulse on a
thin outer trace is a substantial fraction of the way to steady state, so
`rise_c` is a stated allowance, not a solved cooling curve. Say so when you use
it.

**A `/` inside a net's own name is written `{slash}`, and your pattern must be
too.** KiCad escapes it that way in hierarchical labels, sheet pins *and* board
net names, and nothing here unescapes it. So a pin the schematic draws as
`SHDN/VIO` is `…SHDN{slash}VIO` on the board, and:

```yaml
- match: "*SHDN/VIO*"        # matches NOTHING, silently
- match: "*SHDN{slash}VIO*"  # correct
```

Every real design has some: any pin labelled with two functions
(`PTB4/IRQ11`, `SHDN/VIO`, `20/A6`) becomes a net name carrying `{slash}`. The
leading `/` of a *sheet path* is a real slash and stays a real slash; only a
`/` that was part of the label's own text is escaped. When in doubt, read the
name out of the run's own output and paste it rather than retyping it.

**It demotes as well as promotes, and demotion is now load-bearing** — it is
the only thing anywhere that lowers a severity. Test points, spare nets and
nets the user has told you they do not care about are legitimate things to
quieten, and this is the only way to do it:

```yaml
nets:
  - match: "/TP*"
    net_class: other
    note: "test points, probed once at bring-up"
```

See `fixtures/example.netintent.yaml`.

## The severity policy — when the user says a check is not their problem

`<board>.severity.yaml`, beside the board. KiCad's *Violation Severity* page,
for this tool. `pcbreview.run` reads it, applies it after both audits and
before the report is selected, and says in the assumptions what it withheld.

```yaml
# severity policy, written by pcbreview.
enabled: true

checks:
  field_hygiene: ignore      # "our symbol library is a known mess; stop telling me"
```

**There are exactly two levels, `report` and `ignore`, and that is the
interesting part.** Setting a severity by hand is deliberately not possible:
the engine computes severity from a threshold on a measured quantity, so a
severity somebody typed would be a number with nothing behind it. An earlier
version did allow it; policies still carrying `major:` or `minor:` are read and
those lines are **dropped rather than honoured**, and the run says so.

Four things about it, and each one is why it is safe:

* **`ignore` still runs the check and still measures.** It withholds the
  findings from the ranking. **It is not a pass**, and the count is stated —
  *"12 finding(s) are held out of the ranking by your severity policy"* —
  rather than a shorter list being shown quietly;
* **nothing is destroyed.** `enabled: false` restores every withheld finding at
  once without deleting a line of the file;
* **it needs no re-measurement.** A policy withholds; it computes nothing. The
  audit is not re-run because of one — though `pcbreview.run` is a fresh
  process, so in practice you do re-run, and the solve cache makes that cheap;
* **a policy that will not parse is NOT silently treated as absent.** The run
  says the policy could not be read and was not applied, and every finding is
  at the severity its check computed. A review that looks like it honoured the
  user's settings and did not is the worst outcome available here.

**Write one only when the user asks**, and say in your report that a policy was
in force and what it held back. It and a net-intent declaration are the only
two things in this tool that quieten a finding, and both exist because the user
said so — never because a finding looked unimportant to you.
