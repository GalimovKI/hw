"""Summarize k6 samples and Docker stats over the same steady-load windows."""
from collections import Counter, defaultdict
import csv
import gzip
import json
import math
import os
import re
from pathlib import Path
import statistics

data = Path(__file__).resolve().parent / "capacity-data"
runs = data / "capacity.csv.gz"
rates = list(map(int, os.getenv("CAPACITY_RATES", "50,125,200,275,350").split(",")))
plateau = int(os.getenv("PLATEAU_SECONDS", "24"))
ramp = 2
settle = 2
ns = 1_000_000_000
operations = ("quotes", "read_ratings", "pizza", "write_rating")


def read_metrics():
    with gzip.open(runs, "rt", newline="") as stream:
        yield from csv.DictReader(stream)


def percentile(values, p):
    values = sorted(values)
    rank = (len(values) - 1) * p / 100
    lower, upper = math.floor(rank), math.ceil(rank)
    return values[lower] + (rank - lower) * (values[upper] - values[lower])


def memory_mib(text):
    for suffix, scale in (("GiB", 1024), ("MiB", 1), ("KiB", 1 / 1024), ("B", 1 / 1024**2)):
        if text.strip().endswith(suffix):
            return float(text.strip()[:-len(suffix)].strip()) * scale
    raise ValueError(f"Unrecognized Docker memory value: {text}")


starts = {
    row["scenario"]: int(float(row["metric_value"])) * 1_000_000
    for row in read_metrics() if row["metric_name"] == "scenario_start_ms"
}
if set(starts) != {"read", "write"}:
    raise ValueError(f"Missing scenario start markers: {starts}")
start = max(starts.values())
windows = [
    (start + (i * (ramp + plateau) + ramp + settle) * ns,
     min(starts.values()) + ((i + 1) * (ramp + plateau)) * ns)
    for i in range(len(rates))
]


def window_index(timestamp):
    index = (timestamp - start) // ((ramp + plateau) * ns)
    if 0 <= index < len(windows) and windows[index][0] <= timestamp < windows[index][1]:
        return index
    return None


per_step = [defaultdict(list) for _ in rates]
statuses = [Counter() for _ in rates]
overall = Counter()
for row in read_metrics():
    metric = row["metric_name"]
    if metric not in {"http_reqs", "http_req_duration", "http_req_failed", "checks", "dropped_iterations"}:
        continue
    value = float(row["metric_value"])
    if metric in {"http_reqs", "dropped_iterations"}:
        overall[metric, row["name"] or row["scenario"]] += int(value)
    index = window_index(int(row["timestamp"]))
    if index is None or row["scenario"] not in starts:
        continue
    per_step[index][metric, row["name"] or row["scenario"]].append(value)
    if metric == "http_reqs":
        statuses[index][row["name"], row["status"]] += int(value)

resources = [[] for _ in rates]
with (data / "docker-stats.csv").open(newline="") as stream:
    for row in csv.DictReader(re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", line) for line in stream):
        index = window_index(int(row["observed_unix_ns"]))
        if index is not None:
            resources[index].append((float(row["cpu"].rstrip("%")), memory_mib(row["memory"].split("/")[0])))


def all_values(metrics, metric):
    return [value for (kind, _), values in metrics.items() if kind == metric for value in values]


results = []
for i, (rate, metrics, samples, window) in enumerate(zip(rates, per_step, resources, windows)):
    duration = (window[1] - window[0]) / ns
    latency = all_values(metrics, "http_req_duration")
    requests = int(sum(all_values(metrics, "http_reqs")))
    if requests != len(latency):
        raise ValueError(f"Step {i+1}: request and latency counts differ")
    med, p95, p99 = (percentile(latency, p) for p in (50, 95, 99))
    error = 100 * statistics.mean(all_values(metrics, "http_req_failed"))
    checks = 100 * statistics.mean(all_values(metrics, "checks"))
    results.append({
        "step": i + 1, "target_iters_per_second": rate, "window_unix_ns": window,
        "duration": duration, "requests": requests, "rps": requests / duration,
        "med": med, "p95": p95, "p99": p99, "error_pct": error, "checks_pct": checks,
        "cpu_avg_pct": statistics.mean(cpu for cpu, _ in samples),
        "cpu_max_pct": max(cpu for cpu, _ in samples),
        "ram_max_mib": max(ram for _, ram in samples), "docker_samples": len(samples),
        "slo": p95 < 150 and p99 < 300 and error < 1 and checks > 99,
        "operations": {
            name: {
                "count": int(sum(metrics["http_reqs", name])),
                "p95": percentile(metrics["http_req_duration", name], 95)
                    if metrics["http_req_duration", name] else None,
                "status": {status: count for (operation, status), count in statuses[i].items()
                           if operation == name},
            }
            for name in operations
        },
        "dropped": {scenario: int(sum(metrics["dropped_iterations", scenario])) for scenario in starts},
    })

print(json.dumps({
    "scenario_starts_unix_ms": {name: value // 1_000_000 for name, value in starts.items()},
    "overall": {f"{kind}.{name}": count for (kind, name), count in overall.items()},
    "steps": results,
}, indent=2))
