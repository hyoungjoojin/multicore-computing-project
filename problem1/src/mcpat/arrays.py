"""Per-array SRAM costs for tables McPAT does not model, taken from McPAT's own array model.

McPAT's "Global Predictor" is a plain CACTI array sized from
global_predictor_entries x global_predictor_bits, so each table is costed by
rendering a run's McPAT input with core 0's global predictor resized to that
table and solving read/write energy from two runs that differ only in the
write count.
"""

import fcntl
import json
import re
from dataclasses import asdict, dataclass
from pathlib import Path

from core import shell
from mcpat import output

CALIBRATION_K = 330
BRANCHES = 1e8


@dataclass(frozen=True)
class ArrayCost:
    read_j: float
    write_j: float
    leakage_w: float
    area_mm2: float


def costs(binary: Path, xml: str, arrays: dict[str, tuple[int, int]], cache: Path) -> dict[str, ArrayCost]:
    return {name: _cost(binary, xml, *_packed(*geometry), cache) for name, geometry in arrays.items()}


def _packed(entries: int, bits: int) -> tuple[int, int]:
    if bits >= 8:
        return entries, bits
    return max(entries * bits // 8, 1), 8


def _cost(binary: Path, xml: str, entries: int, bits: int, cache: Path) -> ArrayCost:
    cache.mkdir(parents=True, exist_ok=True)
    path = cache / f"{entries}x{bits}.json"
    with (cache / f"{path.name}.lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if path.exists():
            return ArrayCost(**json.loads(path.read_text()))
        resized = _set(_set(xml, "global_predictor_entries", entries), "global_predictor_bits", bits)
        seconds = _stat(xml, "total_cycles") / (_param(xml, "clock_rate") * 1e6)
        low = _run(binary, resized, 0.0, cache / f"{entries}x{bits}-0")
        high = _run(binary, resized, BRANCHES, cache / f"{entries}x{bits}-1")
        write_j = (high["Runtime Dynamic"] - low["Runtime Dynamic"]) * seconds / BRANCHES
        read_j = (low["Runtime Dynamic"] * seconds - 0.1 * BRANCHES * write_j) / BRANCHES
        cost = ArrayCost(
            read_j=read_j,
            write_j=write_j,
            leakage_w=low["Subthreshold Leakage"] + low.get("Gate Leakage", 0.0),
            area_mm2=low["Area"],
        )
        path.write_text(json.dumps(asdict(cost)))
        return cost


def _run(binary: Path, xml: str, mispredictions: float, rundir: Path) -> dict[str, float]:
    rundir.mkdir(parents=True, exist_ok=True)
    xml = _set_stat(_set_stat(xml, "branch_instructions", BRANCHES), "branch_mispredictions", mispredictions)
    (rundir / "input.xml").write_text(xml)
    log = rundir / "output.txt"
    shell.run([binary, "-infile", rundir / "input.xml", "-print_level", "5"], log=log)
    return output.parse_global_predictor(log.read_text())


def _set(xml: str, name: str, value: float) -> str:
    return re.sub(rf'(<param name="{name}" value=")[^"]*', rf"\g<1>{value:g}", xml, count=1)


def _set_stat(xml: str, name: str, value: float) -> str:
    return re.sub(rf'(<stat name="{name}" value=")[^"]*', rf"\g<1>{value:g}", xml, count=1)


def _stat(xml: str, name: str) -> float:
    return float(re.search(rf'<stat name="{name}" value="([^"]*)"', xml).group(1))


def _param(xml: str, name: str) -> float:
    return float(re.search(rf'<param name="{name}" value="([^"]*)"', xml).group(1))
