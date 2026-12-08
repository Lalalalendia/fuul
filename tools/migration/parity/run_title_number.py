"""Differential candidate: raw title extraction; never use the Python result as Rust input."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import random
import subprocess
import sys
import unicodedata
import zipfile

ROOT = Path(__file__).resolve().parents[3]
SOURCE = "src/full_cycle_app/sources/chapter_titles.py"
BASELINE = "1d137e2da8e8ede685e4194e6a45670ecd29a3a5"
SEED = 20261211


def digest(data):
    return hashlib.sha256(data).hexdigest()


def fixture(module):
    cases = ["", " ", "番外篇", "第1章 标题", "第1章标题", "Chapter 2. Глава 7",
             "第9章 A Chapter 3", "xChapter 3", "Глава 7a", "Глава 7_foo",
             "Глава №2", "Глава -3", "\ufeff### 【第００７章 标题】",
             "Ｃｈａｐｔｅｒ １２", "Глава ١٢", "Chapter 𝟡",
             "ГЛАВА тысяча двести тридцать четвёртая", "Глава XYZ первая",
             "Глава неизвестная первая", "Глава неизвестная\nГлава первая",
             "Chapter 9223372036854775807", "Chapter 9223372036854775808",
             "Chapter 9223372036854775808x", "Глава ١２3", "第Ⅳ章", "Chapter ⑫",
             "Chapter \u200b1", "Chapter 1\u0301", "Глава. первая", "####### Глава 2"]
    words = list(dict.fromkeys([*module._RU_CARDINAL_UNITS, *module._RU_CARDINAL_TEENS,
        *module._RU_CARDINAL_TENS, *module._RU_CARDINAL_HUNDREDS, *module._RU_ORDINALS,
        *sorted(module._RU_THOUSANDS), "четвёртая", "трёх", "неизвестно"]))
    for word in words:
        for form in (word, word.upper(), word.title()):
            cases.extend([f"Глава {form}", f"### [Глава {form} — название]",
                          f"Глава сто {form} и ещё", f"Глава {form} неизвестная первая"])
    zeros = [i for i in range(sys.maxunicode+1) if unicodedata.decimal(chr(i),None)==0]
    for zero in zeros:
        for n in (0, 1, 12, 309, 9001):
            digits = "".join(chr(zero+int(d)) for d in str(n))
            cases.extend([f"Глава {digits}.", f"Ch-{digits} end", f"第 {digits} 回",
                          f"Chapter {digits}x", f"Chapter {digits}\u0301"])
    prefixes = ("", "x", "_", "字", " ", "\u0301", "\u200d", "\n", "—", "12", "½", "\x1c")
    suffixes = ("", " ", ".", "a", "_", "字", "\u0301", "\u200d", "\n", "—", "½", "\x1f")
    heads = ("Chapter ", "CH-", "Глава.", "ГЛАВА #", "第", "第 ０")
    for left in prefixes:
        for head in heads:
            for right in suffixes:
                if head.startswith("第"):
                    cases.append(f"{left}{head}12章{right}")
                else:
                    cases.append(f"{left}{head}12{right}")
    rng = random.Random(SEED)
    shells = (("",""), ("【","】"), ("[","]"), ("（","）"), ("「","」"),
              ("### ",""), ("\ufeff ## ",""), ("{","}"), (" "," "))
    for _ in range(5000):
        n = rng.randrange(0,10000000)
        raw = rng.choice((f"Chapter {n}", f"第{n}章 标题", f"Глава {n}",
                          f"Глава {' '.join(rng.choices(words,k=rng.randrange(1,6)))}",
                          "Глава неизвестная", "番外篇", f"Глава {n}abc",
                          f"Chapter {n} Глава {rng.randrange(100)}",
                          f"Chapter {n} Chapter {n+1}", f"Глава \n{rng.choice(words)}",
                          f"第{n}章回", f"Глава 0{n}", f"Chapter {n}.0"))
        left,right = rng.choice(shells)
        cases.append(left+raw+right)
    return list(dict.fromkeys(cases))


def expected(module, titles):
    result = []
    for title in titles:
        number = module.extract_chapter_number_smart(title)
        result.append("_" if number is None else str(number) if -(1<<63)<=number<(1<<63) else "OVERFLOW")
    return result


def compare(left,right):
    if len(left)!=len(right):
        return {"kind":"length","expected":len(left),"actual":len(right)}
    for index,(a,b) in enumerate(zip(left,right)):
        if a!=b: return {"kind":"value","index":index,"expected":a,"actual":b}
    return None


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--candidate",type=Path,required=True)
    parser.add_argument("--out",type=Path,required=True)
    args=parser.parse_args()
    args.out.mkdir(parents=True,exist_ok=True)
    source=(ROOT/SOURCE).read_bytes()
    with zipfile.ZipFile(ROOT/"full_cycle_app99.zip") as archive:
        assert source==archive.read(SOURCE), "changed oracle"
    sys.path.insert(0,str(ROOT/"src"))
    from full_cycle_app.sources import chapter_titles as module
    titles=fixture(module)
    wire="".join(title.encode("utf-8").hex()+"\n" for title in titles)
    want=expected(module,titles)
    assert want==expected(module,titles)
    altered=want.copy(); altered[0]="invalid"
    assert compare(want,altered) and compare(want,want[:-1]) and compare(want,want+["invalid"])
    candidate=args.candidate.resolve()
    runs=[subprocess.run([str(candidate)],input=wire,text=True,encoding="utf-8",
                         capture_output=True,timeout=60,check=False) for _ in range(2)]
    actual=runs[0].stdout.splitlines()
    mismatch=compare(want,actual)
    if mismatch and mismatch.get("kind")=="value":
        mismatch["title"]=titles[mismatch["index"]]
    passed=all(r.returncode==0 and not r.stderr for r in runs) and runs[0].stdout==runs[1].stdout and mismatch is None
    report={"python_sha":BASELINE,"oracle_sha256":digest(source),"python_unicode":unicodedata.unidata_version,
            "candidate_sha256":digest(candidate.read_bytes()),"fixture_sha256":digest(wire.encode("ascii")),
            "seed":SEED,"scenarios":len(titles),"negative_controls":"PASS","repeatable":runs[0].stdout==runs[1].stdout,
            "exit_codes":[r.returncode for r in runs],"first_mismatch":mismatch,
            "status":"PASS" if passed else "FAIL",
            "scope":"raw UTF-8 title strings; Python integer overflow translated to explicit typed boundary; no UI or persistence"}
    for name,value in (("fixture.json",json.dumps(titles,ensure_ascii=False,indent=2)),
                       ("fixture.hex",wire),("python.txt","\n".join(want)+"\n"),
                       ("rust.txt",runs[0].stdout),("rust.stderr.txt",runs[0].stderr),
                       ("report.json",json.dumps(report,ensure_ascii=False,indent=2)+"\n")):
        (args.out/name).write_bytes(value.encode("utf-8"))
    print(json.dumps(report,ensure_ascii=True))
    return 0 if passed else 1


if __name__=="__main__":
    raise SystemExit(main())
