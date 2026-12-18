import fcntl
import hashlib
import json
import logging
import shutil
import time
import uuid
from collections.abc import Callable
from pathlib import Path

from core import shell
from core.config import Config, Run
from gem5 import build
from gem5.result import Gem5Result

log = logging.getLogger(__name__)

GUEST_SCRIPT = Path(__file__).parent / "guest" / "simulate.py"
KERNEL = "vmlinux-4.19.83"
DISK = "parsec.img"
ROOT_PARTITION = "1"
COMMAND = (
    "cd /home/gem5/parsec-benchmark; "
    "source env.sh; "
    "parsecmgmt -a run -p {benchmark} -c gcc-hooks -i simsmall -n {cores}; "
    "sleep 5; "
    "m5 exit;"
)


def simulate(config: Config, run: Run) -> Gem5Result:
    outdir = config.run_dir(run) / "gem5"
    checkpoint = _checkpoint(config, run)
    spec = {**_guest_spec(config, run), "width": run.width, "params": run.variant.params, "checkpoint": str(checkpoint)}
    key = _cache_key(config, spec, (checkpoint / "id").read_bytes(), run.variant.patches)
    stamp = outdir / "inputs.sha256"
    outdir.mkdir(parents=True, exist_ok=True)
    with (outdir.parent / "gem5.lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if not stamp.exists() or stamp.read_text() != key:
            _gem5(config, run.variant.patches, spec, outdir, "roi_complete", run.id)
            stamp.write_text(key)
    return Gem5Result.load(outdir, run.cores, config.hardware["clock_ghz"])


def _guest_spec(config: Config, run: Run) -> dict:
    resources = (config.third_party / "resources").resolve()
    sample = {"sample": run.sample} if run.sample else {}
    return {
        **sample,
        "cores": run.cores,
        "hardware": config.hardware,
        "command": COMMAND.format(benchmark=run.workload, cores=run.cores),
        "kernel": str(resources / KERNEL),
        "disk": str(resources / DISK),
        "root_partition": ROOT_PARTITION,
    }


def _cache_key(config: Config, spec: dict, checkpoint_id: bytes = b"", patches: tuple[str, ...] = ()) -> str:
    h = hashlib.sha256()
    h.update(json.dumps(spec, sort_keys=True).encode())
    h.update((config.third_party / "gem5" / ".git" / "HEAD").read_bytes())
    h.update(GUEST_SCRIPT.read_bytes())
    h.update(checkpoint_id)
    for patch in patches:
        h.update(config.path(patch).read_bytes())
    return h.hexdigest()


def _checkpoint(config: Config, run: Run) -> Path:
    spec = _guest_spec(config, run)
    root = (config.third_party / "checkpoints").resolve()
    suffix = f"_s{run.sample}" if run.sample else ""
    final = root / f"{run.workload}_c{run.cores}{suffix}_{_cache_key(config, spec)[:12]}"
    root.mkdir(exist_ok=True)
    with (root / f"{final.name}.lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if (final / "id").exists():
            return final
        work = root / f"{final.name}.work"
        shutil.rmtree(work, ignore_errors=True)
        _gem5(config, (), spec, work, "roi_started", f"checkpoint {final.name}")
        (work / "cpt").rename(final)
        shutil.move(root / f"{work.name}.log", final / "gem5.log")
        (root / f"{work.name}-spec.json").unlink()
        shutil.rmtree(work)
        (final / "id").write_text(uuid.uuid4().hex)
    return final


def _gem5(config: Config, patches: tuple[str, ...], spec: dict, outdir: Path, done: str, label: str) -> None:
    attempts = 1 + config.execution["boot_retries"]
    for attempt in range(1, attempts + 1):
        try:
            _gem5_once(config, patches, spec, outdir, done, label)
            return
        except shell.CommandStalled:
            log.warning("%s: guest boot stalled (attempt %d/%d)", label, attempt, attempts)
    raise RuntimeError(f"{label}: guest boot stalled {attempts} times")


def _gem5_once(config: Config, patches: tuple[str, ...], spec: dict, outdir: Path, done: str, label: str) -> None:
    spec_file = outdir.parent / f"{outdir.name}-spec.json"
    log_file = outdir.parent / f"{outdir.name}.log"
    outdir.mkdir(parents=True, exist_ok=True)
    spec_file.write_text(json.dumps(spec, indent=2))
    for marker in ("roi_started", "roi_complete"):
        (outdir / marker).unlink(missing_ok=True)

    log.info("%s: simulating", label)
    shell.run(
        [build.binary(config, patches), "-d", outdir, GUEST_SCRIPT, spec_file],
        log=log_file,
        timeout_s=config.execution["run_timeout_hours"] * 3600,
        stalled=_boot_watchdog(outdir, config.execution["boot_stall_minutes"] * 60),
    )
    if not (outdir / done).exists():
        raise RuntimeError(f"{label}: gem5 exited before '{done}' (see {log_file})")


def _boot_watchdog(outdir: Path, limit_s: float) -> Callable[[], bool]:
    console = outdir / "board.pc.com_1.device"
    started = time.time()

    def stalled() -> bool:
        if (outdir / "roi_started").exists():
            return False
        last_output = console.stat().st_mtime if console.exists() else started
        return time.time() - max(last_output, started) > limit_s

    return stalled
