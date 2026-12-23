# 売買の再現。1つの風のかたまりにつき1回だけ。判断から delay 分後に注文し、その後で最初に実際に売買された値段で約定。
import collections

import numpy as np

from . import MIN
from .series import episodes

FAM_JA = {"follow": "追い風", "fade": "吹き返し"}


def combos(rule, fam=None):
    out = [("follow", w, h) for w in rule["w_in"] for h in rule["follow_hold"]]
    out += [("fade", w, h) for w in rule["w_in"] for h in rule["fade_hold"]]
    return [k for k in out if fam in (None, k[0])]


def name(k):
    fam, w, h = k
    return f"{FAM_JA[fam]} 風{w:g}・{h}分"


def one_trade(S, j, x, side, rule, cost):
    """分 j の始まりに入る注文、分 x の始まりに出る注文を出す。
    戻り値は dict、入れなかった・見届けられなかった時は理由の文字列。"""
    if j < 0 or x <= j:
        return "範囲外"
    if x >= S.n:
        return "まだ途中"
    a = int(S.nx[j])
    if a >= x:                                          # 出る時刻まで1回も売買が無い（または足を取っていない）
        return "売買なし" if S.have[j:x].all() else "足の欠け"
    if not np.isfinite(S.hs[a]) or not S.can[a]:
        return "板が薄い"
    if not S.have[a:x].all():
        return "足の欠け"
    pin = float(S.o[a])
    sl = pin * (1 - side * rule["sl"])
    seg = S.lo[a:x] if side > 0 else S.hi[a:x]
    hit = np.flatnonzero(seg <= sl if side > 0 else seg >= sl)
    if len(hit):
        e = a + int(hit[0])
        px = float(min(S.o[e], sl) if side > 0 else max(S.o[e], sl))        # 飛んで始まったら、その値段
        return dict(i_in=a, i_out=e, p_in=pin, p_out=px, why="損切り", slip=cost["sl_slip_bp"], mae=-rule["sl"] * 1e4)
    e = int(S.nx[x])
    if e >= S.n:
        return "まだ途中" if S.have[x:].all() else "足の欠け"
    worst = float(np.min(seg) / pin - 1 if side > 0 else 1 - np.max(seg) / pin) * 1e4
    return dict(i_in=a, i_out=e, p_in=pin, p_out=float(S.o[e]), why="", slip=0.0, mae=min(worst, 0.0))


def make(S, j, x, side, rule, cost, extra=None):
    r = one_trade(S, j, x, side, rule, cost)
    if isinstance(r, str):
        return r
    a, e = r["i_in"], r["i_out"]
    h_in = S.hs[a] * 1e4
    h_out = S.hs[e] * 1e4 if np.isfinite(S.hs[e]) else h_in
    fee = 2 * S.fee_bp
    spread = h_in + h_out + cost["trade_px_hs"] * h_in
    c = fee + spread + 2 * cost["extra_slip_bp"] + r["slip"]
    gross = side * (r["p_out"] / r["p_in"] - 1) * 1e4
    d = dict(coin=S.coin, label=S.label, kind=S.kind, side=side, i_in=a, i_out=e, t_in=(S.t0 + a) * MIN, t_out=(S.t0 + e) * MIN,
             p_in=r["p_in"], p_out=r["p_out"], gross=gross, fee=fee, spread=spread, cost=c, net=gross - c, why=r["why"], mae=r["mae"], mins=e - a, plan=x - j)
    if extra:
        d.update(extra)
    return d


def simulate(S, key, rule, cost, delay=None):
    """1銘柄・1つの形。戻り値 (売買の並び, 使えなかった合図の理由ごとの数)。"""
    fam, w_in, hold = key
    delay = rule["delay"] if delay is None else delay
    w = S.w_follow if fam == "follow" else S.w_fade
    out, skip, busy = [], collections.Counter(), -1
    for i0, i1, sg, w0 in episodes(w, w_in, rule["out_ratio"]):
        if fam == "follow":
            sig, side = i0, sg
            dec = min(i1, i0 + hold)
            why = "風が弱まった" if i1 < i0 + hold else "時間"
            if not S.acc[sig]:
                continue
            if dec >= S.n:
                skip["まだ途中"] += 1
                continue
        else:
            if i1 >= S.n or i1 - i0 < rule["fade_min_len"] or not S.acc[i1]:
                continue
            sig, side, dec, why = i1, -sg, i1 + hold, "時間"
        j, x = sig + delay, dec + delay
        x = max(x, j + 1)
        if j <= busy:
            skip["持っている間"] += 1
            continue
        t = make(S, j, x, side, rule, cost, dict(fam=fam, w_in=w_in, hold=hold, i_sig=sig, t_sig=(S.t0 + sig) * MIN, wind=abs(w0),
                                                 V=float(S.V[sig]) if np.isfinite(S.V[sig]) else 0.0, ep_len=i1 - i0))
        if isinstance(t, str):
            skip[t] += 1
            continue
        t["why"] = t["why"] or why
        busy = t["i_out"]
        out.append(t)
    return out, skip


def run_all(sers, rule, cost, delay=None, keys=None):
    res, skip = {}, {}
    for k in keys or combos(rule):
        rows, c = [], collections.Counter()
        for S in sers:
            a, b = simulate(S, k, rule, cost, delay)
            rows += a
            c.update(b)
        rows.sort(key=lambda r: (r["t_in"], r["coin"]))
        res[k], skip[k] = rows, c
    return res, skip


def market_index(sers):
    """同じ種類の銘柄の、1分ごとの値動き（対数）の平均をつないだもの。市場全体の動きを引くために使う。"""
    out = {}
    for kind in sorted({S.kind for S in sers}):
        g = [S for S in sers if S.kind == kind and S.n > 1]
        if not g:
            continue
        a = min(S.t0 for S in g)
        b = max(S.t0 + S.n for S in g)
        s, k = np.zeros(b - a), np.zeros(b - a)
        for S in g:
            with np.errstate(divide="ignore", invalid="ignore"):
                r = np.diff(np.log(S.c))
            ok = np.isfinite(r)
            i = S.t0 - a + 1                                            # 差 r[q] は、分 q+1 の間の動き
            s[i:i + S.n - 1] += np.clip(np.where(ok, r, 0.0), -0.05, 0.05)      # 1銘柄の飛びで全体を動かさない
            k[i:i + S.n - 1] += ok
        # cum[m] = 分 m の始まりまでの動き
        out[kind] = (a, np.concatenate([[0.0], np.cumsum(np.where(k > 0, s / np.maximum(k, 1), 0.0))]), len(g))
    return out


def add_market(rows, idx, min_coins=3):
    """adj = 純益 − 同じ向きに市場全体を持っていた時の損益。銘柄が少なすぎる種類は、そのまま。"""
    for r in rows:
        m = idx.get(r["kind"])
        r["mkt"] = 0.0
        if m and m[2] >= min_coins:
            a, cum, _ = m
            i, j = (max(min(int(r[q] // MIN) - a, len(cum) - 1), 0) for q in ("t_in", "t_out"))
            r["mkt"] = float(r["side"] * (np.exp(cum[j] - cum[i]) - 1) * 1e4)
        r["adj"] = r["net"] - r["mkt"]
    return rows


def placebo(sers, rows, rule, cost, m=200, seed=7):
    """なんでもない時: 同じ銘柄・同じ向き・同じ長さで、風の無い時刻に入ったら。戻り値は (回数, m) の純益の表。"""
    rng = np.random.default_rng(seed)
    by = {S.coin: S for S in sers}
    calm = {}
    out = np.full((len(rows), m), np.nan)
    for a, r in enumerate(rows):
        S = by.get(r["coin"])
        if S is None:
            continue
        if S.coin not in calm:
            w = np.maximum(np.abs(np.nan_to_num(S.w_follow, nan=0.0)), np.abs(np.nan_to_num(S.w_fade, nan=0.0)))
            calm[S.coin] = np.flatnonzero((w < 0.1) & (np.nan_to_num(S.V, nan=0.0) >= rule["min_base"]) & (S.nx < S.n))
        c = calm[S.coin]
        c = c[c + r["plan"] < S.n]
        if len(c) < 30:
            continue
        for b, j in enumerate(rng.choice(c, m)):
            t = make(S, int(j), int(j + r["plan"]), r["side"], rule, cost)
            if not isinstance(t, str):
                out[a, b] = t["net"]
    return out


def paths(sers, w_edges, rule, before=30, after=240, at="start"):
    """風のかたまりの始まり（終わり）の前後の値動き（bp）。風の向きをプラスにそろえ、強さで分ける。"""
    lab = [(w_edges[i], w_edges[i + 1] if i + 1 < len(w_edges) else np.inf) for i in range(len(w_edges))]
    acc = {b: [] for b in lab}
    for S in sers:
        w = S.w_follow if at == "start" else S.w_fade
        for i0, i1, sg, w0 in episodes(w, w_edges[0], rule["out_ratio"]):
            if at == "end":
                if i1 >= S.n or i1 - i0 < rule["fade_min_len"]:
                    continue
                strength, z = float(np.nanmax(np.abs(w[i0:i1]))), i1
            else:
                strength, z = abs(w0), i0
            if not S.acc[z] or z - before - 1 < 0 or z + after > S.n:
                continue
            p = S.c[z - before - 1:z + after]                           # p[k] = 分 z-before+k の始まりに知っている値段
            if not np.isfinite(p).all():
                continue
            for b in lab:
                if b[0] <= strength < b[1]:
                    acc[b].append(sg * (p / p[before] - 1) * 1e4)
    return {b: np.array(v) for b, v in acc.items()}
