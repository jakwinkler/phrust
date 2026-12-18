"""Generate the standalone 1.1.0 memory chart from the two published CSVs."""
import argparse
import csv
import json
import math
from pathlib import Path
from statistics import median

HERE = Path(__file__).resolve().parent
OUT = HERE.parent / "docs/assets/1.1.0-memory.html"
STEM = "2026-12-18-isolation"
MODES = ("worker", "request-cycle", "single-use", "fpm")
APPS = ("shop", "symfony", "laravel")
METRICS = ("anon_mib", "high_mib", "idle_mib", "cold_pss_mib", "warm_pss_mib",
           "after_pss_mib", "warm_peak_mib", "peak_mib")


def rows(path):
    with path.open(newline="", encoding="utf-8") as source:
        for record in csv.DictReader(source):
            app, mode, run = record["app"], record["mode"], record["round"]
            if app not in APPS or mode not in MODES or run not in {"1", "2", "3", "4"}:
                raise ValueError(f"{path}: unknown application, mode or round {(app, mode, run)}")
            yield (app, run, mode), record


def number(value):
    result = float(value)
    if not math.isfinite(result) or result < 0:
        raise ValueError(f"expected a finite nonnegative measurement, got {value!r}")
    return result


def chart_data(directory, *, require_full_run=False):
    data = {}
    groups = {}
    for key, row in rows(directory / f"{STEM}.csv"):
        app, run, mode = key
        view = data.setdefault(app, {"path": row["path"], "rounds": {}})
        if view["path"] != row["path"] or not row["path"].startswith("/"):
            raise ValueError(f"inconsistent endpoint for {app}")
        if key in groups:
            raise ValueError(f"duplicate result for {key}")
        series = {metric: number(row[metric]) if row.get(metric) else None for metric in METRICS}
        if any(series[k] is None for k in ("anon_mib", "high_mib", "after_pss_mib", "peak_mib")):
            raise ValueError(f"missing result for {key}")
        if require_full_run and any(value is None for value in series.values()):
            raise ValueError(f"missing published metric for {key}")
        series["points"] = []
        groups[key] = series
        view["rounds"].setdefault(run, {})[mode] = series
    if not data:
        raise ValueError("no measurements")

    if require_full_run and len(groups) != len(MODES) * len(APPS) * 4:
        raise ValueError("the published chart requires four complete rounds per application")

    for key, row in rows(directory / f"{STEM}-samples.csv"):
        if key not in groups:
            raise ValueError(f"sample without a matching result for {key}")
        # Per-sample anon excludes shmem. The summary's anon_mib already
        # includes it. Selecting memory.current here would add file cache.
        active = number(row["anon_mib"]) + number(row["shmem_mib"])
        groups[key]["points"].append([number(row["t"]), round(active, 4),
                                      round(number(row["current_mib"]), 4)])

    for key, series in groups.items():
        points = series["points"]
        points.sort()
        if len(points) < 2 or any(a[0] == b[0] for a, b in zip(points, points[1:])):
            raise ValueError(f"insufficient or duplicate sample times for {key}")
        if require_full_run and (len(points) < 45 or not 0 < points[0][0] < points[-1][0] < 15):
            raise ValueError(f"incomplete 15-second sample window for {key}")
        values = [point[1] for point in points]
        # Allow rounding in the two CSV files, while catching incorrect units
        # and a second addition of shared memory.
        if (abs(median(values) - series["anon_mib"]) > .0001
                or abs(max(values) - series["high_mib"]) > .0001):
            raise ValueError(f"sample median or high disagrees with summary for {key}")
    for app, view in data.items():
        for run, modes in view["rounds"].items():
            if modes.keys() != set(MODES):
                raise ValueError(f"missing modes for {app} round {run}")
    return {app: data[app] for app in APPS if app in data}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, default=HERE / "results")
    parser.add_argument("--out", type=Path, default=OUT)
    args = parser.parse_args()
    records = chart_data(args.data, require_full_run=args.out.resolve() == OUT.resolve())
    data = json.dumps(records, allow_nan=False, separators=(",", ":"))
    template = (HERE / "isolation_chart.html").read_text(encoding="utf-8")
    if template.count("__MEASUREMENTS__") != 1:
        raise ValueError("missing or duplicate measurement marker")
    html = template.replace("__MEASUREMENTS__", data.replace("<", r"\u003c"))
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(html, encoding="utf-8")
    print(f"Wrote {args.out}")


if __name__ == "__main__":
    main()
