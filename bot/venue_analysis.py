"""場ごとの当たりやすさを、過去の公式成績（競走成績ファイル）で調べる。

対象：過去 N 日の全レース。そのうち「ガチガチ条件」（1号艇の逃げ率・2号艇の逃し率が設定値以上）
に当たるレースで、3連単が狙いの組番（config の odds_top2_allowed）になった率と、
その組番を各100円買った場合の回収率を場ごとに出す。結果は VENUE_REPORT.md。

※ オッズ・展示の条件は過去データがないので含まない。逃げ率・逃し率は同じ期間のデータで計算している。
  python -m bot.venue_analysis [--days 180]
"""
from __future__ import annotations

import argparse
import datetime as dt
from collections import defaultdict

from .common import ROOT, VENUES, http_get, load_config, log, now_jst
from .results import parse_k_results
import re
import unicodedata

from .stats import RACE_DIST, RACE_HEAD, Rates, extract_lzh, k_url, parse_k_text


def race_names(text: str) -> dict[tuple[str, int], str]:
    """{(場コード, R): レース名（例: 優勝戦）}"""
    out, jcd = {}, None
    for raw in text.splitlines():
        line = unicodedata.normalize("NFKC", raw)
        m = re.match(r"^(\d{2})KBGN", line.strip())
        if m:
            jcd = m.group(1)
            continue
        m = RACE_HEAD.match(line)
        if m and jcd and RACE_DIST.search(line):
            name = line[m.end():RACE_DIST.search(line).start()].strip()
            out[(jcd, int(m.group(1)))] = re.sub(r"\s+", "", name)
    return out

OUT = ROOT / "VENUE_REPORT.md"


def collect(days: int) -> list[dict]:
    rows = []
    today = now_jst().date()
    for i in range(days, 0, -1):
        d = today - dt.timedelta(days=i)
        ds = d.strftime("%Y%m%d")
        blob = http_get(k_url(d), binary=True)
        if not blob:
            continue
        try:
            text = extract_lzh(blob)
        except Exception as e:  # noqa: BLE001
            log(f"{ds}: 解凍失敗 {e}")
            continue
        res = parse_k_results(text)
        names = race_names(text)
        for r in parse_k_text(text, ds):
            got = res.get((r["jcd"], int(r["rno"])))
            if got:
                rows.append({**r, "trifecta": got[0], "payout": got[1],
                             "name": names.get((r["jcd"], int(r["rno"])), "")})
        if i % 20 == 0:
            log(f"{ds} まで {len(rows)} レース")
    return rows


def stat(g, bets):
    n = len(g)
    hit = [r for r in g if r["trifecta"] in bets]
    ret = sum(int(r["payout"]) for r in hit if r["payout"])
    in1 = sum(1 for r in g if r["trifecta"].startswith("1-"))
    return n, len(hit), ret, in1


def pct(a, b):
    return f"{a / b * 100:.0f}%" if b else "-"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=180)
    a = ap.parse_args()
    cfg = load_config()
    bets = cfg.get("odds_top2_allowed") or ["1-2-3", "1-3-2", "1-2-4"]
    rates = Rates(a.days)
    rows = collect(a.days)
    log(f"合計 {len(rows)} レース")

    def gachi(r):
        n1, _ = rates.nige(r["c1"])
        n2, _ = rates.nigashi(r["c2"])
        return n1 is not None and n2 is not None and n1 >= cfg["nige_min"] and n2 >= cfg["nigashi_min"]

    by_all, by_g = defaultdict(list), defaultdict(list)
    for r in rows:
        by_all[r["jcd"]].append(r)
        if gachi(r):
            by_g[r["jcd"]].append(r)

    g_all = [r for v in by_g.values() for r in v]
    tn, th, tr, _ = stat(g_all, bets)
    base_hit = th / tn if tn else 0

    table = []
    for jcd in sorted(by_all):
        n, h, ret, in1 = stat(by_g.get(jcd, []), bets)
        an, ah, _, ain1 = stat(by_all[jcd], bets)
        table.append((jcd, n, h, ret, in1, an, ah, ain1))
    table.sort(key=lambda t: -(t[2] / t[1]) if t[1] else 1)

    lines = [
        "# 場ごとの当たりやすさ（過去の公式成績より）", "",
        f"更新：{now_jst():%Y-%m-%d %H:%M}　集計期間：直近{a.days}日　全{len(rows):,}レース", "",
        f"- **ガチガチ条件**＝1号艇の逃げ率{cfg['nige_min']}%以上・2号艇の逃し率{cfg['nigashi_min']}%以上（進入コースで判定）",
        f"- **的中**＝3連単が {' / '.join(bets)} のどれか。回収率はこの{len(bets)}点を各100円買った場合",
        "- オッズ・展示の条件は過去データがないため含みません。レースの種類（企画・優勝戦など）も区別していません",
        f"- 全場平均（ガチガチ条件）：{tn:,}レース、的中率 {pct(th, tn)}、回収率 {pct(tr, tn * 100 * len(bets))}", "",
        "| 場 | ガチガチ条件のレース数 | 的中率 | 回収率 | 1号艇1着率 | 参考：全レースの的中率 | 参考：全レースの1号艇1着率 |",
        "|---|---|---|---|---|---|---|",
    ]
    for jcd, n, h, ret, in1, an, ah, ain1 in table:
        mark = ""
        if n >= 50 and h / n >= base_hit + 0.05:
            mark = " ▲"
        elif n >= 50 and h / n <= base_hit - 0.05:
            mark = " ▼"
        lines.append(f"| {VENUES.get(jcd, jcd)}{mark} | {n} | {pct(h, n)} | {pct(ret, n * 100 * len(bets))} | "
                     f"{pct(in1, n)} | {pct(ah, an)} | {pct(ain1, an)} |")
    lines += ["", f"▲＝全場平均より的中率が5ポイント以上高い／▼＝5ポイント以上低い（ガチガチ条件のレースが50件以上の場のみ）"]

    # ---- 企画レース枠（場×R）ごと ----
    from .common import NAME_TO_JCD
    kik = []
    for venue, rnos in (cfg.get("kikaku") or {}).items():
        jcd = NAME_TO_JCD.get(venue)
        for rno in rnos or []:
            allr = [r for r in by_all.get(jcd, []) if int(r["rno"]) == rno]
            gr = [r for r in by_g.get(jcd, []) if int(r["rno"]) == rno]
            n, h, ret, in1 = stat(gr, bets)
            an, ah, aret, ain1 = stat(allr, bets)
            kik.append((venue, rno, n, h, ret, in1, an, ah, aret, ain1))
    kik.sort(key=lambda t: (-(t[3] / t[2]) if t[2] >= 10 else 1, -t[2]))
    lines += ["", "## 企画レース枠（場×R）ごと", "",
              "その場・そのRの過去レース全体の集計です（企画が実施されなかった日も含みます）。"
              "ガチガチ条件のレースが10件未満の枠は、数が少なすぎるため下にまとめています。", "",
              "| 企画枠 | ガチガチ条件のレース数 | 的中率 | 回収率 | 1号艇1着率 | 参考：全レース数 | 参考：全レースの的中率 | 参考：全レースの回収率 |",
              "|---|---|---|---|---|---|---|---|"]
    for venue, rno, n, h, ret, in1, an, ah, aret, ain1 in kik:
        lines.append(f"| {venue}{rno}R | {n} | {pct(h, n)} | {pct(ret, n * 100 * len(bets))} | {pct(in1, n)} | "
                     f"{an} | {pct(ah, an)} | {pct(aret, an * 100 * len(bets))} |")
    # ---- 優勝戦・準優勝戦（12R）の場ごと ----
    for label, test in [("優勝戦（12R）", lambda r: "優勝" in r["name"] and "準優" not in r["name"]),
                        ("準優勝戦（12R）", lambda r: "準優" in r["name"])]:
        lines += ["", f"## {label}：場ごと", "",
                  "| 場 | ガチガチ条件のレース数 | 的中率 | 回収率 | 1号艇1着率 | 参考：全レース数 | 参考：全レースの回収率 |",
                  "|---|---|---|---|---|---|---|"]
        tbl = []
        for jcd in sorted(by_all):
            allr = [r for r in by_all[jcd] if int(r["rno"]) == 12 and test(r)]
            gr = [r for r in by_g.get(jcd, []) if int(r["rno"]) == 12 and test(r)]
            n, h, ret, in1 = stat(gr, bets)
            an, ah, aret, _ = stat(allr, bets)
            tbl.append((VENUES.get(jcd, jcd), n, h, ret, in1, an, aret))
        tbl.sort(key=lambda t: -(t[3] / (t[1] * 300)) if t[1] else 1)
        for v, n, h, ret, in1, an, aret in tbl:
            lines.append(f"| {v} | {n} | {pct(h, n)} | {pct(ret, n * 100 * len(bets))} | {pct(in1, n)} | {an} | "
                         f"{pct(aret, an * 100 * len(bets))} |")
        g_all = [r for jcd in by_g for r in by_g[jcd] if int(r["rno"]) == 12 and test(r)]
        n, h, ret, in1 = stat(g_all, bets)
        lines.append(f"| **全場** | {n} | {pct(h, n)} | {pct(ret, n * 100 * len(bets))} | {pct(in1, n)} | | |")
        log(f"{label} 名前一致 {sum(1 for r in rows if int(r['rno']) == 12 and test(r))} レース")
    OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    log("VENUE_REPORT.md を作成")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
