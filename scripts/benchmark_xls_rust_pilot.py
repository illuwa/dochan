"""Compare the optional Rust worksheet reader on explicitly supplied public XLS roots."""

import argparse
import json
import os
from pathlib import Path
import statistics
import subprocess
import sys
from time import perf_counter

from scripts import probe_output_speed

LARGE_FILE_BYTES = 512 * 1024
OUTPUT_KEYS = ("markdown_sha256", "json_sha256", "text_sha256", "errors_sha256", "failure")


def run_worker(work, phase, mode, roots, output, baseline_root):
    env = dict(os.environ, DOCHAN_XLS_RUST_PILOT=mode, PYTHONDONTWRITEBYTECODE="1")
    source = ["--source", str(baseline_root)] if mode == "0" and baseline_root else []
    subprocess.run(  # nosemgrep: dangerous-subprocess-use-audit
        [sys.executable, "-m", "scripts.benchmark_xls_rust_pilot",
         "--worker", phase, "--output", str(output), *source, *roots],
        cwd=work, env=env, check=True,
    )
    return json.loads(output.read_text(encoding="utf-8"))


def measure(roots, phase):
    from dochan import Dochan
    from dochan.office_binary import xls

    paths = [
        name for name in probe_output_speed.collect_paths(roots)
        if Path(name).suffix.lower() == ".xls"
    ]
    if not paths:
        raise ValueError("No public XLS inputs found")
    sizes = {name: os.path.getsize(name) for name in paths}
    paths.sort(key=lambda name: (-sizes[name], name))
    large = {name for name, size in sizes.items() if size >= LARGE_FILE_BYTES}
    if not large:
        raise ValueError("The public XLS inputs include no large files")

    if phase == "timing":
        parse_seconds = {}
        for name in paths:
            start = perf_counter()
            doc = Dochan(name)
            parse_seconds[name] = perf_counter() - start
            del doc
        return {
            "files": len(paths),
            "large_files": len(large),
            "parsing_seconds": sum(parse_seconds.values()),
            "large_parsing_seconds": sum(parse_seconds[name] for name in large),
        }

    probe_output_speed._init_worker(None, 180)
    files = {}
    native_calls = 0
    coverage = {}
    if os.environ["DOCHAN_XLS_RUST_PILOT"] == "1":
        from dochan.office_binary import _xls_sheet_rust_pilot

        class ObservedReader:
            def __init__(self, *args):
                self.reader = _xls_sheet_rust_pilot.SheetCellReader(*args)

            def apply(self, offset):
                nonlocal native_calls
                end = self.reader.apply(offset)
                if end > offset:
                    native_calls += 1
                return end

        class ObservedModule:
            SheetCellReader = ObservedReader

        xls._load_xls_rust_pilot = ObservedModule

    for name in paths:
        start_calls = native_calls
        _, record = probe_output_speed.measure_file(name)
        files[name] = {key: record[key] for key in OUTPUT_KEYS if key in record}
        if native_calls > start_calls:
            coverage[name] = native_calls - start_calls
    if os.environ["DOCHAN_XLS_RUST_PILOT"] == "1" and not coverage:
        raise RuntimeError("The Rust path never consumed a worksheet record")
    return {
        "files": files,
        "large_files": len(large),
        "rust_files": len(coverage),
        "rust_large_files": len(large.intersection(coverage)),
        "rust_blocks": native_calls,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("roots", nargs="+")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--baseline-root", type=Path, help="base checkout for the Python baseline")
    parser.add_argument("--source", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--phase", choices=("parity", "timing", "both"), default="both")
    parser.add_argument("--worker", choices=("parity", "timing"), help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.worker:
        if args.source:
            sys.path.insert(0, str(args.source))
        result = measure(args.roots, args.worker)
        args.output.write_text(json.dumps(result), encoding="utf-8")
        return
    if args.rounds < 1:
        parser.error("--rounds must be positive")
    prefix = args.output.resolve()
    prefix.parent.mkdir(parents=True, exist_ok=True)
    work = Path(__file__).resolve().parents[1]
    baseline_root = args.baseline_root.resolve() if args.baseline_root else None
    if baseline_root and not (baseline_root / "dochan" / "office_binary" / "xls.py").is_file():
        parser.error("baseline checkout must contain dochan/office_binary/xls.py")

    def run(phase, mode, round_number=0):
        detail = prefix.with_suffix(f".{phase}-{round_number}-{mode}.json")
        result = run_worker(work, phase, mode, args.roots, detail, baseline_root)
        if phase == "timing":
            print(f"{phase} round {round_number} mode {mode}: {result}", flush=True)
        return result

    report = {"python": sys.version.split()[0], "large_file_bytes": LARGE_FILE_BYTES}
    if args.phase in ("parity", "both"):
        baseline, pilot = run("parity", "0"), run("parity", "1")
        unchanged = baseline["files"] == pilot["files"]
        fields = ("markdown_sha256", "json_sha256", "text_sha256", "errors_sha256")
        verified = sum(set(fields).issubset(case) for case in baseline["files"].values())
        failures = sum("failure" in case for case in baseline["files"].values())
        coverage = {key: value for key, value in pilot.items() if key != "files"}
        report["parity"] = dict(coverage, files=len(baseline["files"]),
                                matches=unchanged, fully_verified=verified, baseline_failures=failures)
        print(f"parity: {report['parity']}", flush=True)
        if not unchanged or verified != len(baseline["files"]):
            differences = sorted(set(baseline["files"]).union(pilot["files"]))
            differences = [
                name for name in differences
                if baseline["files"].get(name) != pilot["files"].get(name)
            ]
            report["parity"]["different_files"] = differences
            prefix.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
            raise SystemExit("Public corpus output parity check failed")

    if args.phase in ("timing", "both"):
        runs = {"0": [], "1": []}
        for round_number in range(1, args.rounds + 1):
            for mode in ("0", "1") if round_number % 2 else ("1", "0"):
                runs[mode].append(run("timing", mode, round_number))
        report["timing"] = {"runs": runs}
        for key in ("parsing_seconds", "large_parsing_seconds"):
            baseline, pilot = (
                statistics.median(run[key] for run in runs[mode]) for mode in ("0", "1")
            )
            report["timing"][key] = {
                "baseline": baseline, "pilot": pilot, "reduction": 1 - pilot / baseline
            }
        print(f"timing medians: { {k: v for k, v in report['timing'].items() if k != 'runs'} }")
    prefix.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
