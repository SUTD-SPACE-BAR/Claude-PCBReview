# A second review, when the manifests are already there

Read this when the board already has a `<board>.*.yaml` or a `review/` folder beside it. To compare two versions of a board, read `changes.md`.

Everything above is written for a cold start. **If the board already has
`<board>.stackup.yaml`, `<board>.thermal.yaml`, `<board>.netintent.yaml` or a
`review/` folder beside it, an earlier session wrote them and the flow is
different.** A session with no guidance here invented a policy, and said in as
many words that a different session would have invented a different one — so
this is the policy:

**Look before you run anything** — and the cheapest look is the run itself:
`pcbreview.run`'s inputs card lists every manifest it found and section 5 lists
every one it read. If you want it before committing to a review:

```bash
PYTHONPATH="$PCBREVIEW_HOME" python3 -m pcbreview.stackups project/   # what is bound, and from where
ls -la "$(dirname board.kicad_pcb)" | grep -E 'stackup|thermal|netintent|severity|review'
```

1. **Read every manifest you find, and say in your report that you did**,
   naming each file. They are inputs, and a review that does not say which
   inputs it had is not reproducible. `report.assumptions` lists them too.
2. **Do not regenerate a manifest that exists.** The stackup was transcribed
   from a screenshot you may not have, the thermal entries came from PDFs that
   were handed over in a session you cannot see, and the net-intent manifest is
   the user's own judgement. Re-deriving any of them silently replaces evidence
   with inference.
3. **Merge, never rename, into an existing `<board>.netintent.yaml`.** The
   audit prints `proposed.netintent.yaml`, which is a *generated inference over
   every net*. Renaming it over a curated manifest destroys the one thing in
   this tool that is the user's. The run now says so itself when the file
   exists — but check anyway.
4. **A manifest can be wrong, and saying so is your job.** If a net-intent
   entry demotes something this run flags as `major`, report the finding *and*
   the declaration that quietened it. Demotion is the only thing anywhere that
   lowers a severity.
5. **Say what changed.** With a `review/` folder, each run prints
   `N resolved, N new, N changed severity` against the previous one, and which
   artefacts moved. Lead the report with that — on a second review it is more
   useful than the ranked list.

### Reading `review/latest.json`

`--review` writes `review/latest.json`, a copy of the newest run. It is the
cheap way to triage without re-parsing console output. The schema, exactly:

```
{"when": "2026-08-04T14-22-01", "board": "…",
 "artefacts": {"board": "<sha>", "schematic": "<sha>", …},
 "summary": {"board", "stackup", "findings", "by_severity",
             "checks_run", "checks_skipped", "seconds"},
 "findings": [ … ]}
```

Each entry in `findings` has these keys and no others:

`check`, `severity`, `score`, **`title`**, `nets`, `layers`, `location`,
`measurement`, `basis`, `assumption`, `intent_needed`, `confidence`.

**The headline is `title`. There is no `message` key** — a reporter guessed
that one and got a `KeyError`. `geometry` is deliberately absent: it is
un-serialisable and it is the coordinates this tool exists to keep out of your
reasoning.

```python
import json, collections
run = json.load(open("review/latest.json"))
print(run["summary"]["by_severity"])
print(collections.Counter(f["check"] for f in run["findings"]
                          if f["severity"] in ("critical", "major")))
for f in run["findings"]:
    if f["severity"] == "critical":
        print(f["check"], "|", f["title"], "|", f["nets"])
```
