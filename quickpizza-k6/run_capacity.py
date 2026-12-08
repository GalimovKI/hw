"""Run k6 and record timestamped Docker samples in one output directory."""
import csv
import os
import re
from pathlib import Path
import subprocess
from threading import Event, Thread
import time

root = Path(__file__).resolve().parent
data = root / "capacity-data"
data.mkdir(exist_ok=True)
done = Event()
ready = Event()


def record_stats():
    with (data / "docker-stats.csv").open("w", newline="") as output:
        writer = csv.writer(output)
        writer.writerow(["observed_unix_ns", "cpu", "memory"])
        with subprocess.Popen(
            ["docker", "stats", "--format", "{{.CPUPerc}},{{.MemUsage}}", "quickpizza"],
            stdout=subprocess.PIPE, text=True, env={**os.environ, "TERM": "dumb"},
        ) as process:
            monitor = Thread(target=lambda: (done.wait(), process.poll() is None and process.terminate()),
                             daemon=True)
            monitor.start()
            for line in process.stdout:
                parts = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", line).strip().split(",", 1)
                if len(parts) == 2 and parts[0].endswith("%"):
                    writer.writerow([time.time_ns(), *parts])
                    output.flush()
                    ready.set()


sampler = Thread(target=record_stats)
sampler.start()
try:
    if not ready.wait(15):
        raise SystemExit("No Docker stats samples received")
    env = {
        **os.environ,
        "K6_WEB_DASHBOARD": "true",
        "K6_WEB_DASHBOARD_PORT": "-1",
        "K6_WEB_DASHBOARD_EXPORT": "capacity_report.html",
        "K6_CSV_TIME_FORMAT": "unix_nano",
    }
    with (data / "capacity.log").open("w") as log:
        proc = subprocess.run(
            ["k6", "run", "--out", "csv=capacity-data/capacity.csv.gz", "capacity_test.js"],
            cwd=root, env=env, stdout=log, stderr=subprocess.STDOUT,
        )
    (data / "exit-code.txt").write_text(f"{proc.returncode}\n")
finally:
    done.set()
    sampler.join()
raise SystemExit(proc.returncode)
