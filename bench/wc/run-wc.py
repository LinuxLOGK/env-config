#!/usr/bin/env python3
"""Collect the W_C smoke or comparison trials for one boot of the measurement VM."""

import argparse
from contextlib import contextmanager
import fcntl
from fractions import Fraction
import gzip
import hashlib
import json
import math
import os
from pathlib import Path
import signal
import subprocess
import sys


BENCH_DIR = Path(__file__).resolve().parent / "bench"
PINS = {
    "V0": ("73c1bf18579b05d3bd33f4fb54cf09f9a99f16f935609f80677f65e37c1af2d1",
           "40e6f8b06bce84057c93700109a318bd4e96db6a2d565c56481d8380c281e5a8"),
    "VIS": ("cbb769a5cb8aba0df7e908e3fd4362d8e7fd6b197ae5959a99323ef2bc94aee7",
            "0f1a1e805dba2f7bf1eed12efec30829fbbe12f451cd9e3a89e1f5fd6a14eb46"),
}
MODES = {"split": (16, 1024, 64, 1), "all": (4, 256, 256, 4)}
BUFFERS = {"net.core.optmem_max": 262144, "net.core.rmem_max": 8388608}


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def cmd(*argv):
    return subprocess.check_output(argv, text=True, timeout=15).strip()


def save(path, record):
    with path.open("x", encoding="utf-8") as stream:
        json.dump(record, stream, indent=2, allow_nan=False)
        stream.write("\n")


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def system_buffers():
    return {k: int(cmd("sysctl", "-n", k)) for k in BUFFERS}


def require_clear():
    namespaces = {line.split()[0] for line in cmd("ip", "netns", "list").splitlines()}
    require(not namespaces.intersection({"tx", "rx"}), "tx/rx namespace already present")
    require(not any((Path("/sys/class/net") / v).exists() for v in ("veth0", "veth1")),
            "veth0/veth1 already present")
    require(subprocess.run(["pgrep", "-x", "mc6bench"], stdout=subprocess.DEVNULL,
                           timeout=10).returncode == 1, "mc6bench already running or pgrep failed")


def check_boot(image):
    release = os.uname().release
    want_cfg, want_img = PINS[image]
    require(release == "5.4.214-team-" + image.lower(), "wrong kernel release: " + release)
    require(Path("/proc/sys/kernel/tainted").read_text().strip() == "0", "kernel tainted")
    require(not any(line.split()[0].startswith("vbox")
                    for line in Path("/proc/modules").read_text().splitlines()), "guest modules loaded")
    require(os.cpu_count() == 8, "expected 8 vCPUs")
    mem_kib = int(Path("/proc/meminfo").read_text().splitlines()[0].split()[1])
    require(7500 * 1024 <= mem_kib <= 8192 * 1024, "unexpected guest RAM")
    with gzip.open("/proc/config.gz", "rb") as f:
        config = hashlib.sha256(f.read()).hexdigest()
    require(config == want_cfg and digest(Path("/boot") / ("vmlinuz-" + release)) == want_img,
            "kernel image/config SHA-256 does not match the baseline")
    return dict(image=image, kernel=release, config_sha256=config, image_sha256=want_img,
                boot_id=Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
                tool_sha256=digest(BENCH_DIR / "mc6bench"), source_sha256=digest(BENCH_DIR / "mc6bench.c"),
                netns_sha256=digest(BENCH_DIR / "netns.sh"), memtotal_kib=mem_kib, vcpus=8)


@contextmanager
def trial_network(folder):
    require_clear()
    before = system_buffers()
    try:
        env = dict(os.environ, OPTMEM_MAX=str(BUFFERS["net.core.optmem_max"]),
                   RMEM_MAX=str(BUFFERS["net.core.rmem_max"]))
        subprocess.run(["bash", str(BENCH_DIR / "netns.sh"), "up"], env=env, check=True, timeout=30)
        require(system_buffers() == BUFFERS, "init namespace buffers not applied")
        rx_values = {}
        for name, expected in BUFFERS.items():
            # 5.4 may expose these global sysctls only in the initial netns.
            path = "/proc/sys/" + name.replace(".", "/")
            value = cmd("ip", "netns", "exec", "rx", "sh", "-c",
                        'if test -r "$1"; then cat "$1"; fi', "sh", path)
            rx_values[name] = int(value) if value else None
            require(not value or int(value) == expected, "rx buffer mismatch: " + name)
        save(folder / "buffers.json", {"original": before, "init": BUFFERS, "rx": rx_values})
        yield rx_values
    finally:
        try:
            subprocess.run(["bash", str(BENCH_DIR / "netns.sh"), "down"], check=True, timeout=15)
            # A partial setup can leave one end of a new pair in the init namespace.
            for link in ("veth0", "veth1"):
                if (Path("/sys/class/net") / link).exists():
                    cmd("ip", "link", "del", link)
            require_clear()
        finally:
            failures = []
            for name, value in before.items():
                try:
                    cmd("sysctl", "-qw", name + "=" + str(value))
                except Exception as exc:
                    failures.append(str(exc))
            require(not failures and system_buffers() == before, "could not restore buffers: " + str(failures))


def snmp6(folder, stage):
    raw = cmd("ip", "netns", "exec", "rx", "cat", "/proc/net/snmp6")
    (folder / ("snmp6-" + stage + ".txt")).write_text(raw + "\n", encoding="ascii")
    return {key: int(value) for key, value in (line.split() for line in raw.splitlines())}


def assess(row, meta, mode, smoke, duration, rate, deltas):
    sockets, groups, joins, fanout = MODES[mode]
    expected = dict(workload="wc", wc_mode=mode, sockets=sockets, g_app=groups,
                    joins_per_socket=joins, kernel=meta["kernel"], boot_id=meta["boot_id"],
                    vcpus=8, tainted=0, payload=128, batch=32, measure_s=duration, warmup_s=10,
                    rate_pps=rate, rcvbuf=4194304, rcvbuf_effective=8388608,
                    rcvbuf_effective_min=8388608, rcvbuf_effective_max=8388608)
    for name, value in expected.items():
        require(row.get(name) == value, "unexpected %s: got %r, expected %r" % (name, row.get(name), value))
    require(row["t1_ns"] - row["t0_ns"] == duration * 10**9, "wrong time window")
    require(all(v >= 0 for v in deltas.values()), "SNMP6 counter decreased")
    count_keys = ("sent_set", "lost", "rx_in_window", "deliveries_in_window",
                  "deliveries_received", "deliveries_missing", "deliveries_expected", "kernel_cpu_ticks",
                  "dup", "wrong_group", "out_of_range", "bad", "join_fail")
    require(all(type(row[k]) is int and row[k] >= 0 for k in count_keys), "invalid counts")
    sent, lost = row["sent_set"], row["lost"]
    unique, delivered = row["rx_in_window"], row["deliveries_in_window"]
    n_expected, missed = row["deliveries_expected"], row["deliveries_missing"]
    require(n_expected == fanout * sent and missed + row["deliveries_received"] == n_expected,
            "inconsistent delivery accounting")
    require(lost <= sent and fanout * lost <= missed and unique <= delivered <= fanout * unique,
            "inconsistent unique/delivery relationship")
    require(row["kernel_cpu_ticks"] == sum(row["cpu_ticks"][k] for k in ("system", "irq", "softirq"))
            and row["clk_tck"] > 0, "inconsistent CPU ticks")
    costs = {}
    cpu_ns = Fraction(row["kernel_cpu_ticks"] * 10**9, row["clk_tck"])
    for key, denominator in (("C_ns_per_pkt", unique), ("C_ns_per_delivery", delivered)):
        cost = cpu_ns / denominator if denominator else Fraction(-1)
        require(math.isclose(row[key], float(cost), abs_tol=0.00501, rel_tol=0), "wrong " + key)
        costs[key + "_exact"] = str(cost)
    actual = Fraction(sent, duration)
    mem = 64 * joins if meta["image"] == "V0" else 88 * joins + 2064
    excludes = []
    if not row["valid"] or not row["stable"]:
        excludes.append(row.get("invalid_reason") or "not_stable")
    if any(row[k] for k in ("join_fail", "dup", "wrong_group", "out_of_range", "bad")):
        excludes.append("membership_or_correctness")
    if not unique or not delivered or not sent or not n_expected:
        excludes.append("empty")
    if (row["optmem_sockets_checked"], row["optmem_min"], row["optmem_max_observed"]) != (sockets, mem, mem):
        excludes.append("socket_option_memory")
    if abs(actual - rate) * 100 > rate:
        excludes.append("actual_rate")
    if lost > 0 if smoke else lost * 10000 > sent:
        excludes.append("unique_loss")
    if missed > 0 if smoke else missed * 10000 > n_expected:
        excludes.append("missing_deliveries")
    if not 0 <= row["p99_us"] <= 10000:
        excludes.append("p99")
    if deltas["Udp6RcvbufErrors"]:
        excludes.append("udp6_rcvbuf_errors")
    return dict(**costs, qualifies=not excludes, exclusions=excludes, cause=",".join(excludes),
                actual_pps_exact=str(actual), udp6_rcvbuf_errors=deltas["Udp6RcvbufErrors"],
                udp6_in_errors=deltas["Udp6InErrors"])


def run_trial(args, mode):
    smoke = args.phase == "smoke"
    duration = 10 if smoke else 30
    prefix = "%s-%s-r%d-%s" % (args.phase, args.image, args.rep, mode)
    attempt = 1
    while True:
        folder = args.out / ("%s-a%02d" % (prefix, attempt))
        try:
            folder.mkdir()
            break
        except FileExistsError:
            attempt += 1
    try:
        meta = check_boot(args.image)
        save(folder / "preflight.json", meta)
        tool_pins = {k: meta[k] for k in ("tool_sha256", "source_sha256", "netns_sha256")}
        pinned = args.out / "tool-pins.json"
        if not pinned.exists():
            save(pinned, tool_pins)
        require(json.loads(pinned.read_text()) == tool_pins, "tool pins changed during experiment")
        sockets, groups, _, _ = MODES[mode]
        command = ["ip", "netns", "exec", "rx", str(BENCH_DIR / "mc6bench"), "--workload", "wc",
                   "--wc-mode", mode, "--sockets", str(sockets), "--groups", str(groups),
                   "--rate", str(args.rate), "--batch", "32", "--settle", "2", "--warmup", "10",
                   "--measure", str(duration), "--drain", "2", "--rcvbuf", "4194304"]
        save(folder / "command.json", command)
        with trial_network(folder) as rx_values:
            before = snmp6(folder, "before")
            with (folder / "raw.jsonl").open("x") as raw, (folder / "stderr.log").open("x") as err:
                try:
                    proc = subprocess.run(command, stdout=raw, stderr=err, timeout=duration + 50)
                finally:
                    after = snmp6(folder, "after")
            require(proc.returncode == 0, "benchmark exited " + str(proc.returncode))
        deltas = {k: after[k] - before[k] for k in ("Udp6InErrors", "Udp6RcvbufErrors")}
        require(check_boot(args.image) == meta, "boot/tool state changed during trial")
        raw_path = folder / "raw.jsonl"
        row = json.loads(raw_path.read_text())
        verdict = assess(row, meta, mode, smoke, duration, args.rate, deltas)
        record = dict(row)
        record.update(meta, **verdict, mode=mode, rep=args.rep, attempt=attempt,
                      phase="X_SMOKE" if smoke else "X", duration_seconds=duration,
                      target_pps_exact=str(args.rate), raw_sha256=digest(raw_path),
                      rx_sysctls=rx_values, optmem_max_init=BUFFERS["net.core.optmem_max"],
                      rmem_max_init=BUFFERS["net.core.rmem_max"])
        save(folder / "assessment.json", record)
        print("%s qualifies=%s %s" % (folder.name, verdict["qualifies"], verdict["cause"]), flush=True)
        return verdict["qualifies"]
    except BaseException as exc:
        save(folder / "failure.json", dict(image=args.image, mode=mode, phase=args.phase, rep=args.rep,
                                           attempt=attempt, error=str(exc), error_type=type(exc).__name__))
        raise


def stop(signum, frame):
    raise SystemExit(128 + signum)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--image", required=True, choices=PINS)
    ap.add_argument("--phase", required=True, choices=("smoke", "compare"))
    ap.add_argument("--rep", type=int, choices=(1, 2), required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--rate", type=int)
    ap.add_argument("--modes", nargs="+", choices=MODES)
    args = ap.parse_args()
    if args.rate is None:
        args.rate = 1000 if args.phase == "smoke" else 10000
    require(args.rate > 0 and (args.phase != "smoke" or args.rate == 1000), "invalid trial rate")
    if args.modes is None:
        args.modes = ["split", "all"] if args.rep == 1 else ["all", "split"]
    require(len(set(args.modes)) == len(args.modes), "duplicate modes")
    require(os.geteuid() == 0, "root is required")
    args.out.mkdir(parents=True, exist_ok=True)
    with open("/run/lock/mc6bench-wc.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        passed = [run_trial(args, mode) for mode in args.modes]
    return 0 if all(passed) else 3


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGHUP, stop)
    sys.exit(main())
