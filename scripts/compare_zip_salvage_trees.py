"""두 소스 트리가 손상된 ZIP 문서를 똑같이 처리하는지 공개 코퍼스로 대조한다.

python -m scripts.compare_zip_salvage_trees corpus --base d676ed3 --head HEAD
python -m scripts.compare_zip_salvage_trees corpus --base d676ed3 --head HEAD \
    --chunk-size 4096 --chunk-size 257 --output result.json
python -m scripts.compare_zip_salvage_trees corpus --base d676ed3 --head HEAD --python /path/to/python3.12

XML 읽기 경로(safe_xml)나 ZIP 복구(zip_salvage)를 고친 뒤, 고치기 전 커밋과 출력이 같은지 확인할 때 쓴다.
--base·--head 는 git 리비전이나 dochan/ 을 담은 디렉터리다. 리비전은 git archive 로 임시 폴더에 뽑으므로
작업 트리를 건드리지 않는다.

표본은 scripts.probe_zip_salvage 와 같은 공개 root 의 DOCX·PPTX·XLSX·HWPX 다. 정상 문서는 여섯 위치(중앙
디렉터리 시작·중간, 마지막 로컬 항목 중간, 길이의 30·60·90%)에서 메모리로 잘라 형식별 리더에 넣고, 원래
손상된 ZIP 은 그대로 Dochan 에 넣는다. 건마다 Markdown·JSON 해시, 진단 개수와 진단 문구 해시만 남긴다.
잘린 파일과 출력 전문은 저장하지 않는다.

트리마다 자식 프로세스를 따로 띄운다. 자식은 PYTHONHASHSEED=0 으로 시작한다(집합 순회 순서에 따라 거부
사유로 먼저 걸리는 부품이 달라지기 때문이다). 자식은 safe_xml.iterparse 를 감싸 호출한 함수별로 호출 수와
이벤트 수를 센다. zip_salvage 의 두 호출부(_has_relationship_refs, _prove_hwpx)가 한 번도 불리지 않았으면
"같다"는 결과가 그 코드를 지나지 않고 나온 것이므로 실패로 본다(--allow-unreached 로 끌 수 있다).

기본 읽기 조각(safe_xml.CHUNK_SIZE)은 1MiB 라 부품 대부분이 한 조각에 들어온다. 조각 경계에 걸리는 동작을
보려면 --chunk-size 로 head 트리를 더 작은 조각으로도 돌린다. 기준은 언제나 기본 조각의 base 트리다.

차이·예외·시간 초과·미도달 호출부가 있으면 종료 코드 1 이다. 인터프리터끼리는 진단 문구가 다를 수 있어
비교는 한 인터프리터 안에서만 한다(다른 expat 판은 --python 으로 한 번 더 돌린다).
"""
import argparse
import hashlib
import io
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import zipfile
from collections import Counter
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
REQUIRED_CALLERS = ("_has_relationship_refs", "_prove_hwpx")
BODY_PARTS = (("Contents/header.xml", "hwpx"), ("word/document.xml", "docx"),
              ("ppt/presentation.xml", "pptx"), ("xl/workbook.xml", "xlsx"))
STATUS = {"F": "rejected", "W": "recovered", "-": "untouched"}
MAX_REPORTED_DIFFERENCES = 50


def inventory(corpus, roots=None):
    """공개 root 의 ZIP 문서를 [상대 경로, 형식, 손상 여부] 로 돌려준다."""
    from scripts.probe_zip_salvage import MAX_INPUT, PUBLIC_ROOTS, discover_public

    corpus = Path(corpus).resolve()
    rows = []
    for relative in discover_public(corpus, tuple(roots or PUBLIC_ROOTS), True):
        path = corpus / relative
        if path.stat().st_size > MAX_INPUT:
            continue
        try:
            with zipfile.ZipFile(path) as archive:
                names = set(archive.namelist())
        except zipfile.BadZipFile:
            rows.append([relative, None, True])
            continue
        kind = next((kind for part, kind in BODY_PARTS if part in names), None)
        if kind is not None:
            rows.append([relative, kind, False])
    return rows


def resolve_tree(spec, repo, workdir, label):
    """디렉터리는 그대로 쓰고, git 리비전은 dochan/ 만 임시 폴더에 뽑는다."""
    if (Path(spec) / "dochan").is_dir():
        return Path(spec)
    found = subprocess.run(  # nosemgrep: dangerous-subprocess-use-audit
        ["git", "-C", str(repo), "rev-parse", "--verify", "--quiet", spec + "^{commit}"],
        capture_output=True, text=True, check=False)
    if found.returncode != 0:
        raise ValueError("디렉터리도 git 리비전도 아님: " + spec)
    target = Path(workdir) / label
    target.mkdir()
    archive = Path(workdir) / (label + ".tar")
    subprocess.run(  # nosemgrep: dangerous-subprocess-use-audit
        ["git", "-C", str(repo), "archive", "--format=tar", "-o", str(archive),
         found.stdout.strip(), "dochan"], check=True)
    subprocess.run(  # nosemgrep: dangerous-subprocess-use-audit
        ["tar", "-xf", str(archive), "-C", str(target)], check=True)
    archive.unlink()
    return target


def run_tree(python, tree, label, chunk_size, listing, corpus, workdir, workers, timeout):
    """자식 인터프리터 하나로 표본 전체를 돌리고 결과를 읽어 온다."""
    name = "%s-%d" % (label, chunk_size)
    spec = Path(workdir) / (name + ".spec.json")
    output = Path(workdir) / (name + ".result.json")
    spec.write_text(json.dumps({
        "tree": str(Path(tree).resolve()), "repo": str(REPO), "corpus": str(corpus),
        "listing": str(listing), "output": str(output), "chunk_size": chunk_size,
        "workers": workers, "timeout": timeout}), encoding="utf-8")
    env = {key: value for key, value in os.environ.items() if key != "PYTHONPATH"}
    env["PYTHONHASHSEED"] = "0"
    done = subprocess.run(  # nosemgrep: dangerous-subprocess-use-audit
        [python, str(Path(__file__).resolve()), "--worker", str(spec)], env=env, check=False)
    if done.returncode != 0:
        raise RuntimeError("%s 실행 실패(종료 코드 %d)" % (name, done.returncode))
    run = json.loads(output.read_text(encoding="utf-8"))
    run["tree"] = label
    return run


def _status(run):
    counts = Counter()
    for cuts in run["result"].values():
        for value in cuts.values():
            counts[STATUS[value[4]] if len(value) > 2 else value[0].lower()] += 1
    return dict(sorted(counts.items()))


def build_report(runs, allow_unreached=False):
    """첫 실행(기본 조각의 base)을 기준으로 나머지 실행을 건별로 대조한다."""
    reference = runs[0]
    report = {
        "files": len(reference["result"]),
        "items": sum(len(cuts) for cuts in reference["result"].values()),
        "runs": [dict({key: value for key, value in run.items() if key != "result"},
                      status=_status(run)) for run in runs],
        "comparisons": [], "differences": [], "problems": [],
    }
    for run in runs[1:]:
        count = 0
        for path in sorted(set(reference["result"]) | set(run["result"])):
            before, after = reference["result"].get(path, {}), run["result"].get(path, {})
            for cut in sorted(set(before) | set(after)):
                if before.get(cut) != after.get(cut):
                    count += 1
                    if len(report["differences"]) < MAX_REPORTED_DIFFERENCES:
                        report["differences"].append({
                            "file": path, "cut": cut, "chunk_size": run["chunk_size"],
                            "base": before.get(cut), "head": after.get(cut)})
        report["comparisons"].append({
            "against": run["tree"], "chunk_size": run["chunk_size"], "differences": count,
            "calls_equal": run["calls"] == reference["calls"]})
        if count:
            report["problems"].append("%s(조각 %d): 기준과 차이 %d건" % (
                run["tree"], run["chunk_size"], count))
        if run["calls"] != reference["calls"]:
            report["problems"].append("%s(조각 %d): iterparse 호출·이벤트 수가 기준과 다름" % (
                run["tree"], run["chunk_size"]))
    for run in runs:
        where = "%s(조각 %d)" % (run["tree"], run["chunk_size"])
        status = _status(run)
        if status.get("exc"):
            report["problems"].append("%s: 처리 중 예외 %d건" % (where, status["exc"]))
        if status.get("timeout"):
            report["problems"].append("%s: 시간 초과 %d건" % (where, status["timeout"]))
        if not allow_unreached:
            for caller in REQUIRED_CALLERS:
                if not run["calls"].get(caller, {}).get("calls"):
                    report["problems"].append("%s: %s 호출부에 도달하지 않음" % (where, caller))
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("corpus")
    parser.add_argument("--base", required=True, help="기준 트리: git 리비전이나 dochan/ 을 담은 디렉터리")
    parser.add_argument("--head", default="HEAD", help="비교할 트리(기본 HEAD)")
    parser.add_argument("--repo", default=str(REPO), help="리비전을 찾을 git 저장소")
    parser.add_argument("--chunk-size", type=int, action="append", default=[],
                        help="head 트리를 이 읽기 조각 크기로도 돌린다(여러 번 줄 수 있음)")
    parser.add_argument("--python", default=sys.executable, help="자식 실행에 쓸 인터프리터")
    parser.add_argument("--roots", help="공개 하위 root 의 쉼표 구분 목록")
    parser.add_argument("--workers", type=int, default=6)
    parser.add_argument("--timeout", type=float, default=180.0, help="건당 제한 시간(초)")
    parser.add_argument("--allow-unreached", action="store_true",
                        help="zip_salvage 의 iterparse 호출부가 불리지 않아도 실패로 보지 않는다")
    parser.add_argument("--output", help="전체 보고서를 쓸 JSON 경로")
    args = parser.parse_args(argv)
    if args.workers < 1 or args.timeout <= 0 or any(size < 1 for size in args.chunk_size):
        parser.error("workers·timeout·chunk-size 는 양수여야 함")
    corpus = Path(args.corpus).resolve()
    with tempfile.TemporaryDirectory(prefix="dochan-zip-trees-") as workdir:
        roots = args.roots.split(",") if args.roots else None
        rows = inventory(corpus, roots)
        listing = Path(workdir) / "listing.json"
        listing.write_text(json.dumps(rows), encoding="utf-8")
        base = resolve_tree(args.base, args.repo, workdir, "base")
        head = resolve_tree(args.head, args.repo, workdir, "head")
        plan = [(base, "base", 0), (head, "head", 0)] + [(head, "head", size) for size in args.chunk_size]
        runs = []
        for tree, label, size in plan:
            print("실행: %s, 조각 %d, 문서 %d개" % (label, size, len(rows)), file=sys.stderr, flush=True)
            runs.append(run_tree(args.python, tree, label, size, listing, corpus, workdir,
                                 args.workers, args.timeout))
    report = build_report(runs, args.allow_unreached)
    report["base"], report["head"] = args.base, args.head
    if args.output:
        Path(args.output).write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(dict(report, differences=report["differences"][:5]), ensure_ascii=False, indent=1))
    return 1 if report["problems"] else 0


# ---- 자식 프로세스: 지정한 트리의 dochan 만 불러 표본을 처리한다 ----

_CALLS = Counter()


class _Deadline(BaseException):
    """파서의 예외 처리보다 바깥에서 시간 제한을 알린다."""


def _expire(_signum, _frame):
    raise _Deadline()


def _count_iterparse(safe_xml):
    real = safe_xml.iterparse

    def counted(*args, **kwargs):
        caller = sys._getframe(1).f_code.co_name
        _CALLS[caller, "calls"] += 1
        events = real(*args, **kwargs)

        def relay():
            seen = 0
            try:
                for item in events:
                    seen += 1
                    yield item
            finally:
                _CALLS[caller, "events"] += seen
                events.close()
        return relay()

    safe_xml.iterparse = counted


def _summarize(doc):
    from dochan.output.json_out import to_json
    from dochan.output.markdown import to_markdown

    body = to_markdown(doc)
    errors = [str(message) for message in doc.errors]
    if any(message.startswith("ERR:") for message in errors):
        flag = "F"
    else:
        flag = "W" if any("로컬 헤더에서 부품" in message for message in errors) else "-"
    return [hashlib.sha256(body.encode("utf-8")).hexdigest()[:20],
            hashlib.sha256(to_json(doc).encode("utf-8")).hexdigest()[:20],
            len(errors), hashlib.sha256("\n".join(errors).encode("utf-8")).hexdigest()[:20],
            flag, len(body)]


def _guarded(operation, timeout):
    alarm = hasattr(signal, "SIGALRM")
    if alarm:
        signal.signal(signal.SIGALRM, _expire)
        signal.setitimer(signal.ITIMER_REAL, timeout)
    try:
        return operation()
    except _Deadline:
        return ["TIMEOUT"]
    except Exception as exc:
        return ["EXC", type(exc).__name__ + ": " + str(exc)[:300]]
    finally:
        if alarm:
            signal.setitimer(signal.ITIMER_REAL, 0)


def _measure(job):
    corpus, relative, kind, damaged, timeout = job
    from dochan.hwpx.parser import HWPXParser
    from dochan.ooxml.docx import DOCXReader
    from dochan.ooxml.pptx import PPTXReader
    from dochan.ooxml.xlsx import XLSXReader
    from dochan.reader import Dochan
    from scripts.probe_zip_salvage import cut_offsets

    readers = {"docx": DOCXReader, "pptx": PPTXReader, "xlsx": XLSXReader}
    path = Path(corpus) / relative
    before = Counter(_CALLS)
    cuts = {}
    if damaged:
        cuts["original"] = _guarded(lambda: _summarize(Dochan(str(path)).doc), timeout)
    else:
        data = path.read_bytes()
        try:
            offsets = cut_offsets(data)
        except Exception as exc:
            offsets = {}
            cuts["uncut"] = ["NOCUT", type(exc).__name__]

        def parse(blob):
            with io.BytesIO(blob) as source:
                doc = (HWPXParser().parse(source) if kind == "hwpx" else readers[kind]().read(source))
                return _summarize(doc)

        for label, offset in offsets.items():
            cuts[label] = _guarded(lambda: parse(data[:offset]), timeout)
    delta = Counter(_CALLS)
    delta.subtract(before)
    return relative, cuts, [[caller, what, count] for (caller, what), count in delta.items() if count]


def _worker(spec_path):
    spec = json.loads(Path(spec_path).read_text(encoding="utf-8"))
    here = str(Path(__file__).resolve().parent)
    sys.path[:] = [entry for entry in sys.path if entry and str(Path(entry).resolve()) != here]
    sys.path.insert(0, spec["tree"])
    sys.path.append(spec["repo"])  # scripts.probe_zip_salvage 의 절단점 계산만 빌려 쓴다
    import pyexpat

    import dochan
    from dochan.utils import safe_xml

    package = Path(dochan.__file__).resolve().parent
    if package != Path(spec["tree"]).resolve() / "dochan":
        raise SystemExit("다른 dochan 을 불러옴: " + str(package))
    default_chunk = safe_xml.CHUNK_SIZE
    if spec["chunk_size"]:
        safe_xml.CHUNK_SIZE = spec["chunk_size"]
    _count_iterparse(safe_xml)
    rows = json.loads(Path(spec["listing"]).read_text(encoding="utf-8"))
    jobs = [(spec["corpus"], relative, kind, damaged, spec["timeout"]) for relative, kind, damaged in rows]
    started = time.time()
    result, calls = {}, {}

    def collect(measured):
        for number, (relative, cuts, delta) in enumerate(measured, 1):
            result[relative] = cuts
            for caller, what, count in delta:
                entry = calls.setdefault(caller, {"calls": 0, "events": 0})
                entry[what] += count
            if number % 500 == 0:
                print("  %d/%d (%d초)" % (number, len(jobs), time.time() - started),
                      file=sys.stderr, flush=True)

    if spec["workers"] == 1:
        collect(map(_measure, jobs))
    else:
        import multiprocessing

        with multiprocessing.get_context("fork").Pool(spec["workers"]) as pool:
            collect(pool.imap_unordered(_measure, jobs, chunksize=4))
    Path(spec["output"]).write_text(json.dumps({
        "chunk_size": spec["chunk_size"], "default_chunk_size": default_chunk,
        "effective_chunk_size": safe_xml.CHUNK_SIZE, "dochan": str(package),
        "batching": "def batches" in Path(safe_xml.__file__).read_text(encoding="utf-8"),
        "python": sys.version.split()[0], "expat": pyexpat.EXPAT_VERSION,
        "hash_seed": os.environ.get("PYTHONHASHSEED"),
        "hash_randomization": sys.flags.hash_randomization,
        "seconds": round(time.time() - started), "calls": dict(sorted(calls.items())),
        "result": result}, ensure_ascii=False), encoding="utf-8")
    return 0


if __name__ == "__main__":
    if sys.argv[1:2] == ["--worker"]:
        raise SystemExit(_worker(sys.argv[2]))
    raise SystemExit(main())
