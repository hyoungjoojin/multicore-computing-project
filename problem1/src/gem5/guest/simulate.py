import json
import sys
from pathlib import Path

import m5
from gem5.components.boards.mem_mode import MemMode
from gem5.components.boards.x86_board import X86Board
from gem5.components.cachehierarchies.classic.private_l1_shared_l2_cache_hierarchy import (
    PrivateL1SharedL2CacheHierarchy,
)
from gem5.components.memory import DualChannelDDR4_2400
from gem5.components.processors.cpu_types import CPUTypes
from gem5.components.processors.simple_core import SimpleCore
from gem5.components.processors.switchable_processor import SwitchableProcessor
from gem5.isas import ISA
from gem5.resources.resource import DiskImageResource, KernelResource
from gem5.simulate.exit_event import ExitEvent
from gem5.simulate.simulator import Simulator

WIDTH_PARAMS = ("fetchWidth", "decodeWidth", "renameWidth", "dispatchWidth", "issueWidth", "commitWidth")


def configure_o3(core, spec: dict) -> None:
    for name in WIDTH_PARAMS:
        setattr(core, name, spec["width"])
    core.cacheLoadPorts = spec["hardware"]["cache_load_ports"]
    core.cacheStorePorts = spec["hardware"]["cache_store_ports"]
    for name, value in spec["params"].items():
        setattr(core, name, value)


def board_parts(spec: dict) -> dict:
    hardware = spec["hardware"]
    return {
        "clk_freq": f"{hardware['clock_ghz']}GHz",
        "memory": DualChannelDDR4_2400(size=hardware["memory_size"]),
        "cache_hierarchy": PrivateL1SharedL2CacheHierarchy(
            l1d_size=f"{hardware['l1d_size_kb']}KiB",
            l1i_size=f"{hardware['l1i_size_kb']}KiB",
            l2_size=f"{hardware['l2_size_kb_per_core'] * spec['cores']}KiB",
        ),
    }


def processor(spec: dict, cpu_type: CPUTypes) -> SwitchableProcessor:
    cores = [SimpleCore(cpu_type=cpu_type, core_id=i, isa=ISA.X86) for i in range(spec["cores"])]
    for core in cores:
        if cpu_type == CPUTypes.KVM:
            core.core.usePerf = False
        else:
            configure_o3(core.core, spec)
    return SwitchableProcessor(switchable_cores={"switch": cores}, starting_cores="switch")


def board(spec: dict, cpu_type: CPUTypes, checkpoint: Path | None) -> X86Board:
    x86 = X86Board(processor=processor(spec, cpu_type), **board_parts(spec))
    x86.set_mem_mode(MemMode.ATOMIC_NONCACHING if cpu_type == CPUTypes.KVM else MemMode.TIMING)
    x86.set_kernel_disk_workload(
        kernel=KernelResource(local_path=spec["kernel"]),
        disk_image=DiskImageResource(local_path=spec["disk"], root_partition=spec["root_partition"]),
        readfile_contents=spec["command"],
        checkpoint=checkpoint,
    )
    return x86


def mark(name: str) -> None:
    open(f"{m5.options.outdir}/{name}", "w").close()


def take_checkpoint(spec: dict) -> None:
    simulator = None

    def roi_begin():
        simulator.save_checkpoint(Path(m5.options.outdir) / "cpt")
        mark("roi_started")
        yield True

    simulator = Simulator(board=board(spec, CPUTypes.KVM, None), on_exit_event={ExitEvent.WORKBEGIN: roi_begin()})
    simulator.run()


def run_roi(spec: dict) -> None:
    def roi_end():
        m5.stats.dump()
        mark("roi_complete")
        yield True

    simulator = Simulator(
        board=board(spec, CPUTypes.O3, Path(spec["checkpoint"])),
        on_exit_event={ExitEvent.WORKEND: roi_end()},
    )
    mark("roi_started")
    simulator.run()


def main(spec_path: str) -> None:
    with open(spec_path) as f:
        spec = json.load(f)
    if spec.get("checkpoint"):
        run_roi(spec)
    else:
        take_checkpoint(spec)


if __name__ == "__m5_main__":
    main(sys.argv[1])
