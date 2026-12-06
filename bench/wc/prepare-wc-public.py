#!/usr/bin/env python3
"""Build a new public W_C result directory from the runner's private attempts."""

import argparse
from collections import Counter, defaultdict
from datetime import date
from fractions import Fraction
from hashlib import sha256
import json
from pathlib import Path
import re
import shutil
import statistics
import tempfile
from zipfile import ZIP_DEFLATED, ZipFile


TOOLS = ("bench/mc6bench.c", "bench/netns.sh", "run-wc.py", "prepare-wc-public.py")
PUBLIC_FIELDS = """
    tool phase image rep mode workload kernel sockets joins_per_socket g_app g_if
    target_pps_exact duration_seconds config_sha256 image_sha256 tool_sha256
    source_sha256 netns_sha256 runner_sha256 raw_sha256 vcpus tainted clk_tck
    optmem_max_init rmem_max_init optmem_sockets_checked optmem_min optmem_max_observed
    rcvbuf rcvbuf_effective_min rcvbuf_effective_max batch payload warmup_s measure_s
    kernel_cpu_ticks sent_set tx_ok_window tx_calls tx_err_calls tx_late_batches tx_batches
    rx_in_window rx_total rx_drain lost dup bad wrong_group out_of_range
    deliveries_expected deliveries_received deliveries_missing deliveries_in_window
    p99_us join_fail udp6_rcvbuf_errors udp6_in_errors valid stable qualifies exclusions
""".split()


def digest(path):
    return sha256(path.read_bytes()).hexdigest()


def write_text(path, content):
    path.write_bytes(content.encode("utf-8"))


def require(condition, message):
    if not condition:
        raise ValueError(message)


def validated_row(assessment, raw_path):
    raw = json.loads(raw_path.read_bytes())
    require(digest(raw_path) == assessment["raw_sha256"], "Raw data checksum mismatch")
    row = {k: assessment[k] for k in PUBLIC_FIELDS if k in assessment}
    require(row["mode"] == raw["wc_mode"] and raw["workload"] == "wc", "Wrong workload")
    row["wc_mode"] = row["mode"]
    row["rx_sysctls"] = {name: assessment["rx_sysctls"][name]
                         for name in ("net.core.optmem_max", "net.core.rmem_max")}
    sockets, groups = {"split": (16, 1024), "all": (4, 256)}[row["mode"]]
    require((raw["sockets"], raw["g_app"]) == (sockets, groups), "Wrong socket/group counts")
    for field in ("sockets", "g_app", "kernel", "sent_set", "rx_in_window", "clk_tck",
                  "kernel_cpu_ticks", "deliveries_in_window", "deliveries_expected",
                  "deliveries_received", "deliveries_missing"):
        require(row[field] == raw[field], f"Assessment/raw mismatch in {field}")
    cpu = {k: raw["cpu_ticks"][k] for k in ("system", "irq", "softirq")}
    ticks = sum(cpu.values())
    require(ticks == raw["kernel_cpu_ticks"], "CPU counter mismatch")
    row["cpu_ticks"] = cpu
    row["actual_pps_exact"] = str(Fraction(raw["sent_set"]) / Fraction(str(raw["measure_s"])))
    require(row["actual_pps_exact"] == assessment["actual_pps_exact"], "Exact sending rate mismatch")
    fanout = 1 if row["mode"] == "split" else sockets
    require(raw["deliveries_expected"] == raw["sent_set"] * fanout, "Unexpected delivery count")
    require(raw["deliveries_expected"] - raw["deliveries_received"] == raw["deliveries_missing"],
            "Missing-delivery counter mismatch")
    require(0 <= raw["lost"] <= raw["sent_set"] and 0 <= raw["deliveries_missing"] <= raw["deliveries_expected"],
            "Delivery counter out of range")
    for suffix, count in (("pkt", raw["rx_in_window"]), ("delivery", raw["deliveries_in_window"])):
        value = Fraction(ticks * 10**9, raw["clk_tck"] * count) if count else None
        if value is not None:
            require(value == Fraction(assessment[f"C_ns_per_{suffix}_exact"]), "Exact CPU cost mismatch")
        row[f"C_ns_per_{suffix}_exact"] = str(value) if value is not None else None
        row[f"C_ns_per_{suffix}"] = float(value) if value is not None else None
    require(isinstance(row["qualifies"], bool), "Missing quality verdict")
    if row["qualifies"]:
        require(raw["rx_in_window"] > 0 and raw["deliveries_in_window"] > 0 and ticks > 0,
                "No measurable CPU cost in qualified trial")
    for name in row:
        if name.endswith("sha256"):
            require(re.fullmatch("[0-9a-f]{64}", row[name]), f"Invalid hash in {name}")
    if row["qualifies"]:
        require(row["rcvbuf_effective_min"] == row["rcvbuf_effective_max"] == 8388608,
                "Unexpected effective receive buffer")
        require(row["rmem_max_init"] == 8388608 and row["optmem_max_init"] == 262144,
                "Unexpected init buffer limits")
    return row


def get_rows(run):
    rows = []
    progress = next((p for p in (run / "progress.json", run.parent / "progress.json")
                     if p.is_file()), None)
    boots = json.loads(progress.read_bytes()).get("boots", []) if progress else []
    require(len(set(boots)) == len(boots), "Repeated boot identifier in campaign log")
    for attempt in sorted(p for p in run.rglob("*") if p.is_dir()):
        match = re.fullmatch(r"(smoke|compare)-(V0|VIS)-r(\d+)-(split|all)-a(\d+)", attempt.name)
        if not match:
            continue
        phase, image, rep, mode, number = match.groups()
        assessment = attempt / "assessment.json"
        if assessment.is_file():
            private = json.loads(assessment.read_bytes())
            row = validated_row(private, attempt / "raw.jsonl")
            if private["boot_id"] in boots:
                row["boot_number"] = boots.index(private["boot_id"]) + 1
            deltas = {}
            for stage in ("before", "after"):
                counters = dict(line.split() for line in (attempt / f"snmp6-{stage}.txt").read_text().splitlines())
                deltas[stage] = {k: int(counters[k]) for k in ("Udp6InErrors", "Udp6RcvbufErrors")}
            for name, key in (("udp6_in_errors", "Udp6InErrors"), ("udp6_rcvbuf_errors", "Udp6RcvbufErrors")):
                require(row[name] == deltas["after"][key] - deltas["before"][key], "SNMP6 counter mismatch")
            require(row["phase"] == {"smoke": "X_SMOKE", "compare": "X"}[phase]
                    and (row["image"], row["mode"], int(row["rep"])) == (image, mode, int(rep)),
                    "Attempt identity mismatch")
        else:
            require((attempt / "failure.json").is_file(), f"Unfinished attempt: {attempt.name}")
            row = {"phase": "X_SMOKE" if phase == "smoke" else "X", "image": image,
                   "mode": mode, "rep": int(rep), "qualifies": False,
                   "exclusions": ["technical_failure"], "failure_sha256": digest(attempt / "failure.json")}
        row["attempt"] = int(number)
        rows.append(row)
    require(rows, "No W_C attempts")
    keys = [(r["phase"], r["image"], r["mode"], r["rep"], r["attempt"]) for r in rows]
    require(len(set(keys)) == len(keys), "Repeated attempt identity, check inputs")
    return rows


def matched_rows(rows):
    smoke = {(r["mode"], r["image"], r.get("tool_sha256")) for r in rows
             if r["phase"] == "X_SMOKE" and r["qualifies"]}
    cells = defaultdict(dict)
    for row in rows:
        if row["phase"] != "X" or not row["qualifies"]:
            continue
        tool = row["tool_sha256"]
        require((row["mode"], row["image"], tool) in smoke, "Matched trial lacks matching smoke")
        key = (row["mode"], Fraction(str(row["target_pps_exact"])), int(row["rep"]),
               Fraction(str(row["duration_seconds"])), tool)
        require(row["image"] not in cells[key], "Repeated qualified trial for same pair")
        cells[key][row["image"]] = row
    return [(key, cell["V0"], cell["VIS"]) for key, cell in sorted(cells.items())
            if set(cell) == {"V0", "VIS"}]


def report(rows, sources, dataset, returned=False):
    lines = [
        "# W_C 추가 실험 · 같은 UDP 포트를 공유하는 IPv6 멀티캐스트 수신 소켓",
        "",
        "V0와 VIS에서 동일한 UDP 포트에 바인드한 여러 소켓이 멀티캐스트 패킷을 받을 때의 "
        "전달 정확성과 게스트의 패킷당 커널 CPU 비용을 비교했다. "
        "V0는 Linux 5.4.214 기준 커널이고, VIS는 인터페이스·소켓 가입 검색에 해시를 모두 적용한 커널이다.",
        "",
        "| 모드 | 수신 소켓 | 그룹 | 소켓별 가입 | 입력 패킷당 기대 전달 |",
        "|---|---:|---:|---:|---:|",
        "| split | 16 | 1,024 | 64 | 지정 소켓 1개 |",
        "| all | 4 | 256 | 256 | 가입한 소켓 4개 |",
        "",
        "모든 수신 소켓이 같은 포트를 공유하며 `SO_REUSEADDR=1`, `IPV6_MULTICAST_ALL=0`을 사용한다. "
        "split에서는 그룹 번호를 16으로 나눈 나머지로 수신 소켓을 정한다. "
        "두 모드는 그룹·소켓 수가 달라 CPU 비교는 같은 모드 안에서 수행한다.",
        "",
        "## 회차별 결과",
        "",
        f"아래 표와 [공개 데이터]({dataset})는 기술 오류와 품질 기준 미충족 회차도 포함한다. "
        "표의 손실·기대 전달 누락은 측정 창에 보낸 패킷을 잔여 수신 대기 종료까지 확인한 건수다. "
        "소켓 메모리는 가입 후 검사한 소켓의 수와 소켓당 최솟값~최댓값(B)으로 적었다.",
        "",
        "| 단계 | 모드 | 커널 | 회차/시도 | 목표/실제 pps | 측정 초 | 송신 | 고유 손실 | 기대 전달 누락/기대 | "
        "p99 µs | 수신 버퍼 오류 | 소켓 수·옵션 메모리(B) | 판정 |",
        "|---|---|---|---|---:|---:|---:|---:|---:|---:|---:|---|---|",
    ]
    for r in sorted(rows, key=lambda x: (x["phase"] != "X_SMOKE", x["rep"], x["image"] != "V0",
                                         x["mode"] != "split", x["attempt"])):
        verdict = "통과" if r["qualifies"] else ", ".join(r["exclusions"])
        actual = float(Fraction(r["actual_pps_exact"])) if "actual_pps_exact" in r else None
        rate = f"{r['target_pps_exact']}/{actual:,.1f}" if actual is not None else "—"
        pair = f"{r['rep']}/{r['attempt']}"
        delivery = f"{r['deliveries_missing']}/{r['deliveries_expected']}" if "deliveries_missing" in r else "—"
        memory = (f"{r['optmem_sockets_checked']}개 · {r['optmem_min']}~{r['optmem_max_observed']}"
                  if "optmem_sockets_checked" in r else "—")
        fields = (r["phase"], r["mode"], r["image"], pair, rate, r.get("duration_seconds"),
                  r.get("sent_set"), r.get("lost"), delivery, r.get("p99_us"), r.get("udp6_rcvbuf_errors"),
                  memory, verdict)
        lines.append("| " + " | ".join("—" if x is None else str(x) for x in fields) + " |")
    count = Counter(r["phase"] for r in rows if r["qualifies"])
    lines += ["", f"기능 시험 {count['X_SMOKE']}회, 단축 비교 {count['X']}회가 품질 기준을 통과했다."]
    for r in rows:
        if r["phase"] == "X" and not r["qualifies"]:
            text = (f"{r['mode']} {r['rep']}회차 {r['image']}의 p99가 "
                    f"{r['p99_us'] / 1000:g} ms로 10 ms 기준을 초과했다."
                    if "p99" in r["exclusions"] and r.get("p99_us", -1) > 10000
                    else f"{r['mode']} {r['rep']}회차 {r['image']} 제외 사유는 {', '.join(r['exclusions'])}다.")
            lines += ["", text + " 이 시도는 데이터에 보존했고 회차별 비용 감소율 계산에서 제외했다."]
    boots = sorted({(r["boot_number"], r["image"], r["rep"]) for r in rows
                    if r["phase"] == "X" and "boot_number" in r})
    if boots and all("boot_number" in r for r in rows if r["phase"] == "X"):
        lines += ["", "비교 시험을 수행한 부팅 순서는 "
                  + " → ".join(f"{image}({rep}회차)" for _, image, rep in boots) + "였다."]
    if returned:
        lines += ["", "종료 시 V0로 복귀했다. 초기 버퍼 설정 복원과 시험 네임스페이스·임시 서비스 정리를 확인했다."]
    lines += ["", "## 같은 회차의 V0와 VIS 비교", "",
              "감소율은 같은 모드·회차·목표 송신률·측정 시간·도구의 두 커널이 모두 통과했을 때 계산한다. "
              "양수는 VIS에서 관측한 비용 감소, 음수는 증가를 뜻한다.",
              "", "| 모드 | 목표 pps | 회차 | 지표 | V0 (ns) | VIS (ns) | 감소율 |",
              "|---|---:|---:|---|---:|---:|---:|"]
    means = defaultdict(list)
    pairs = matched_rows(rows)
    for (mode, rate, rep, seconds, tool), v0, vis in pairs:
        for metric, label in (("pkt", "입력 패킷당"), ("delivery", "소켓 전달당")):
            a, b = [Fraction(r[f"C_ns_per_{metric}_exact"]) for r in (v0, vis)]
            pct = float(100 * (1 - b / a))
            means[mode, rate, seconds, tool, label].append(pct)
            lines.append(f"| {mode} | {float(rate):g} | {rep} | {label} | {float(a):,.2f} | {float(b):,.2f} | {pct:.2f}% |")
    if means:
        lines.extend(["", "| 모드 | 목표 pps | 측정 초 | 지표 | 유효 쌍 | 회차별 감소율의 평균 |",
                      "|---|---:|---:|---|---:|---:|"])
        for (mode, rate, seconds, _, label), values in sorted(means.items()):
            lines.append(f"| {mode} | {float(rate):g} | {float(seconds):g} | {label} | {len(values)}/2 | {statistics.mean(values):.2f}% |")
    else:
        lines += ["", "유효한 대응 쌍을 확보하지 못해 CPU 비용 감소율을 산출하지 못했다."]
    lines += ["", "## 측정 조건과 계산", "",
              "동일한 측정 VM(8 vCPU, 8 GiB)에서 payload 128 B, 송신 배치 32, "
              "`optmem_max=262144`, `rmem_max=8388608`, 소켓당 요청 수신 버퍼 4 MiB를 사용한다. "
              "가입 후 안정화 2초, 워밍업 10초, 측정 후 잔여 수신 대기 2초를 사용하도록 설정했다. "
              "목표 송신률과 측정 시간은 회차별 표에 기록했다.",
              "",
              "각 실행 후 가입 성공·잘못된 그룹·소켓별 중복 수신과 수신 버퍼 오류를 확인했다. "
              "통과 기준은 실제 송신률이 목표의 ±1% 이내, p99 지연 10 ms 이하, 수신 버퍼 오류 증가 0이다. "
              "10초 기능 시험에서는 입력 손실과 기대 전달 누락이 모두 0이어야 한다. "
              "30초 비교에서는 입력 손실률과 전달 누락률이 각각 0.01% 이하여야 한다. "
              "p99는 측정 창에 송신한 패킷이 각 소켓에 도착하기까지의 지연이며 잔여 수신 대기도 포함한다. "
              "공개 레코드에는 소켓별 수신 버퍼의 반환값 범위도 기록했다. "
              "수신 네임스페이스에서 sysctl을 직접 노출하지 않은 경우 `rx_sysctls` 값은 null이다.",
              "",
              "고유 입력 패킷은 유효한 수신 소켓 중 하나 이상에 도착한 송신 순번을 한 번 센다. "
              "전달 건수는 (송신 순번, 수신 소켓) 쌍별로 센다. "
              "비용의 분자는 측정 창의 게스트 전체 `(system + irq + softirq) × 10⁹ / clk_tck`(ns)이다. "
              "측정 창 안에 받은 `rx_in_window`로 나누면 입력 패킷당, "
              "`deliveries_in_window`로 나누면 소켓 전달당 비용이 된다. "
              "감소율은 회차별 `100 × (1 − VIS 비용 / V0 비용)`의 산술평균이다.",
              "",
              "짧은 비교의 관측값은 여기에 적힌 VM·모드·그룹 수·송신률에 적용된다. "
              "이 설계에서는 V0에서 VIS로 두 개선을 함께 적용한 효과를 본다. "
              "모드당 두 쌍으로 계획한 탐색 시험이므로 감소율은 이 회차들의 기술 통계로 제시한다.",
              "",
              "## 재현과 파일 검증", "",
              "[도구와 실행기](../../../bench/wc/)에서 같은 소스와 실행 절차를 확인할 수 있다. "
              "아래 명령은 해당 디렉터리에서 실행한다. 각 커널로 부팅해 같은 실행 파일을 사용한다. "
              "검증과 비교에는 같은 비공개 출력 디렉터리를 지정한다.",
              "",
              "```bash",
              "gcc -std=gnu11 -O2 -Wall -Wextra -pthread -o bench/mc6bench bench/mc6bench.c -lm",
              "# 해당 커널로 부팅한 상태에서 실행한다. 예시는 V0의 두 모드 기능 검증이다.",
              "sudo python3 run-wc.py --image V0 --phase smoke --rep 1 --rate 1000 --out /var/tmp/wc-check",
              "```",
              "",
              "VIS에서도 기능 검증을 실행한다. 비교할 때는 `--phase compare`를 사용하고 "
              "`--rate`에 표의 목표 pps를 넣는다. 각 커널에서 `--rep 1`과 `--rep 2`로 실행한다.",
              "",
              "| 재현 파일 | SHA-256 |", "|---|---|"]
    for path in TOOLS:
        lines.append(f"| [`{path}`](../../../bench/wc/{path}) | `{digest(sources / path)}` |")
    lines += ["", "이 README와 회차별 JSONL은 이 폴더에서 `sha256sum -c SHA256SUMS`로 확인할 수 있다. "
              "각 레코드의 `raw_sha256`은 비공개 원본 한 회차의 해시다. "
              "커널·바이너리·실행기의 해시는 공개 JSONL의 해당 필드에 수록했다.", ""]
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw", required=True, type=Path, help="Root of the private attempt directories")
    parser.add_argument("--out", required=True, type=Path, help="New local upload folder")
    parser.add_argument("--date", required=True, type=date.fromisoformat, help="Measurement date in Korea")
    parser.add_argument("--tools", type=Path, default=Path(__file__).resolve().parent)
    args = parser.parse_args()
    archive = Path(str(args.out) + ".zip")
    require(not args.out.exists() and not archive.exists(), "Choose a new output path")
    rows = get_rows(args.raw)
    filename = f"{args.date.isoformat()}.jsonl"
    for field, path in (("source_sha256", "bench/mc6bench.c"), ("netns_sha256", "bench/netns.sh")):
        for row in rows:
            if field in row:
                require(row[field] == digest(args.tools / path), f"Incorrect shareable version of {path}")
    progress = next((p for p in (args.raw / "progress.json", args.raw.parent / "progress.json")
                     if p.is_file()), None)
    returned = bool(progress and json.loads(progress.read_bytes()).get("status") == "complete")
    readme = report(rows, args.tools, filename, returned)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=args.out.parent) as temp:
        root = Path(temp) / "upload"
        results = root / "results/X/wc-01"
        results.mkdir(parents=True)
        for name in TOOLS:
            target = root / "bench/wc" / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(args.tools / name, target)
        write_text(results / filename, "".join(json.dumps(row, ensure_ascii=False,
                   separators=(",", ":"), allow_nan=False) + "\n" for row in rows))
        write_text(results / "README.md", readme)
        files = (filename, "README.md")
        write_text(results / "SHA256SUMS", "".join(f"{digest(results / n)}  {n}\n" for n in files))
        zipped = Path(temp) / "upload.zip"
        with ZipFile(zipped, "x", ZIP_DEFLATED) as z:
            for path in sorted(root.rglob("*")):
                if path.is_file():
                    z.write(path, path.relative_to(root).as_posix())
        with ZipFile(zipped) as z:
            require(z.testzip() is None and all(z.read(n) == (root / n).read_bytes() for n in z.namelist()),
                    "ZIP verification failed")
        root.rename(args.out)
        zipped.rename(archive)
    print(f"{len(rows)} attempts; {len(matched_rows(rows))} matched pairs. {args.out}")


if __name__ == "__main__":
    main()
