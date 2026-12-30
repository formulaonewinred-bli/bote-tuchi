"""1号艇・2号艇の級別（A1/A2/B1/B2）の組み合わせごとに、的中率・回収率を調べる。

1) 実際の記録（data/checks.csv）：級別が空の行は、公式サイトの過去のレース一覧から補う
2) 過去N日の公式データ：番組表ファイル（級別）＋競走成績ファイル（結果）で、ガチガチ条件のレースを集計
結果は CLASS_REPORT.md。  python -m bot.class_analysis [--days 180]
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import re
import unicodedata
from collections import defaultdict

from . import official
from .common import ROOT, http_get, load_config, log, now_jst
from .results import CHECK_FIELDS, CHECKS, RESULTS, parse_k_results
from .stats import Rates, extract_lzh, k_url, parse_k_text

OUT = ROOT / "CLASS_REPORT.md"


def b_url(d: dt.date) -> str:
    return f"https://www1.mbrace.or.jp/od2/B/{d:%Y%m}/b{d:%y%m%d}.lzh"


def parse_b_classes(text: str) -> dict[str, str]:
    """番組表テキスト → {登番: 級別}（その日の出走選手）"""
    out = {}
    for raw in text.splitlines():
        line = unicodedata.normalize("NFKC", raw)
        m = re.match(r"^\s*([1-6])\s+(\d{4})\s*(.*)$", line)
        if not m:
            continue
        k = re.search(r"(A1|A2|B1|B2)", m.group(3))
        if k:
            out[m.group(2)] = k.group(1)
    return out


def fill_live_classes():
    with open(CHECKS, encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    cache = {}
    n = 0
    for r in rows:
        if r.get("klass1") and r.get("klass2"):
            continue
        key = (r["date"], r["jcd"])
        if key not in cache:
            cache[key] = {x.rno: x for x in official.fetch_races(r["jcd"], r["date"])}
        race = cache[key].get(int(r["rno"]))
        if race and len(race.racers) >= 2:
            r["klass1"], r["klass2"] = race.racers[0].klass, race.racers[1].klass
            n += 1
    with open(CHECKS, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=CHECK_FIELDS, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    log(f"実際の記録に級別を補完：{n} 件")
    return rows


def stat(g, bets):
    n = len(g)
    hit = [r for r in g if r["trifecta"] in bets]
    ret = sum(int(r["payout"]) for r in hit if r["payout"])
    in1 = sum(1 for r in g if r["trifecta"].startswith("1-"))
    return n, len(hit), ret, in1


def pct(a, b):
    return f"{a / b * 100:.0f}%" if b else "-"


def table(groups, bets, title, note=""):
    lines = [f"## {title}", ""] + ([note, ""] if note else [])
    lines += ["| 1号艇×2号艇 | レース数 | 的中率 | 回収率 | 1号艇1着率 |", "|---|---|---|---|---|"]
    order = [f"{a}×{b}" for a in ("A1", "A2", "B1", "B2") for b in ("A1", "A2", "B1", "B2")]
    for k in sorted(groups, key=lambda k: order.index(k) if k in order else 99):
        n, h, ret, in1 = stat(groups[k], bets)
        lines.append(f"| {k} | {n} | {pct(h, n)} | {pct(ret, n * 100 * len(bets))} | {pct(in1, n)} |")
    return lines + [""]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=180)
    a = ap.parse_args()
    cfg = load_config()
    bets = cfg.get("odds_top2_allowed") or ["1-2-3", "1-3-2", "1-2-4"]

    # 1) 実際の記録
    rows = fill_live_classes()
    with open(RESULTS, encoding="utf-8") as f:
        res = {(r["date"], r["jcd"], str(r["rno"])): r for r in csv.DictReader(f)}
    live = [{**r, **res[(r["date"], r["jcd"], str(r["rno"]))]} for r in rows
            if (r["date"], r["jcd"], str(r["rno"])) in res and r["date"] >= "20261119"]
    g_all, g_notify = defaultdict(list), defaultdict(list)
    for r in live:
        k = f"{r.get('klass1') or '?'}×{r.get('klass2') or '?'}"
        g_all[k].append(r)
        if r["verdict"] == "notify":
            g_notify[k].append(r)

    # 2) 過去の公式データ
    rates = Rates(a.days)
    hist = defaultdict(list)
    today = now_jst().date()
    for i in range(a.days, 0, -1):
        d = today - dt.timedelta(days=i)
        ds = d.strftime("%Y%m%d")
        kb, bb = http_get(k_url(d), binary=True), http_get(b_url(d), binary=True)
        if not kb or not bb:
            continue
        try:
            ktext, btext = extract_lzh(kb), extract_lzh(bb)
        except Exception as e:  # noqa: BLE001
            log(f"{ds}: 解凍失敗 {e}")
            continue
        cls = parse_b_classes(btext)
        rs = parse_k_results(ktext)
        for r in parse_k_text(ktext, ds):
            got = rs.get((r["jcd"], int(r["rno"])))
            n1, _ = rates.nige(r["c1"])
            n2, _ = rates.nigashi(r["c2"])
            if not got or n1 is None or n2 is None or n1 < cfg["nige_min"] or n2 < cfg["nigashi_min"]:
                continue
            k = f"{cls.get(r['c1'], '?')}×{cls.get(r['c2'], '?')}"
            hist[k].append({"trifecta": got[0], "payout": got[1]})
        if i % 30 == 0:
            log(f"{ds} まで（ガチガチ条件 {sum(len(v) for v in hist.values())} レース）")

    lines = ["# 1号艇・2号艇の級別ごとの成績", "",
             f"更新：{now_jst():%Y-%m-%d %H:%M}", "",
             f"- 的中＝3連単が {' / '.join(bets)} のどれか。回収率はこの{len(bets)}点を各100円買った場合",
             "- 級別は1コース・2コースに入った選手（過去データ）、1号艇・2号艇（実際の記録）で判定", ""]
    lines += table(g_notify, bets, "実際の記録：通知したレース（11/19〜）")
    lines += table(g_all, bets, "実際の記録：チェックした全レース（通知＋除外＋記録のみ）")
    lines += table(hist, bets, f"過去{a.days}日の公式データ：ガチガチ条件の全レース",
                   "オッズ・展示・レースの種類の条件は含みません")
    OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
