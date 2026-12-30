# 数時間おきのまとめ。記録（raw）と1分足から、影の売買を再現し、事前登録の基準で判定する。
#   同じ記録からは、いつ・どこで計算しても同じ答えになる。
import collections
import os
import time

import numpy as np

from . import DAY, DAY_MS, HOUR, MIN, VERSION, config, engine, judge, market, series, store, twaps
from .net import NetError
from .series import Series
from .twaps import Twap

GROUPS = {"thin": ("hip3", "spot"), "main": ("perp",)}
GROUP_JA = {"thin": "薄い市場（HIP-3・現物）", "main": "主な無期限"}


# ---------------------------------------------------------------- 記録を表に
class Record:
    """raw の並びを、TWAP の表・見ていた時間・旗・板の見本にまとめたもの。"""

    def __init__(self, recs, rule):
        self.n = len(recs)
        self.times = sorted({r["t"] for r in recs})
        self.t0, self.t1 = (self.times[0], self.times[-1]) if self.times else (0, 0)
        self.hot, self.book, self.coins = collections.defaultdict(list), collections.defaultdict(list), {}
        self.short = self.n429 = self.fail = self.fresh = 0
        tw, first, ok, act, end, gone = {}, {}, {}, {}, {}, set()
        for r in recs:
            for x in r.get("new", []):
                if x["k"] not in tw:
                    first[x["k"]] = r["t"]
                    tw[x["k"]] = Twap(x["k"], x["c"], x["d"], x["s"], x["m"], x["t"], stop_px=x.get("stop", 0.0), waiting=bool(x.get("trig")), px=x["px"], r24=x["r"])
            for k in r.get("ok", []):
                ok[k] = r["t"]
                gone.discard(k)
            for k, t in r.get("act", []):
                act.setdefault(k, t)
            for k, s, t, part in r.get("end", []):
                end.setdefault(k, (s, t, part))
            gone.update(r.get("lost", []))
            for c in r.get("hot", {}):
                self.hot[c].append(r["t"])
            for c, b in r.get("book", {}).items():
                self.book[c].append((b[0], b[2], b[3], b[1]))
            self.coins.update(r.get("coins", {}))
            self.fail += r.get("net", {}).get("fail", 0)
            self.n429 += r.get("net", {}).get("n429", 0)
            self.fresh += bool(r.get("fresh"))
        for k, x in tw.items():
            if k in act:
                x.t_start, x.waiting = act[k], False
            if k in end:
                s, t, part = end[k]
                x.status, x.t_end, x.exec_sz = s, 0 if s == "over" else t, part * x.sz
            elif not x.waiting:
                sure = max(ok.get(k, 0), x.t_start)                      # 動いていたと言い切れる、最後の時刻
                win = rule["lost_h"] * HOUR * (1 if x.r24 >= rule["hot_r24"] else 3)
                if k in gone or max(sure, first[k]) + win < min(self.t1, x.t_sched):     # 続きを確かめられないまま時間がたった
                    x.status, x.t_end = "lost", sure
        self.tw = tw
        self.by = collections.defaultdict(list)
        for x in tw.values():
            self.by[x.coin].append(x)
        # 見ていた時間: 間隔が gap_min 以内の、記録と記録の間
        g = rule["gap_min"] * MIN
        self.spans = []
        for a, b in zip(self.times, self.times[1:]):
            if b - a <= g:
                if self.spans and self.spans[-1][1] == a:
                    self.spans[-1][1] = b
                else:
                    self.spans.append([a, b])

    def seen(self, t0, n):
        """分ごとに、見ていたか。"""
        out = np.zeros(n, bool)
        for a, b in self.spans:
            i, j = int(-(-a // MIN)) - t0, int(b // MIN) - t0 + 1
            out[max(i, 0):max(min(j, n), 0)] = True
        return out

    def days(self, rule, settle_h):
        """日（UTC）ごとの、見ていた時間・有効か・締まったか。"""
        if not self.times:
            return []
        out = []
        per = collections.Counter(judge.day_of(t) for t in self.times)
        for d in range(judge.day_of(self.t0), judge.day_of(self.t1) + 1):
            a, b = d * DAY_MS, (d + 1) * DAY_MS
            h = sum(max(min(q, b) - max(p, a), 0) for p, q in self.spans) / HOUR
            done = self.t1 >= b + settle_h * HOUR
            out.append(dict(day=d, h=round(h, 2), n=per.get(d, 0), done=done, ok=done and h >= rule["day_hours"]))
        return out


# ---------------------------------------------------------------- 1分足
def usd_rows(day, rows):
    """保存した足 → (分, 始, 高, 安, 終, 売買代金ドル)。"""
    return [(day * DAY + m, o, h, l, c, v * (o + c) / 2) for m, o, h, l, c, v in rows]


class Candles:
    """銘柄ごとの足。終わった日は data ブランチのファイル、今日の分はメモリの中だけ。"""

    def __init__(self, root, log=print):
        self.root, self.log = root, log
        self.idx = store.candle_index(root)
        self.live = {}                                  # coin -> (開始の分, 終わりの分（含まない）, rows)
        self.fail = 0

    def fetch(self, client, coins, now_ms, back_h):
        end = now_ms // MIN                             # いまの分は、まだ途中なので使わない
        far = end - back_h * 60
        for c in coins:
            days = self.idx.get(c, {})
            lo = max(far, (max(days) + 1) * DAY if days else far)
            if end - lo < 1:
                continue
            try:
                cd = client.candles(c, lo * MIN, end * MIN - 1)
            except NetError as e:
                self.fail += 1
                self.log(f"  {c}: 足が読めません（{e}）")
                if self.fail >= 8:
                    self.log("  通信がうまくいかないので、保存してある足だけで続けます")
                    return
                continue
            if not cd:
                continue
            cd = [x for x in cd if lo <= int(x["t"]) // MIN < end]
            first = int(cd[0]["t"]) // MIN if cd else end       # 売買の無い分も埋めて返ってくるので、前が欠けていたら「まだ市場が無かった」
            rows = [(int(x["t"]) // MIN, x["o"], x["h"], x["l"], x["c"], x["v"]) for x in cd if market.fnum(x["v"]) > 0]
            by = collections.defaultdict(list)
            for r in rows:
                by[r[0] // DAY].append(r)
            for d in range(first // DAY, end // DAY + 1):
                a, b = max(first, d * DAY), (d + 1) * DAY
                if a >= min(b, end):
                    continue
                if end >= b + 5:                                # 終わった日だけ保存する
                    store.write_candles(self.root, c, d, a - d * DAY, DAY - 1, [(r[0] - d * DAY,) + r[1:] for r in by[d]])
                    self.idx.setdefault(c, {})[d] = store.candle_path(self.root, c, d)
                else:
                    self.live[c] = (a, end, [tuple(map(float, r)) for r in by[d]])

    def coins(self):
        return sorted(set(self.idx) | set(self.live))

    def reaches(self, ms):
        """この時刻までの足がそろっているか（保存した日と、今日の分で）。"""
        last = max([max(d) + 1 for d in self.idx.values()] or [0]) * DAY
        return max([last] + [b for _, b, _ in self.live.values()]) >= ms // MIN

    def load(self, coin, until_ms):
        """戻り値 (最初の分, 取った分の印, rows)。until_ms より後は見ない。"""
        lim = until_ms // MIN
        parts = []
        for d, p in sorted(self.idx.get(coin, {}).items()):
            if d * DAY < lim:
                _, _, lo, hi, rows = store.read_candles(p)
                parts.append((d * DAY + lo, d * DAY + hi + 1, usd_rows(d, rows)))
        if coin in self.live:
            a, b, rows = self.live[coin]
            parts.append((a, b, [(int(m), o, h, l, c, v * (o + c) / 2) for m, o, h, l, c, v in rows]))
        parts = [(a, min(b, lim), [r for r in rows if r[0] < lim]) for a, b, rows in parts if a < lim]
        if not parts:
            return None
        t0, t1 = min(p[0] for p in parts), max(p[1] for p in parts)
        have = np.zeros(t1 - t0, bool)
        rows = []
        for a, b, r in parts:
            have[a - t0:b - t0] = True
            rows += r
        return t0, have, rows


# ---------------------------------------------------------------- 並びを作る
def build(R, C, cfg, until_ms):
    rule, out = cfg["rule"], []
    for coin in C.coins():
        got = C.load(coin, until_ms)
        info = R.coins.get(coin)
        if got is None or info is None:
            continue
        t0, have, rows = got
        n = len(have)
        hs, can = series.half_spreads([(t, b, s) for t, b, s, _ in R.book.get(coin, [])], t0, n, cfg["cost"])
        S = Series(coin, info["kind"], info["label"], t0, have, rows, info["fee"], hs, can)
        acc = np.zeros(n, bool)
        for t in R.hot.get(coin, []):                               # 合図を使ってよい時間: 旗の60分前から72時間後まで
            i, j = int((t - rule["hot_back_min"] * MIN) // MIN) - t0, int((t + rule["hot_keep_h"] * HOUR) // MIN) - t0
            acc[max(i, 0):max(min(j, n), 0)] = True
        S.acc = acc & R.seen(t0, n)
        out.append(S.prepare(R.by.get(coin, []), rule))
    return out


def group_of(S):
    return next(g for g, ks in GROUPS.items() if S.kind in ks)


def px_check(sers, R):
    """点検: 約定に使った足の値段が、同じ頃の板の真ん中とどれだけずれていたか（bp）。"""
    d = []
    for S in sers:
        for t, _, _, mid in R.book.get(S.coin, []):
            i = int(t // MIN) - S.t0
            if mid and 0 <= i < S.n and S.nx[i] <= i + 1 and S.nx[i] < S.n:
                d.append((S.o[S.nx[i]] / mid - 1) * 1e4)
    d = np.array(d)
    return dict(n=len(d), med=round(float(np.median(np.abs(d))), 2), mean=round(float(np.mean(np.clip(d, -500, 500))), 2)) if len(d) else dict(n=0, med=None, mean=None)


# ---------------------------------------------------------------- 画面に渡す形
def rnd(x, k=2):
    return None if x is None or x != x or abs(x) == float("inf") else round(float(x), k)


def clean(o):
    """NaN を null に、numpy の数を普通の数に。"""
    if isinstance(o, dict):
        return {str(k): clean(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [clean(v) for v in o]
    if isinstance(o, (bool, np.bool_)):
        return bool(o)
    if isinstance(o, (float, np.floating)):
        return rnd(o, 4)
    if isinstance(o, np.integer):
        return int(o)
    return o


def kid(k):
    return f"{k[0]}-{k[1]:g}-{k[2]}"


def trade_row(t):
    return [t["t_in"] // MIN, t["t_out"] // MIN, t["label"], t["side"], rnd(t["gross"], 1), rnd(t["cost"], 1), rnd(t["net"], 1), t["why"], rnd(t["wind"], 2)]


def forms(results, days=None, last=40):
    """形ごと: 成績・累積の材料・最近の売買。"""
    out = []
    for k, rows in results.items():
        r = rows if days is None else [x for x in rows if judge.day_of(x["t_sig"]) in days]
        q = judge.table({k: r})[0]
        by_out = sorted(r, key=lambda x: x["t_out"])
        out.append(dict(id=kid(k), fam=k[0], w=k[1], h=k[2], name=engine.name(k), n=q["n"], coins=q["coins"], gross=rnd(q["gross"], 1), cost=rnd(q["cost"], 1),
                        net=rnd(q["net"], 1), win=rnd(q["win"], 3), p=rnd(judge.boot_pos(r, n=2000), 3),
                        curve=[[x["t_out"] // MIN, rnd(x["net"], 1)] for x in by_out], last=[trade_row(x) for x in by_out[-last:]]))
    return out


def path_rows(sers, rule, step=5):
    """風が吹いた後・止んだ後の値動き（平均）。強さで3つに分ける。"""
    out = {}
    for at in ("start", "end"):
        res = []
        for (lo, hi), a in engine.paths(sers, rule["w_in"], rule, at=at).items():
            y = se = None
            if len(a):
                y = [rnd(v, 2) for v in np.mean(np.clip(a, -1000, 1000), 0)[::step]]
                se = [rnd(v, 2) for v in (np.std(np.clip(a, -1000, 1000), 0) / max(len(a), 1) ** 0.5)[::step]]
            res.append(dict(lo=lo, hi=None if hi == np.inf else hi, n=len(a), y=y, se=se))
        out[at] = res
    return out


def verdict_json(r, days, look=None):
    key = r["key"]
    return clean(dict(look=look, verdict=r["verdict"], why=r["why"], form=kid(key) if key else None, name=engine.name(key) if key else None,
                      M=r["M"], S=r["S"], x=r["x"], num=judge.numbers(r["x"]) if r["x"] else None,
                      train=[store.day_str(d * DAY_MS) for d in days[0]], test=[store.day_str(d * DAY_MS) for d in days[1]]))


def split(valid):
    h = len(valid) // 2
    return valid[:h], valid[h:]


def analyze(R, C, cfg, until_ms, valid):
    """until_ms までの記録だけで、4つの組（市場2×型2）の成績と判定を作る。"""
    rule, cost = cfg["rule"], cfg["cost"]
    sers = build(R, C, cfg, until_ms)
    idx = engine.market_index(sers)
    days = split(valid)
    out = {}
    for g in GROUPS:
        ss = [S for S in sers if group_of(S) == g and S.acc.any()]
        for fam in ("follow", "fade"):
            keys = engine.combos(rule, fam)
            res, skip = engine.run_all(ss, rule, cost, keys=keys)
            for k in keys:
                engine.add_market(res[k], idx)
            out[f"{g}-{fam}"] = dict(group=g, fam=fam, sers=ss, results=res, skip=skip, ev=judge.evaluate(ss, rule, cost, days[0], days[1], fam, idx, res))
    return out, sers, days


# ---------------------------------------------------------------- 正式な判定の台帳
def ledger_path(root):
    return os.path.join(root, "results", "decisions.json")


def read_ledger(root):
    return store.read_json(ledger_path(root)) or dict(v=1, groups={})


def final_of(looks, all_looks):
    """判定が決まっていれば、その回。INSUFFICIENT 以外が最初に出た回か、最後の回。"""
    for q in looks:
        if q["verdict"] != "INSUFFICIENT" or q["look"] == all_looks[-1]:
            return q
    return None


def finished(root, cfg):
    g = read_ledger(root)["groups"]
    return all(final_of(g.get(f"{a}-{b}", []), cfg["rule"]["looks"]) for a in GROUPS for b in ("follow", "fade"))


def official(root, recs, C, cfg, days, meta, now, log):
    """正式な判定（有効日 6・10・14・21・28 日目）。一度書いた判定は書き換えない。
    足がそろっていない時は、次の回に延ばす（欠けたまま正式な判定をしないため）。"""
    rule, L = cfg["rule"], read_ledger(root)
    valid = [d["day"] for d in days if d["ok"]]
    names = [f"{g}-{f}" for g in GROUPS for f in ("follow", "fade")]
    changed = False
    for look in rule["looks"]:
        if len(valid) < look:
            break
        todo = [n for n in names if not final_of(L["groups"].get(n, []), rule["looks"]) and all(q["look"] != look for q in L["groups"].get(n, []))]
        if not todo:
            continue
        v = valid[:look]
        until = (v[-1] + 1) * DAY_MS + cfg["settle"]["settle_h"] * HOUR      # この時刻より後の記録は、この判定には使わない
        if not C.reaches(until) or (C.fail and now < until + 48 * HOUR):
            log(f"有効日 {look}日目の正式な判定は、足がそろってから行います")
            break
        log(f"正式な判定: 有効日 {look}日目")
        R = Record([r for r in recs if r["t"] <= until], rule)
        load_bench(root, R, until)
        res, _, dd = analyze(R, C, cfg, until, v)
        for n in todo:
            q = verdict_json(res[n]["ev"], dd, look)
            q.update(meta, t=until)
            L["groups"].setdefault(n, []).append(q)
            log(f"  {GROUP_JA[res[n]['group']]}・{engine.FAM_JA[res[n]['fam']]}: {q['verdict']}")
            changed = True
    if changed:
        store.write_json(ledger_path(root), L, indent=1)
    return L


def keep(root, cfg, client, log=print):
    """全部の判定が決まった後に1回だけ、判定の日の足を、その日が終わってから保存する。戻り値は保存した銘柄の数。
    ふだんは次のまとめが保存するが、全部決まるとまとめが止まるので、判定に使った「その日の朝の分」が残らない。
    残っていないと、後から計算し直した時に、同じ答えにならない。判定の台帳・記録・画面の数字には触らない。"""
    looks, last = cfg["rule"]["looks"], store.read_json(os.path.join(root, "site", "latest.json"))
    d = judge.day_of(max(final_of(q, looks)["t"] for q in read_ledger(root)["groups"].values()))
    C, end = Candles(root, log), (d + 1) * DAY_MS + 5 * MIN
    if not last or client.ms() < end or all(d in ds for ds in C.idx.values() if d - 1 in ds):
        return 0
    R = Record([r for r in store.read_raw(root, log)[0] if r["t"] <= last["t1"]], cfg["rule"])
    off = {c: ts[-1] + cfg["settle"]["after_h"] * HOUR for c, ts in R.hot.items()}      # 風が止んで、足を読むのをやめた時刻
    want = [c for c, ds in C.idx.items() if d - 1 in ds and d not in ds and not d * DAY_MS <= off.get(c, 0) < last["t"]]    # その朝のうちにやめた銘柄は、判定に使っていない
    C.fetch(client, want, end, 25)
    return sum(d in C.idx[c] for c in want)


# ---------------------------------------------------------------- 本体
def bench(mk, cfg):
    out = []
    for kind, k in cfg["settle"]["bench"].items():
        g = sorted((c for c in mk.coins.values() if c.kind == kind and not c.delisted and c.base >= cfg["rule"]["min_base"] and c.mid > 0
                    and c.label.split("/")[0] not in market.STABLES), key=lambda c: -c.day_ntl)
        out += g[:k]
    return out


TRADE_COLS = ["市場", "銘柄", "形", "向き", "合図", "入り", "出", "入りの値段", "出の値段", "費用の前bp", "費用bp", "純益bp", "市場の動きを引いたbp", "出た理由", "風"]


def trades_csv(root, res, until_day):
    """終わった日までの影の売買を全部。"""
    f = lambda ms: time.strftime("%Y-%m-%d %H:%M", time.gmtime(ms / 1000))
    rows = []
    for q in res.values():
        for k, rs in q["results"].items():
            for t in rs:
                if t["t_out"] < until_day * DAY_MS:
                    rows.append([GROUP_JA[q["group"]], t["label"], engine.name(k), "買い" if t["side"] > 0 else "売り", f(t["t_sig"]), f(t["t_in"]), f(t["t_out"]),
                                 f"{t['p_in']:.10g}", f"{t['p_out']:.10g}", f"{t['gross']:.1f}", f"{t['cost']:.1f}", f"{t['net']:.1f}", f"{t['adj']:.1f}", t["why"], f"{t['wind']:.2f}"])
    rows.sort(key=lambda r: (r[4], r[1], r[2]))
    p = os.path.join(root, "results", "trades.csv")
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8-sig", newline="") as h:
        h.write(",".join(TRADE_COLS) + "\n" + "".join(",".join(r) + "\n" for r in rows))
    return len(rows)


def health(R, sers, cfg, C):
    rule = cfg["rule"]
    tw = [x for x in R.tw.values() if not x.dud]
    big = [x for x in tw if x.r24 >= rule["hot_r24"] and x.per_min(x.px) >= x.r24 * rule["min_base"]]
    past, early = twaps.cancel_stats(x for x in tw if x.status != "lost" and x.t_sched <= R.t1)       # 予定の時刻が来た物だけ（まだの物は、途中で止まった物しか終わらない）
    gaps = np.diff(R.times) / MIN if len(R.times) > 1 else np.array([0.0])
    return dict(n=R.n, gap_med=rnd(np.median(gaps), 1), gap_max=rnd(np.max(gaps), 1), n_gap=int(np.sum(gaps > rule["gap_min"])), fail=R.fail, n429=R.n429, fresh=R.fresh,
                tw=len(tw), dud=len(R.tw) - len(tw), big=len(big), lost=sum(x.status == "lost" for x in tw), lost_big=sum(x.status == "lost" for x in big),
                ended=past, early=early, hot=len(R.hot), coins=len(sers), candle_fail=C.fail, px=px_check(sers, R))


def run(root, cfg, client=None, meta=None, log=print, now_ms=None):
    """client が None なら、保存してある足だけで計算し直す。戻り値は画面に渡す形。"""
    rule = cfg["rule"]
    now = int(now_ms or (client.ms() if client else time.time() * 1000))
    recs, bad = store.read_raw(root, log)
    if not recs:
        log("まだ記録がありません。")
        return None
    R = Record(recs, rule)
    if not client:
        now = R.t1
    meta = dict(ver=VERSION, rule_id=config.rule_id(cfg), **(meta or {}))
    C = Candles(root, log)
    if client:
        want = [c for c, ts in R.hot.items() if ts[-1] + cfg["settle"]["after_h"] * HOUR >= now]
        try:
            mk = market.load(client, cfg)
            for x in bench(mk, cfg):
                R.coins.setdefault(x.name, dict(kind=x.kind, label=x.label, fee=x.taker_bp, vol=x.day_ntl, mid=x.mid))
                want.append(x.name)
        except NetError as e:
            log(f"銘柄の一覧が読めません（{e}）。風の吹いた銘柄だけ読みます")
        want = list(dict.fromkeys(want))
        log(f"1分足を読みます（{len(want)}銘柄）")
        C.fetch(client, want, now, cfg["settle"]["back_h"] + 2)
        remember_bench(root, R, want, now)
    load_bench(root, R, now)
    days = R.days(rule, cfg["settle"]["settle_h"])
    valid = [d["day"] for d in days if d["ok"]]
    L = official(root, recs, C, cfg, days, meta, now, log)
    res, sers, dd = analyze(R, C, cfg, now, valid)
    out = dict(v=1, t=now, t0=R.t0, t1=R.t1, **meta, changed=config.diffs(cfg), looks=rule["looks"], valid=len(valid),
               days=[dict(d=store.day_str(d["day"] * DAY_MS), h=d["h"], n=d["n"], done=d["done"], ok=d["ok"]) for d in days], notional=cfg["cost"]["notional_usd"],
               groups={}, paths={}, path_step=5, path_before=30, health=dict(health(R, sers, cfg, C), bad=bad), done=False)
    vs = set(valid)
    for name, q in res.items():
        looks = L["groups"].get(name, [])
        f = forms(q["results"])
        cost = [t["cost"] for rows in q["results"].values() for t in rows]
        out["groups"][name] = dict(group=q["group"], fam=q["fam"], title=f"{GROUP_JA[q['group']]}・{engine.FAM_JA[q['fam']]}", final=final_of(looks, rule["looks"]), looks=looks,
                                   now=verdict_json(q["ev"], dd), forms=f, n_coins=len(q["sers"]), cost=rnd(np.mean(cost) if cost else None, 1),
                                   n_valid=sum(judge.day_of(t["t_sig"]) in vs for rows in q["results"].values() for t in rows),
                                   skip=dict(sum((c for c in q["skip"].values()), collections.Counter())))
    for g in GROUPS:
        out["paths"][g] = path_rows([S for S in sers if group_of(S) == g and S.acc.any()], rule)
    out["done"] = finished(root, cfg)
    store.write_json(os.path.join(root, "site", "latest.json"), out)
    n = trades_csv(root, res, judge.day_of(R.t1))
    with open(os.path.join(root, "README.md"), "w", encoding="utf-8") as h:
        h.write(readme(out, n))
    return out


def bench_path(root):
    return os.path.join(root, "candles", "coins.json")


def remember_bench(root, R, want, now):
    """足を取り始めた銘柄の、種類・手数料・取り始めた時刻。風が吹いていない銘柄（市場全体の動き用）のためのもの。"""
    old = store.read_json(bench_path(root), {}) or {}
    new = dict(old)
    for c in want:
        i = R.coins.get(c)
        if i and c not in new:
            new[c] = dict(kind=i["kind"], label=i["label"], fee=round(i["fee"], 4), since=now)
    if new != old:
        store.write_json(bench_path(root), dict(sorted(new.items())), indent=0)


def load_bench(root, R, until):
    """until までに取り始めていた銘柄だけを使う（後から計算し直しても、同じ答えになるように）。"""
    for c, i in (store.read_json(bench_path(root), {}) or {}).items():
        if i["since"] <= until:
            R.coins.setdefault(c, i)


# ---------------------------------------------------------------- 文字の要約
VERDICT_JA = {"GO_SMALL": "合格（少額で試す価値あり）", "MARGINAL": "ぎりぎり（$100 までなら試す価値あり）", "GO_TEST": "$100 だけなら試す価値あり", "INSUFFICIENT": "回数が足りないまま終わり", "NO_GO": "不合格（やらない）"}


def readme(o, n_trades):
    f = lambda ms: time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(ms / 1000))
    h = o["health"]
    s = ["# 追い風（Oikaze）の記録", "", "この枝（data）は、GitHub Actions が自動で書いています。手で直さないでください。注文は出していません（影の売買）。", "",
         f"- 最後のまとめ: {f(o['t'])}（コード {str(o.get('sha', ''))[:7]}・決まりの指紋 {o['rule_id']}）",
         f"- 記録: {f(o['t0'])} 〜 {f(o['t1'])}・{h['n']}回・間隔の中央値 {h['gap_med']}分・{'60分を超えて空いた ' + str(h['n_gap']) + '回'}",
         f"- 有効な日（18時間以上見ていた日）: {o['valid']}日 ／ 正式な判定は {'・'.join(map(str, o['looks']))} 日目",
         f"- 見た TWAP {h['tw']}本（うち大きいもの {h['big']}本・見失った大きいもの {h['lost_big']}本）・風の吹いた銘柄 {h['hot']}"]
    if o["changed"]:
        s += ["", "**事前登録と違う数字で計算しています:** " + " ／ ".join(o["changed"])]
    s += ["", "## 判定", "", "| 市場・型 | 正式な判定 | 途中経過: 選んだ形 | 後半の回数 | 純益（bp/回） | プラスの確率 |", "|---|---|---|---|---|---|"]
    for g in o["groups"].values():
        fin, w = g["final"], g["now"]
        x = w["x"] or {}
        num = lambda v, t: "—" if v is None else t.format(v)
        s.append(f"| {g['title']} | {VERDICT_JA[fin['verdict']] + '（' + str(fin['look']) + '日目）' if fin else 'まだ'} | {w['name'] or w['why'] or '—'} | {x.get('n', 0)} | {num(x.get('net'), '{:+.1f}')} | {num(None if x.get('p') is None else x['p'] * 100, '{:.0f}%')} |")
    s += ["", "## 形ごとの成績（全期間・途中経過）", "", "| 市場・型 | 形 | 回数 | 費用の前 | 費用 | 純益（bp/回） |", "|---|---|---|---|---|---|"]
    for g in o["groups"].values():
        for q in g["forms"]:
            if q["n"]:
                s.append(f"| {g['title']} | {q['name']} | {q['n']} | {q['gross']:+.1f} | {q['cost']:.1f} | {q['net']:+.1f} |")
    s += ["", "## ファイル", "", "- `raw/日/時刻.json` … 15分おきの記録（追記だけ。人のアドレスは入っていない）", "- `candles/日/銘柄.csv.gz` … 終わった日の1分足（売買のあった分だけ）",
          "- `results/decisions.json` … 正式な判定の台帳（一度書いた判定は書き換えない）", f"- `results/trades.csv` … 影の売買（終わった日まで・{n_trades}行）",
          "- `site/latest.json`・`now.json`・`site/preview.json` … 画面が読むもの", ""]
    return "\n".join(s)


def log_lines(o):
    if not o:
        return ["まだ記録がありません。"]
    s = [f"有効な日 {o['valid']}日（正式な判定は {o['looks']} 日目）・見た TWAP {o['health']['tw']}本・風の吹いた銘柄 {o['health']['hot']}"]
    for g in o["groups"].values():
        n = sum(q["n"] for q in g["forms"])
        s.append(f"{g['title']}: {'正式 ' + g['final']['verdict'] if g['final'] else '判定前'}・影の売買（全部の形の合計）{n}件")
    return s

