# Problem 2: Constable and Constable+ in gem5

Stable load elimination (Constable, Bera et al., ISCA'24) and the proposed
extensions, as patches to gem5's O3 CPU. They are evaluated with the Problem 1
flow (gem5 → McPAT → HotSpot) at 4 cores, 4-wide, on the same four PARSEC
workloads.

## Contents

```
constable.diff          Constable plus the Constable+ modes, selected by the constableMode O3 parameter
constable-gated.diff    constable.diff plus watch-filtered identity tracking (constableIdentityGate)
configs/problem2.yaml   variants and experiments
out/report.html         results, plots and all recorded metrics
out/results.csv         one row per run and experiment
```

## How to execute

Everything runs from `problem1/`, with the same requirements as Problem 1 (see
`../problem1/README.md`).

```sh
cd ../problem1
make setup       # once: build the image, install gem5, McPAT, HotSpot and the PARSEC image
make problem2    # same as: make run CONFIG=../problem2/configs/problem2.yaml
```

`make problem2` does the whole flow:

1. For each distinct diff, creates a gem5 worktree in
   `problem1/third_party/gem5-<hash>`, applies the diff with `git apply` and
   builds it (about 20 minutes per diff).
2. Simulates every run in the config: a KVM checkpoint at the PARSEC ROI
   start per workload and sample, then the ROI on O3 with the variant's
   parameters.
3. Runs McPAT and HotSpot on each run and writes `out/report.html` and
   `out/results.csv`.

Finished runs are cached, so running it again only regenerates the report.

## Variants

All variants use the same hardware configuration (`problem1/configs/problem1.yaml`, 4 cores, 4-wide).

| variant | diff | `o3_params` |
|---|---|---|
| `baseline` | none | none |
| `constable_off` | `constable.diff` | `constableMode: Off` (patch applied, feature off) |
| `constable` | `constable.diff` | `constableMode: Constable` (original technique) |
| `identity` | `constable.diff` | `constableMode: Identity` (value-identity rule only) |
| `lqfree` | `constable.diff` | `constableMode: LqFree` (load-queue-free elimination only) |
| `plus_ungated` | `constable-gated.diff` | `constableMode: Plus` |
| `plus_gated` | `constable-gated.diff` | `constableMode: Plus`, `constableIdentityGate: true`, `constableIdentityEntries: 128` |

Experiments:

- `main`: `baseline`, `constable`, `plus_ungated` and `plus_gated`, 3 samples
  (independent checkpoints) each.
- `ablation`: every variant, 1 sample.
