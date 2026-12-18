# Problem 1: gem5 + McPAT + HotSpot

This is the glue code that connects three simulators: gem5 (performance),
McPAT (power) and HotSpot (temperature). A YAML file describes the
experiments. Everything runs in a container, and the output is one CSV of
results plus plots.

## Requirements

- Linux on x86-64, with KVM available at `/dev/kvm`. KVM boots the
  full-system workloads at near-native speed.
- Docker with the Compose plugin, and GNU Make.
- About 40 GB of free disk space: about 6 GB for the gem5 build and 17 GB for
  the PARSEC disk image.

## Usage

```sh
make setup                   # build the `simulator` image, run scripts/install.sh (see below)
make run                     # the Problem 1 sweep in configs/problem1.yaml
make run CONFIG=<yaml>       # any config
```

`make run` builds the patched gem5 variants, simulates every run, and writes
`out/results.csv` and `out/plots/`. Every step is idempotent: a finished gem5
run is reused as long as its inputs are unchanged, so rerunning `make run`
after a change only recomputes what changed and regenerates the report.

### Install

`scripts/install.sh` runs inside the container and is independent of any config. It
clones gem5 (v25.1.0.1), McPAT and HotSpot (v7.0) at the revisions pinned in
the script, builds them into `third_party/`, and downloads the gem5-resources
x86 kernel (4.19.83) and the PARSEC disk image (Ubuntu 18.04 with PARSEC 3.0).
The image is decompressed sparse and checked once against its MD5. Each step
is skipped when its output already exists.

The workloads are fixed by the assignment: blackscholes, canneal, freqmine
and streamcluster from PARSEC 3.0 with `simsmall` input, ROI only. Every
experiment runs all four.

## Structure

```
src/
  main.py        command line: run every experiment in a config, then write the report
  pipeline.py    wires the three simulators together for one run, and runs all runs in parallel
  report.py      results.csv and plots
  core/          config loading, shared data types, subprocess helper
  gem5/          patched builds for Problem 2, simulation, stats
    guest/       scripts that run inside gem5
  mcpat/         gem5 stats -> XML, output parsing, temperature-dependent power model
  hotspot/       floorplan, steady-state solve, leakage-temperature loop
configs/         experiment definitions
assets/          tool input templates (McPAT XML, HotSpot package config)
scripts/         install.sh: clone and build the simulators, download the PARSEC images
```

Each simulator package depends only on `core/`, except that `mcpat/` reads
gem5's results. `pipeline.py` is the only module that uses all three.

## Pipeline

`pipeline.run_one` runs one configuration:

```python
sim = simulate(config, run)                      # gem5 -> Gem5Result (stats + config.json)
power_model = McPATPowerModel(..., sim, ...)     # power of each block as a function of temperature
thermal_model = HotSpot(...)                     # temperature of each block for a given power
solution = electrothermal.solve(power_model, thermal_model, ...)
```

- Before any run, `make run` builds one patched gem5 per distinct Problem 2
  patch set. The unpatched build comes from `scripts/install.sh`.
- gem5 full-system workloads boot on KVM, switch to the O3 CPU at the ROI
  start marker, and stop at the ROI end marker. A watchdog restarts a guest
  whose boot stalls. A run is skipped when the hash of all its gem5 inputs
  matches the previous run.
- McPAT is only run at the temperatures the loop needs, and each result is
  reused while its XML input is unchanged.

### Leakage–temperature coupling

Leakage power grows with temperature, and temperature grows with power, so a
single McPAT → HotSpot pass is not self-consistent. At 22 nm, McPAT's chip
leakage is about 2.4 W at 330 K and about 23 W at 380 K. The flow therefore
iterates:

1. Start every block at the ambient temperature.
2. Compute each block's leakage at that block's own temperature.
3. Run HotSpot in steady state.
4. Repeat steps 2–3 until no block changes by more than `electrothermal.tolerance_c`.

McPAT only has leakage tables every 10 K between 300 and 400 K. It is run
lazily at the grid points the loop needs, and leakage is interpolated
log-linearly between them. A temperature outside that range, or a loop that
does not converge, is reported as thermal runaway.

## Configuration

A config can `extends:` another file. Each top-level section it sets replaces
that section of the base file.

| Section          | Meaning                                                                                  |
| ---------------- | ---------------------------------------------------------------------------------------- |
| `execution`      | `parallel_runs`, `run_timeout_hours`, boot-stall watchdog (all keys required)            |
| `hardware`       | Clock, cache sizes, memory size and cache ports; shared by gem5 and McPAT                |
| `mcpat`          | `technology_nm` and the `xml_template` in `assets/`                                      |
| `hotspot`        | `package_config` in `assets/` and the thermal `grid_size`                                |
| `electrothermal` | Leakage–temperature loop: `tolerance_c` and `max_iterations`                             |
| `variants`       | Per variant: `gem5_patches` (`../problem2/*.diff`) and `o3_params` (O3 SimObject overrides) |
| `experiments`    | Per experiment: `variants`, `core_counts` and `widths` (all four workloads always run), optional `samples` (independent checkpoints per run, default 1), and `speedup_baseline`, the run that speedup is normalized to |

The width sweep sets fetch, decode, rename, dispatch, issue and commit width.
Writeback and squash width keep gem5's defaults, because gem5's O3 model
crashes when writeback is only 2 wide.

## Known limits

- McPAT's absolute power is known to be inaccurate; compare configurations
  against each other instead of quoting absolute watts.
- Temperatures are steady state, computed from the average ROI power.
- The floorplan is synthetic: one tile per core built from McPAT areas, and
  uncore strips along the bottom.
- KVM fast-forwarding is not deterministic, so repeated runs of the same
  configuration can enter the ROI in slightly different states.
- The PARSEC image (`x86-parsec` 1.0.0) is tagged by gem5-resources for gem5
  up to 24.1. It runs on 25.1 through the deprecated `on_exit_event` API.
