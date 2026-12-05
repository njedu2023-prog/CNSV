"""Check annual counts with Python 3; optionally reconstruct them from local XLSX rows."""
import argparse
import collections
import datetime
import hashlib
import json
from pathlib import Path
import posixpath
import re
import xml.etree.ElementTree as ET
import zipfile

HERE = Path(__file__).resolve().parent
NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
REL = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
LABELS = ["涨停", "上涨未涨停", "平盘", "下跌未跌停", "跌停", "停牌", "退市", "尚未到期", "资料待核"]
FIELDS = ["events", "observed", "limit_up", "up_nonlimit", "flat", "down_nonlimit",
          "limit_down", "suspended", "delisted", "pending", "missing"]
GROUPS = {"旧制新股首日": "ipo44", "退市整理期": "delist10", "未股改非ST股": "s_share5"}
YEARS = list(map(str, range(2021, 2027)))
PARTS = ["regular", *GROUPS.values()]


def require(condition, msg):
    if not condition:
        raise ValueError(msg)


def sums(rows):
    return list(map(sum, zip(*rows)))


def audit_summary(data):
    scopes = data["scopes"]
    require(data["columns"] == FIELDS and set(scopes) == set(PARTS + ["all"]), "unexpected schema")
    for group, years in scopes.items():
        require(set(years) == set(YEARS+["all"]), f"years in {group}")
        for year, row in years.items():
            require(len(row) == len(FIELDS) and all(type(x) is int and x >= 0 for x in row),
                    f"invalid count in {group} {year}")
            require(row[0] == sum(row[2:]) and row[1] == sum(row[2:7]), f"denominator in {group} {year}")
        require(years["all"] == sums(years[y] for y in YEARS), f"year sum in {group}")
    for year in YEARS+["all"]:
        require(scopes["all"][year] == sums(scopes[g][year] for g in PARTS), f"group sum in {year}")


def sheet_paths(z):
    rels = {r.get("Id"): r.get("Target") for r in ET.fromstring(z.read("xl/_rels/workbook.xml.rels"))}
    paths = {}
    for s in ET.fromstring(z.read("xl/workbook.xml")).find(NS+"sheets"):
        target = rels[s.get(REL)]
        paths[s.get("name")] = target.lstrip("/") if target.startswith("/") else posixpath.normpath(posixpath.join("xl", target))
    return paths


def rows(z, member, first, texts):
    with z.open(member) as f:
        for _, elem in ET.iterparse(f, events=("end",)):
            if elem.tag != NS+"row":
                continue
            if int(elem.get("r")) >= first:
                result = {}
                for cell in elem.findall(NS+"c"):
                    col = re.match(r"[A-Z]+", cell.get("r"))[0]
                    value = cell.findtext(NS+"v")
                    if cell.get("t") == "s":
                        value = texts[int(value)]
                    elif cell.get("t") == "inlineStr":
                        value = "".join(v.text or "" for v in cell.iter(NS+"t"))
                    result[col] = value
                yield result
            elem.clear()


def verify_file(data, file):
    digest = hashlib.sha256(file.read_bytes()).hexdigest()
    require(digest == data["workbook"]["sha256"], "Workbook SHA-256 differs from the archived version.")
    tallies = collections.defaultdict(collections.Counter)
    seen = set()
    ticks = lambda s: None if s is None else int(round(float(s)*100))
    with zipfile.ZipFile(file) as z:
        members = sheet_paths(z)
        texts = ["".join(t.text or "" for t in si.iter(NS+"t")) for si in ET.fromstring(z.read("xl/sharedStrings.xml"))] if "xl/sharedStrings.xml" in z.namelist() else []
        for sheet in ["事件"+y for y in YEARS]+["特殊事件"]:
            special = sheet == "特殊事件"
            for x in rows(z, members[sheet], 21 if special else 8, texts):
                if not x.get("D"):
                    continue
                day = datetime.date(1899, 12, 30) + datetime.timedelta(days=int(float(x["B"])))
                year, code = str(day.year), x["D"]
                require(day.isoformat() >= data["window"]["first_trading_day"] and day.isoformat() <= data["window"]["as_of"] and (year == sheet[-4:] or special), f"bad event date {day}")
                require((day, code) not in seen and float(x["C"]) > float(x["B"]), f"duplicate or invalid date: {day} {code}")
                seen.add((day, code))
                require(ticks(x["H"]) == ticks(x["I"]), f"D close differs from upper limit: {day} {code}")
                g = GROUPS[x["T"]] if special else "regular"
                tag = x["P"]
                pc, close, up, down = (ticks(x.get(c)) for c in "KLMN")
                if tag in LABELS[:5]:
                    require(pc is not None and close is not None, f"missing quote at {day} {code}")
                    expected = ("涨停" if close == up else "跌停" if close == down else
                                "平盘" if close == pc else "上涨未涨停" if close > pc else "下跌未跌停")
                    require(expected == tag, f"D+1 classification at {day} {code}: {expected} / {tag}")
                else:
                    require(tag in LABELS[5:] and close is None, f"unexpected missing quote label at {day} {code}")
                tallies[g, year][tag] += 1
    for g in PARTS:
        for y in YEARS:
            freq = [tallies[g,y][label] for label in LABELS]
            require([sum(freq), sum(freq[:5]), *freq] == data["scopes"][g][y], f"rows differ: {g} {y}")
    require(len(seen) == data["scopes"]["all"]["all"][0], "event count changed")
    print(f"Workbook verified: {len(seen):,} unique events (SHA-256 {digest}).")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--workbook", type=Path, help="Path to the locally archived workbook")
    args = p.parse_args()
    data = json.loads((HERE / "annual.json").read_text(encoding="utf-8"))
    audit_summary(data)
    print("Annual counts, scope totals and denominators agree.")
    if args.workbook is not None:
        verify_file(data, args.workbook)
