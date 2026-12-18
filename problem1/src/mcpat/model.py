import math
from functools import partial
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

from core import shell
from core.types import KELVIN, Block
from gem5.result import Gem5Result
from mcpat import arrays, inputs, output

GRID_MIN_K, GRID_MAX_K, GRID_STEP_K = 300, 400, 10


class TemperatureOutOfRange(ValueError):
    pass


class McPATPowerModel:
    def __init__(self, binary: Path, template: Path, sim: Gem5Result, tech_nm: int, workdir: Path) -> None:
        self.binary = binary
        self.template = template
        self.sim = sim
        self.tech_nm = tech_nm
        self.workdir = workdir
        self._grid: dict[int, tuple[dict[str, Block], dict[str, Block]]] = {}

    def at(self, temps_c: dict[str, float]) -> dict[str, Block]:
        return {name: self._interpolate(self._blocks, name, temp_c) for name, temp_c in temps_c.items()}

    def at_uniform(self, temp_c: float) -> dict[str, Block]:
        names = self._blocks(_bracket(temp_c + KELVIN)[0])
        return self.at(dict.fromkeys(names, temp_c))

    def l1_caches(self, temps_c: dict[str, float]) -> dict[str, Block]:
        names = self._l1(_bracket(min(temps_c.values()) + KELVIN)[0])
        return {name: self._interpolate(self._l1, name, temps_c[output.l1_host(name)]) for name in names}

    def _interpolate(self, grid: Callable[[int], dict[str, Block]], name: str, temp_c: float) -> Block:
        low, high = _bracket(temp_c + KELVIN)
        cold, hot = grid(low)[name], grid(high)[name]
        fraction = (temp_c + KELVIN - low) / GRID_STEP_K
        return replace(cold, leakage_w=_log_lerp(cold.leakage_w, hot.leakage_w, fraction))

    def render(self, temp_k: int) -> str:
        return inputs.build(self.template, self.sim, self.tech_nm, temp_k)

    def _blocks(self, temp_k: int) -> dict[str, Block]:
        return self._at_grid(temp_k)[0]

    def _l1(self, temp_k: int) -> dict[str, Block]:
        return self._at_grid(temp_k)[1]

    def _at_grid(self, temp_k: int) -> tuple[dict[str, Block], dict[str, Block]]:
        if temp_k not in self._grid:
            self._grid[temp_k] = self._run_mcpat(temp_k)
        return self._grid[temp_k]

    def _run_mcpat(self, temp_k: int) -> tuple[dict[str, Block], dict[str, Block]]:
        rundir = self.workdir / f"{temp_k}K"
        rundir.mkdir(parents=True, exist_ok=True)
        xml, out = rundir / "input.xml", rundir / "output.txt"
        rendered = self.render(temp_k)
        up_to_date = xml.exists() and xml.read_text() == rendered and out.exists() and output.is_complete(out.read_text())
        if not up_to_date:
            xml.write_text(rendered)
            shell.run([self.binary, "-infile", xml, "-print_level", "5"], log=out)
        text = out.read_text()
        return output.parse(text), output.parse_l1(text)


class ConstablePowerModel:
    """Rename-unit power plus the SRAM tables that stable load elimination adds (Bera et al., ISCA'24).

    The eliminated loads already drop out of the LSU and L1D activity gem5
    reports. This adds the stable load detector (read per renamed candidate
    load, written per training load) and, for the identity rule, the
    pure-op producer table and a per-physical-register identity file, charged
    per counted access, or per renamed instruction (an upper bound) when the
    build does not count them. Arrays are costed
    with McPAT's array model (mcpat.arrays) and leak like the rename unit.
    """

    SLD_BITS = 16 + 48 + 64 + 5 + 1
    IDENTITY_BITS = 16 + 4 * 12 + 12
    ID_FILE = (256, 12)
    IDENTITY_MODES = ("Identity", "Plus")

    def __init__(self, base: McPATPowerModel, sim: Gem5Result, cache: Path) -> None:
        self.base = base
        self.sim = sim
        self.cache = cache
        self._costs: dict[str, arrays.ArrayCost] | None = None
        self._reference: dict[str, Block] | None = None

    @classmethod
    def applies(cls, sim: Gem5Result) -> bool:
        return sim.core_stat(0, "constable.loads", optional=True) > 0

    def at(self, temps_c: dict[str, float]) -> dict[str, Block]:
        return self._add(self.base.at(temps_c))

    def at_uniform(self, temp_c: float) -> dict[str, Block]:
        return self._add(self.base.at_uniform(temp_c))

    def l1_caches(self, temps_c: dict[str, float]) -> dict[str, Block]:
        return self.base.l1_caches(temps_c)

    def _add(self, blocks: dict[str, Block]) -> dict[str, Block]:
        costs = self._array_costs()
        if self._reference is None:
            self._reference = self.base.at_uniform(arrays.CALIBRATION_K - KELVIN)
        seconds = max(self.sim.stat("simSeconds"), 1e-12)
        added = dict(blocks)
        for i in range(self.sim.cores):
            rnu = blocks[f"core{i}_RNU"]
            stat = partial(self.sim.core_stat, i, optional=True)
            renamed = stat("rename.renamedInsts")
            accesses = {"sld": (stat("constable.loads"), stat("constable.trained"))}
            if "identity" in costs:
                if "constableIdentityGate" in self.sim.core_config(i):
                    producers = stat("constable.producerAccesses")
                    accesses["identity"] = (producers, producers)
                    accesses["ids"] = (stat("constable.idReads"), stat("constable.idWrites"))
                else:
                    accesses["identity"] = (renamed, renamed)
                    accesses["ids"] = (2 * renamed, renamed)
            energy_j = sum(r * costs[n].read_j + w * costs[n].write_j for n, (r, w) in accesses.items())
            scale = rnu.leakage_w / max(self._reference[rnu.name].leakage_w, 1e-12)
            added[rnu.name] = replace(
                rnu,
                area_mm2=rnu.area_mm2 + sum(costs[n].area_mm2 for n in accesses),
                dynamic_w=rnu.dynamic_w + energy_j / seconds,
                leakage_w=rnu.leakage_w + scale * sum(costs[n].leakage_w for n in accesses),
            )
        return added

    def _array_costs(self) -> dict[str, arrays.ArrayCost]:
        if self._costs is None:
            core = self.sim.core_config(0)
            tables = {"sld": (core["constableEntries"], self.SLD_BITS)}
            if core["constableMode"] in self.IDENTITY_MODES:
                tables["identity"] = (core["constableIdentityEntries"], self.IDENTITY_BITS)
                tables["ids"] = self.ID_FILE
            self._costs = arrays.costs(self.base.binary, self.base.render(arrays.CALIBRATION_K), tables, self.cache)
        return self._costs


def _bracket(temp_k: float) -> tuple[int, int]:
    if not GRID_MIN_K <= temp_k <= GRID_MAX_K:
        raise TemperatureOutOfRange(
            f"{temp_k - KELVIN:.1f} °C is outside McPAT's leakage tables "
            f"({GRID_MIN_K - KELVIN:.0f}-{GRID_MAX_K - KELVIN:.0f} °C); likely thermal runaway"
        )
    low = GRID_MIN_K + int((temp_k - GRID_MIN_K) // GRID_STEP_K) * GRID_STEP_K
    low = min(low, GRID_MAX_K - GRID_STEP_K)
    return low, low + GRID_STEP_K


def _log_lerp(a: float, b: float, t: float) -> float:
    if a <= 0 or b <= 0:
        return a + (b - a) * t
    return math.exp(math.log(a) + (math.log(b) - math.log(a)) * t)
