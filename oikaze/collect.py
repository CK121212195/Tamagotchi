# 15分おきの記録（1回1分ほど）。TWAP の始まり・終わりと板の厚みを、人の番号を除いた形で残す。標準ライブラリだけで動く。
#   人の公開アドレスは、続きを履歴で確かめるために「状態」の中だけで覚えておく（data ブランチには書かない）。
import collections

from . import HOUR, MIN, VERSION, market, store, twaps
from .net import NetError
from .twaps import Twap


def blank():
    return dict(v=1, t_last=0, tw={}, hot={}, rows={})


def load_state(path):
    s = store.read_json(path)
    if not isinstance(s, dict) or s.get("v") != 1:
        return blank()
    return dict(blank(), **s)


def t0_of(q):
    return q["act"] or q["t"]


def sched(q):
    return int(t0_of(q) + q["m"] * MIN)


def waiting(q):
    return bool(q["trig"]) and not q["act"]


def big(q, rule):
    """調べる銘柄になりうる、大きい TWAP か。売買が少なすぎる市場のものは除く（売買代金は日々動くので、基準の半分までは見ておく）。"""
    return q["r"] >= rule["hot_r24"] and q["s"] * q["px"] / q["m"] >= q["r"] * rule["min_base"] / 2


def due(q, t, rule, co):
    """履歴を見に行く急ぎ具合。0 = 今回はいらない。"""
    if q["fin"]:
        return 0
    b = big(q, rule)
    if q["chk"] == 0 or q["miss"] or (q["flag"] and not q["fseen"]) or (not waiting(q) and t >= sched(q)) or (b and waiting(q)):
        return 3 if b else 2
    if t - q["chk"] < (co["big_min"] if b else co["check_min"]) * MIN:
        return 0
    return 2 if b else 1


def run(cfg, client, state, meta=None, log=print):
    """1回ぶん。戻り値 (記録, 画面用の「いま」)。state は中で書き換える。"""
    rule, co = cfg["rule"], cfg["collect"]
    begin = client.ms()
    mk = market.load(client, cfg)
    for p in mk.problems:
        log("  注意: " + p)
    lst, st = twaps.from_list(client.twap_list(), mk)
    t = client.ms()
    tw = state["tw"]
    st.update(short=0, tiny=0, novol=0)
    rec = dict(v=1, t=t, ver=VERSION, fresh=not state["t_last"], list=st, new=[], ok=[], act=[], end=[], lost=[], hot={}, coins={}, book={})
    rec.update(meta or {})
    fresh_keys = set()
    for x in lst:
        q = tw.get(x.key)
        if q:
            q["flag"], q["u"] = x.flag, x.user
            continue
        c = mk.coins[x.coin]
        if x.minutes < rule["min_minutes"]:
            st["short"] += 1
            continue
        if c.base <= 0 or c.mid <= 0:
            st["novol"] += 1
            continue
        r = x.per_min(c.mid) / c.base
        if r < co["rec_r24"]:
            st["tiny"] += 1
            continue
        tw[x.key] = dict(c=x.coin, d=x.sign, s=x.sz, m=x.minutes, t=x.t_start, px=c.mid, r=round(r, 5), stop=x.stop_px, trig=int(x.waiting),
                         act=0, u=x.user, flag=x.flag, fseen=False, chk=0, miss=0, fin=False)
        fresh_keys.add(x.key)
        rec["new"].append(dict(k=x.key, c=x.coin, d=x.sign, s=x.sz, m=x.minutes, t=x.t_start, px=c.mid, r=round(r, 5), stop=x.stop_px, trig=int(x.waiting)))

    n_users, left, fail = verify(cfg, client, state, rec, t, begin, log)

    # 風の吹いている銘柄（旗）と、いまの風
    net, alive = collections.defaultdict(float), collections.defaultdict(list)
    hot = set()
    for k, q in tw.items():
        if waiting(q):
            continue
        on = not q["fin"] and t0_of(q) <= t < sched(q) and (not q["flag"] or q["fseen"])
        if on:
            net[q["c"]] += q["d"] * q["r"]
            alive[q["c"]].append(q)
        if q["r"] >= rule["hot_r24"] and (on or k in fresh_keys):
            hot.add(q["c"])
    hot |= {c for c, r in net.items() if abs(r) >= rule["hot_r24"]}
    for c in sorted(hot):
        if c in mk.coins and mk.coins[c].base >= rule["min_base"]:
            rec["hot"][c] = round(net.get(c, 0.0), 4)
            state["hot"][c] = t
    state["hot"] = {c: h for c, h in state["hot"].items() if t - h <= co["book_keep_h"] * HOUR}

    # 板の厚み（500ドルを食べた時の費用）
    for c in sorted(state["hot"], key=lambda c: -state["hot"][c])[:100]:
        if client.ms() - begin > co["deadline_s"] * 1000:
            break
        try:
            w = market.walk_book(client.book(c), cfg["cost"]["notional_usd"])
        except NetError as e:
            fail += 1
            log(f"  {c}: 板が読めません（{e}）")
            continue
        rec["book"][c] = [client.ms()] + ([None, None, None] if w is None else [w[0]] + [None if v is None else round(v, 3) for v in w[1:]])
    for c in sorted(set(rec["hot"]) | set(rec["book"])):
        x = mk.coins.get(c)
        if x:
            rec["coins"][c] = dict(kind=x.kind, label=x.label, fee=round(x.taker_bp, 4), vol=round(x.day_ntl), mid=x.mid)

    prune(state, t)
    state["t_last"] = t
    rec["net"] = dict(req=client.n_req, fail=client.n_fail, n429=client.budget.n429, users=n_users, left=left, sec=round((client.ms() - begin) / 1000), weight=round(client.budget.total))
    return rec, view(cfg, mk, state, rec, net, alive, t)


def verify(cfg, client, state, rec, t, begin, log):
    """続いているか・いつ終わったかを、人ごとの履歴で確かめる。戻り値 (読んだ人数, 残した人数, 失敗)。"""
    rule, co, tw = cfg["rule"], cfg["collect"], state["tw"]
    by = collections.defaultdict(list)
    for k, q in tw.items():
        if not q["fin"] and q["u"]:
            by[q["u"]].append(k)
    todo = []
    for u, ks in by.items():
        p = max(due(tw[k], t, rule, co) for k in ks)
        if p:
            todo.append((-p, min(tw[k]["chk"] for k in ks) if p < 3 else -max(tw[k]["r"] for k in ks), u))
    used = n = left = fail = 0
    for _, _, u in sorted(todo):
        est = 20 + state["rows"].get(u, 200) / 20
        if used + est > co["hist_weight"] or n >= co["max_users"] or client.ms() - begin > co["deadline_s"] * 1000 or fail >= 3:
            left += 1
            continue
        try:
            items = client.twap_history(u)
        except NetError as e:
            fail += 1
            log(f"  履歴が読めない人がいます（{e}）")
            continue
        n += 1
        used += 20 + len(items) // 20
        state["rows"][u] = len(items)
        hist = twaps.history(items)
        for k in by[u]:
            q = tw[k]
            q["chk"] = t
            h = twaps.find(Twap(k, q["c"], q["d"], q["s"], q["m"], q["t"]), hist)
            if h is None:
                q["miss"] += 1
                if q["miss"] >= co["miss_max"]:                 # 続きを確かめられない。集計の側で「見失った」として扱う
                    q["fin"] = True
                    rec["lost"].append(k)
                continue
            q["miss"], q["fseen"] = 0, q["flag"]
            if h.trig and h.t_act and not q["act"]:             # 値段の条件つきが、動き出した
                q["trig"], q["act"] = 1, h.t_act
                rec["act"].append([k, h.t_act])
            if h.t_end:
                q["fin"] = True
                rec["end"].append([k, h.status, h.t_end, h.part])
            elif h.state == "live":
                if t > sched(q) + 30 * MIN:                     # 予定を過ぎても終わりの記録が無い: 予定どおり終わったとみなす
                    q["fin"] = True
                    rec["end"].append([k, "over", sched(q), h.part])
                else:
                    rec["ok"].append(k)
    return n, left, fail


def prune(state, t):
    """もう要らないものを忘れる（終わった人の公開アドレスも、ここで消える）。"""
    keep = {}
    for k, q in state["tw"].items():
        if waiting(q):
            limit = q["t"] + 8 * 24 * HOUR
        elif q["fin"]:                                          # 一覧に残っている間は、また「新しい」と数えないように覚えておく
            limit = min(q["t"] + q["m"] * MIN, q["t"] + 24 * HOUR) + HOUR
        else:
            limit = sched(q) + 12 * HOUR
        if t <= limit:
            if q["fin"]:
                q["u"] = ""
            keep[k] = q
    state["tw"] = keep
    users = {q["u"] for q in keep.values()}
    state["rows"] = {u: n for u, n in state["rows"].items() if u in users}


def view(cfg, mk, state, rec, net, alive, t):
    """画面の「いまの風」。24時間の平均の売買代金に対する割合で並べる。"""
    rule, winds, large = cfg["rule"], [], []
    for c, r in net.items():
        x = mk.coins.get(c)
        if x is None or abs(r) < 0.02 or x.base < rule["min_base"]:
            continue
        side = 1 if r > 0 else -1
        same = [q for q in alive[c] if q["d"] == side]
        top = max(same, key=lambda q: q["r"])
        b = rec["book"].get(c)
        winds.append(dict(c=c, label=x.label, kind=x.kind, r=round(r, 4), usd=round(r * x.base), n=len(alive[c]), end=sched(top), vol=round(x.day_ntl),
                          hs=round((b[2] + b[3]) / 2, 2) if b and b[2] is not None and b[3] is not None else None))
    winds.sort(key=lambda w: -abs(w["r"]))
    for k, q in state["tw"].items():
        x = mk.coins.get(q["c"])
        if q["r"] >= rule["hot_r24"] and t - t0_of(q) <= 24 * HOUR and x is not None and x.base >= rule["min_base"]:
            s = "条件待ち" if waiting(q) else "動いている" if not q["fin"] and t < sched(q) else "終わった"
            large.append(dict(c=q["c"], label=x.label, kind=x.kind, d=q["d"], r=q["r"], m=q["m"], t=t0_of(q), s=s))
    large.sort(key=lambda b: -b["t"])
    return dict(v=1, t=t, n_list=rec["list"]["n"], n_track=sum(not q["fin"] for q in state["tw"].values()), winds=winds[:30], big=large[:40],
                run=rec.get("run", ""), net=rec["net"])


def lines(rec):
    s, n = rec["list"], rec["net"]
    return [f"一覧 {s['n']}件（新しく記録 {len(rec['new'])}・30分未満 {s['short']}・小さすぎ {s['tiny']}・売買なし {s['novol']}・対象外 {s['unknown']}・受付なし等 {s['bad']}）",
            f"確かめた: 続いている {len(rec['ok'])}・終わった {len(rec['end'])}・見失った {len(rec['lost'])}（履歴を読んだ人 {n['users']}・次に回した人 {n['left']}）",
            f"風の吹いている銘柄 {len(rec['hot'])}・板を見た銘柄 {len(rec['book'])}",
            f"通信 {n['req']}回・失敗 {n['fail']}・429 {n['n429']}・重み {n['weight']}・{n['sec']}秒"]
