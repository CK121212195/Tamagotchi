# 初日の「下見」（1回だけ）。いま一覧に出ている人の過去の TWAP と、直近80時間の1分足で、同じ15通りを計算する。
#   判定には使わない: いま一覧に出ている人だけに偏る・期間が短い・板の厚みは「いま」のものしか無い。
import collections
import os

import numpy as np

from . import HOUR, MIN, VERSION, config, engine, market, series, settle, store, twaps
from .net import NetError
from .series import Series
from .twaps import Twap


def run(root, cfg, client, meta=None, log=print):
    rule, pc = cfg["rule"], cfg["preview"]
    log("銘柄の一覧と TWAP の一覧を読みます")
    mk = market.load(client, cfg)
    lst, st = twaps.from_list(client.twap_list(), mk)
    now = client.ms()
    t0 = (now - pc["hours"] * HOUR) // MIN
    n = int(now // MIN - t0)
    ratio = lambda x: x.per_min(mk.coins[x.coin].mid) / mk.coins[x.coin].base if mk.coins[x.coin].base > 0 else 0.0
    best = collections.defaultdict(float)
    for x in lst:
        if x.minutes >= rule["min_minutes"]:
            best[x.user] = max(best[x.user], ratio(x))
    users = sorted((u for u, r in best.items() if u and r >= cfg["collect"]["rec_r24"]), key=lambda u: -best[u])[:pc["max_users"]]
    log(f"履歴を読みます（{len(users)}人。人の番号は残しません）")
    tw, fail, full = [], 0, 0
    for u in users:
        try:
            items = client.twap_history(u)
        except NetError as e:
            fail += 1
            if fail >= 10:
                raise NetError(f"履歴が続けて読めません（{e}）")
            continue
        full += len(items) >= 2000
        for h in twaps.history(items):
            c = mk.coins.get(h.coin)
            if c is None or h.minutes < rule["min_minutes"] or h.state == "wait" or c.mid <= 0 or c.base <= 0:
                continue
            x = Twap(twaps.make_key(h.coin, h.sign, h.sz, h.minutes, h.t_start), h.coin, h.sign, h.sz, h.minutes, h.t_start, h.t_end, h.status, h.stop_px,
                     px=c.mid, exec_sz=h.exec_sz)
            x.r24 = x.per_min(c.mid) / c.base
            if (x.t_end or x.t_sched) >= t0 * MIN and x.r24 >= cfg["collect"]["rec_r24"]:
                tw.append(x)
    tw = [x for x in {x.key: x for x in tw}.values() if not x.dud]
    by = collections.defaultdict(list)
    for x in tw:
        by[x.coin].append(x)
    hot = sorted((c for c, xs in by.items() if mk.coins[c].base >= rule["min_base"] and max(x.r24 for x in xs) >= pc["min_r24"]),
                 key=lambda c: -max(x.r24 for x in by[c]))
    names = hot[:pc["max_coins"]]
    extra = [x.name for x in settle.bench(mk, cfg) if x.name not in names]
    log(f"見つけた TWAP {len(tw)}本・大きい風のあった銘柄 {len(hot)}（うち {len(names)} を調べます）")
    sers, thin = [], []
    for c in names + extra:
        x = mk.coins[c]
        try:
            cd = client.candles(c, t0 * MIN, now)
            w = market.walk_book(client.book(c), cfg["cost"]["notional_usd"])
        except NetError as e:
            log(f"  {c}: 読めません（{e}）")
            continue
        if not cd:
            continue
        ok = w is not None and w[1] is not None and w[2] is not None
        if not ok:
            thin.append(x.label)
        have = np.zeros(n, bool)
        have[max(int(cd[0]["t"]) // MIN - t0, 0):] = True
        rows = [(int(r["t"]) // MIN, *map(float, (r["o"], r["h"], r["l"], r["c"])), float(r["v"]) * (float(r["o"]) + float(r["c"])) / 2) for r in cd]
        hs, can = series.half_spreads([(now, w[1], w[2]) if ok else (now, None, None)], t0, n, cfg["cost"])
        S = Series(c, x.kind, x.label, t0, have, rows, x.taker_bp, hs, can)
        S.acc = np.full(n, c in names)
        sers.append(S.prepare(by[c], rule))
    idx = engine.market_index(sers)
    done, early = twaps.cancel_stats(tw)
    part = [min(x.t_end or now, x.t_sched) - x.t_start for x in tw]
    ran = [(x, p / (x.minutes * MIN)) for x, p in zip(tw, part) if p >= 5 * MIN]
    ghost = sum(x.exec_sz < 0.5 * f * x.sz for x, f in ran)
    out = dict(v=1, t=now, ver=VERSION, rule_id=config.rule_id(cfg), **(meta or {}), hours=pc["hours"], users=len(users) - fail, users_all=len({x.user for x in lst}),
               full=full, tw=len(tw), ended=done, early=early, ran=len(ran), ghost=ghost, coins=len(names), hot=len(hot), thin=thin, list=st, groups={}, paths={}, path_step=5, path_before=30,
               notional=cfg["cost"]["notional_usd"])
    for g in settle.GROUPS:
        ss = [S for S in sers if settle.group_of(S) == g and S.acc.any()]
        for fam in ("follow", "fade"):
            res, skip = engine.run_all(ss, rule, cfg["cost"], keys=engine.combos(rule, fam))
            for rows in res.values():
                engine.add_market(rows, idx)
            cost = [t["cost"] for rows in res.values() for t in rows]
            out["groups"][f"{g}-{fam}"] = dict(group=g, fam=fam, title=f"{settle.GROUP_JA[g]}・{engine.FAM_JA[fam]}", forms=settle.forms(res), n_coins=len(ss),
                                               cost=settle.rnd(np.median(cost) if cost else None, 1), skip=dict(sum((c for c in skip.values()), collections.Counter())))
        out["paths"][g] = settle.path_rows(ss, rule)
    store.write_json(os.path.join(root, "site", "preview.json"), out)
    return out


def log_lines(o):
    s = [f"下見（判定には使わない）: 直近{o['hours']}時間・TWAP {o['tw']}本（予定より前に終わった {o['early']}/{o['ended']}）・銘柄 {o['coins']}"]
    for g in o["groups"].values():
        for q in g["forms"]:
            if q["n"]:
                s.append(f"{g['title']} {q['name']}: {q['n']}回・費用の前 {q['gross']:+.1f}bp・費用 {q['cost']:.1f}bp・純益 {q['net']:+.1f}bp")
    return s
