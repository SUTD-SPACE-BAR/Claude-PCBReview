# Finding the tool, and when something fails

Read this when a command does not resolve, or exits with something you did not expect.

## Step 0 — locate the tool. Do this once, before anything else.

`pcbreview` is a plain Python package sitting beside `SKILL.md`, so **`python3
-m pcbreview.audit` only resolves if Python can see that directory** — and you
will be running from the user's project, not from here.

Resolve it once and then **prefix every single command with it**. Do not rely
on `export` persisting: most agent harnesses spawn a fresh shell per tool call,
so the working directory survives and exported variables do not. Both outside
sessions hit this and both ended up prefixing every command, which is the right
answer — just write the prefix out every time.

It honours `$PCBREVIEW_HOME` if the user set one, and otherwise finds the
install itself:

```bash
export PCBREVIEW_HOME="${PCBREVIEW_HOME:-$(ls -d "$HOME/.claude/skills/pcbreview" ".claude/skills/pcbreview" 2>/dev/null | head -1)}"; echo "$PCBREVIEW_HOME"
```

**Do not assume the environment variable is already set.** A shell profile
sets it for the user's own terminal, but the shell you run commands in does
not necessarily read that profile — so relying on it is exactly how the first
command of a session fails. Resolving it yourself costs one line and always
works.

If that prints an empty line, the skill is somewhere else. Ask the user where
they unzipped it, or look:

```bash
find "$HOME" -maxdepth 6 -name SKILL.md -path '*pcbreview*' 2>/dev/null | head
```

Then every command below is prefixed with it:

```bash
PYTHONPATH="$PCBREVIEW_HOME" python3 -m pcbreview.audit board.kicad_pcb stackup.yaml
```

`ModuleNotFoundError: No module named 'pcbreview'` means one thing only: that
path is empty or wrong. It is never a broken install, and never a reason to
reinstall anything.

**On Windows**, the same idea in PowerShell:

```powershell
$env:PCBREVIEW_HOME = "$HOME\.claude\skills\pcbreview"
$env:PYTHONPATH = $env:PCBREVIEW_HOME; python -m pcbreview.audit board.kicad_pcb stackup.yaml
```

**Every example below says `python3`; on Windows that is `python`.** `python3`
there usually hits the Microsoft Store stub and fails confusingly. And set both
variables on the same line as the command, for the reason above.

**If KiCad is installed more than once** — which it is for anyone who upgraded
9 → 10 — say which one to use, and the matching `kicad-cli` is taken from
beside it automatically:

```powershell
$env:PCBREVIEW_KICAD_PYTHON = "C:\Program Files\KiCad\10.0\bin\python.exe"
```

## If something fails

**`no validated fabrication stackup`** — working as intended, and the message
already names the shipped stackups that fit this board. Show the user that list
and let them choose; `python3 -m pcbreview.stackups <project>` prints it again
with each entry's provenance. Only transcribe a screenshot when nothing fits,
and never invent one.

**A command exits `1` rather than `0`** — that is *reviewed and refused*, and
it is a correct outcome with a sentence attached. `2` is *the command was not
understood*: a bad path, a bad flag, a declaration naming no net. Do not "fix"
a board over an exit code of 2.

**`no Python with pcbnew found`** — KiCad is not where the tool looked. The
error lists what it tried; `PCBREVIEW_KICAD_PYTHON` fixes it. See INSTALL.md.

**`pcbnew … could not load <board>` naming two version numbers** — the KiCad
that was found is **older than the board's file format**. It is never a broken
install and never a corrupt board. Point at the newer one:

```bash
PCBREVIEW_KICAD_PYTHON="/path/to/KiCad/10.0/bin/python3"
```

The matching `kicad-cli` is then taken from beside it automatically, so
rendering and DRC follow. `PCBREVIEW_KICAD_CLI` overrides that separately if
you need it.

**`AttributeError: 'NoneType' object has no attribute 'Zones'`** — the same
thing, from an older build of this skill that did not check. Same fix.

**`kicad-cli could not plot …: Failed to load board`** — again the same thing,
this time for the renderer: a `kicad-cli` older than the board. The error now
says so; set `PCBREVIEW_KICAD_PYTHON` and the sibling `kicad-cli` is used.

**A stderr line about `wxApp` and a failed `traits` assertion** — harmless,
printed by `pcbnew` on import outside the GUI. Ignore it, but do not filter
stderr with a blanket `grep -v assert`: real errors contain that word too.

**`verify` reports a target off by more than 3%** — you misread the
screenshot. Do not proceed; re-read it.
