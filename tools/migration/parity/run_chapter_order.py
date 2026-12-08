"""SOURCE-001 typed order policy: compare with real Python title extraction and order functions."""
from __future__ import annotations

import argparse
import hashlib
import itertools
import json
from pathlib import Path
import random
import subprocess
import sys
import zipfile

ROOT = Path(__file__).resolve().parents[3]
BASELINE = "1d137e2da8e8ede685e4194e6a45670ecd29a3a5"
SEED = 20261210
SOURCES = ("src/full_cycle_app/sources/chapter_order.py",
           "src/full_cycle_app/sources/chapter_titles.py")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def fixture():
    rng = random.Random(SEED)
    values = (None, 0, 1, 2, 3)
    cases = []
    for length in range(6):
        for numbers in itertools.product(values, repeat=length):
            cases.append([(n, None) for n in numbers])
    for start in (1, 53):
        for length in range(2, 7):
            for permutation in itertools.permutations(range(start, start+length)):
                cases.append([(n, 0 if i % 2 else n) for i, n in enumerate(permutation)])
    cases.append([(n, None) for n in (53,54,55,56,57,58,61,62,63,64,59,60,65)])
    cases.append([(n, None) for n in range(20,0,-1)])
    cases.append([(n,n) for n in (3,1,2)])
    cases.append([(n, idx) for n,idx in ((5,-1),(7,0),(2,None))])
    for _ in range(2000):
        length = rng.randrange(0, 33)
        numbers = rng.sample(range(1,81), length) if rng.randrange(2) else [
            rng.choice((None,0,*range(1,25))) for _ in range(length)]
        cases.append([(n,rng.choice((None,0,-7,n,i+1))) for i,n in enumerate(numbers)])
    return cases


def text_title(n, i):
    if n is None:
        return "番外篇"
    styles = (f"第{n}章 标题", f"Chapter {n}. Title",
              f"Глава {n}. Название", f"【第{n:04d}章 标题】",
              f"### Chapter {n:04d}")
    return styles[i % len(styles)]


def oracle(cases):
    sys.path.insert(0,str(ROOT / "src"))
    from full_cycle_app.sources.chapter_order import (
        analyze_numbered_chapter_sequence, canonicalize_numbered_chapter_sequence,
        source_sequence_error,
    )
    from full_cycle_app.sources.chapter_titles import extract_chapter_number_smart
    expected = []
    for case_number, case in enumerate(cases):
        entries = []
        for i,(number,index) in enumerate(case):
            title = text_title(number,i+case_number)
            assert extract_chapter_number_smart(title) == number, (title, number)
            row = {"chapter_index": index, "row_id": i, "url": f"https://example.test/{i}"}
            if i % 3 == 0:
                row["title"] = title
                row["chapter_title"] = "番外篇"
            elif i % 3 == 1:
                row["chapter_title"] = title
            else:
                row["title"] = ""
                row["chapter_title"] = title
            entries.append(row)
        before = [dict(x) for x in entries]
        analysis = analyze_numbered_chapter_sequence(entries)
        ordered, again = canonicalize_numbered_chapter_sequence(entries)
        assert before == entries and again == analysis
        assert ordered == [before[x["row_id"]] for x in ordered]
        flags = (analysis.is_strictly_increasing, analysis.is_unique, analysis.is_contiguous,
                 analysis.has_high_confidence_order_violation, analysis.safe_reorder)
        expected.append("\t".join((
            str(analysis.parsed_count), str(analysis.total_count),
            ",".join(map(str,analysis.numbers)),
            "".join(str(int(x)) for x in flags),
            ",".join(str(x["row_id"]) for x in ordered),
            source_sequence_error(entries).encode("utf-8").hex(),
        )))
    return expected


def compare(expected, actual):
    if len(expected) != len(actual):
        return {"kind":"length","expected":len(expected),"actual":len(actual)}
    for index,(left,right) in enumerate(zip(expected,actual)):
        if left != right:
            return {"kind":"value","index":index,"expected":left,"actual":right}
    return None


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--candidate",type=Path,required=True)
    parser.add_argument("--out",type=Path,required=True)
    args = parser.parse_args()
    args.out.mkdir(parents=True,exist_ok=True)
    hashes = {}
    with zipfile.ZipFile(ROOT / "full_cycle_app99.zip") as archive:
        for path in SOURCES:
            data = (ROOT / path).read_bytes()
            assert data == archive.read(path), f"oracle mismatch: {path}"
            hashes[path] = digest(data)
    cases = fixture()
    fmt = lambda value: "_" if value is None else str(value)
    wire = "".join(";".join(f"{fmt(n)},{fmt(i)}" for n,i in case)+"\n" for case in cases)
    expected = oracle(cases)
    assert expected == oracle(cases), "non-repeatable Python oracle"
    altered = expected.copy()
    altered[0] = "invalid"
    assert compare(expected,altered) and compare(expected,expected[:-1])
    assert compare(expected,expected+["invalid"])
    candidate = args.candidate.resolve()
    runs = [subprocess.run([str(candidate)],input=wire,text=True,encoding="utf-8",
                           capture_output=True,timeout=60,check=False) for _ in range(2)]
    actual = runs[0].stdout.splitlines()
    mismatch = compare(expected,actual)
    passed = all(x.returncode == 0 and not x.stderr for x in runs) and runs[0].stdout == runs[1].stdout and mismatch is None
    report = {"python_sha":BASELINE,"oracle_sha256":hashes,"candidate_sha256":digest(candidate.read_bytes()),
              "seed":SEED,"fixture_sha256":digest(wire.encode("ascii")),
              "scenarios":len(cases),"chapter_rows":sum(map(len,cases)),
              "negative_controls":"PASS","candidate_repeatable":runs[0].stdout==runs[1].stdout,
              "candidate_exit_codes":[x.returncode for x in runs],"first_mismatch":mismatch,
              "status":"PASS" if passed else "FAIL",
              "scope":"typed numbers/indexes; real Python title parser verified on generated titles; Rust title extraction/TOC/EPUB persistence NOT RUN"}
    for name,value in (("fixture.tsv",wire),("python.tsv","\n".join(expected)+"\n"),
                       ("rust.tsv",runs[0].stdout),("rust.stderr.txt",runs[0].stderr),
                       ("report.json",json.dumps(report,indent=2)+"\n")):
        (args.out/name).write_bytes(value.encode("utf-8"))
    print(json.dumps(report))
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
