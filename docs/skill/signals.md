# Questions about one signal

Read this for: will this clock ring, how wrong does a sense chip read, what runs
near a switching pour. Routing is in `routing.md`.

## Will it ring, and does it need its series resistor?

```bash
PYTHONPATH="$PCBREVIEW_HOME" python3 -m pcbreview.ringing project/ --net /CLK \
  --driver U1.29 --load U2.15=7 --load U3.15=7 --freq 8 --edge 5.2 --series 0 --series 33
```

It simulates the net **as routed** — branches, vias, the impedance of each piece from
the stackup — and gives each input's peak, undershoot, and how long it reads high and
low. `DOUBLE CLOCK` means an input reads high, falls below the low threshold and
reads high again in one cycle. That is a fault, not a margin.

- `--edge` is the pin's 10-90% edge **at its speed setting**, and `--load` each
  input's capacitance. Both are in the datasheets. Repeat `--edge` to compare settings.
- Every edge is also run at 40% of it. The datasheet gives the slowest edge a pin may
  have, and the fast chip is the one that fails in the field. **Quote the fast one.**
- A resistor already on the board: name both nets and `--link R1.1,R1.2=33`.
- Not modelled: losses, coupling, a driver whose resistance changes. Say so.

## How wrong does a current-sense chip read?

The review's `kelvin_sense` gives it in per cent. For one board on its own:

```bash
PYTHONPATH="$PCBREVIEW_HOME" python3 -m pcbreview.sense project/ --amps 10
```

The error is the load-carrying copper between each tap and the shunt's own pad, over
the shunt's value. **It needs no current**: error and signal grow together. Without a
power path for those nets it takes the worst place the load could connect, so it is
an upper bound, and declaring the path makes it the answer.

## What runs near a pour that switches?

The review's check `noisy_pour`. On its own, with nets you name:

```bash
PYTHONPATH="$PCBREVIEW_HOME" python3 -m pcbreview.noise project/ --noisy "MOTOR_[AB]"
```

`crosstalk` compares tracks with tracks; this compares them with switch nodes and
motor outputs, which move by the whole supply. **Read which pours it took first.** It
finds them from converter and driver pins, never from net names, because KiCad had
named one switch node after a capacitor. If one you know of is missing, name it here
or declare it `kind=switching`. A feedback, sense, reset or analogue line on this
list matters; a push-pull output rarely does.

## What field does the board's own current make at the magnetometer?

```bash
PYTHONPATH="$PCBREVIEW_HOME" python3 -m pcbreview.strayfield project/ --at U4 \
  --flow "+5V,U1.3,J2.1,0.4" --flow "GND,J2.2,U1.2,0.4"
```

Ask this of every board with a compass on it. A supply track 3 mm away makes about 60 uT
per amp, as much as the Earth, and it moves with the load, so no calibration removes it.
The current is solved in the real copper; each `--flow` is a net, the pads it leaves, the
pads it reaches and the amps. **Give the ground its flow back too.** A field that stays
when the current stops is a magnetised part, and this cannot see one.
