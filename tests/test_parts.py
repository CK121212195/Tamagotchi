# 部品の試験: 手で計算した答え・別の書き方で計算した答えと比べる。
import urllib.error

import numpy as np
import pytest

from oikaze import config, engine, market, net, series, twaps
from oikaze.series import DAY, MIN, Series
from oikaze.twaps import Twap

import fakeworld

T0 = 20000 * DAY


def cfg():
    return config.default()


def near(a, b, tol=1e-9):
    assert abs(a - b) <= tol, f"{a} と {b} が違う"


# ---------------------------------------------------------------- 銘柄と板
def test_fee_and_book():
    near(market.hip3_fee_bp(4.5, 0.5, True), 0.675)
    near(market.hip3_fee_bp(4.5, 1.0, False), 9.0)
    near(market.hip3_fee_bp(4.5, 2.0, False), 18.0)
    b = {"levels": [[{"px": "99", "sz": "1"}, {"px": "98", "sz": "10"}], [{"px": "101", "sz": "1"}, {"px": "102", "sz": "10"}]]}
    mid, buy, sell = market.walk_book(b, 203.0)
    near(mid, 100)
    near(buy, (203 / 2 / 100 - 1) * 1e4)                         # 101ドルで1枚、残り102ドルで1枚
    near(sell, (1 - 203 / (1 + 104 / 98) / 100) * 1e4)
    assert market.walk_book(b, 1e6) == (100, None, None)
    assert market.walk_book({"levels": [[], []]}, 10) is None


def test_market_load():
    w = fakeworld.World(T0 * MIN)
    m = market.load(net.Client(cfg(), w.now, w.sleep, fetch=w.fetch), cfg())
    assert m.by_aid[0].name == "BTC" and m.by_aid[110001].name == "xyz:MU" and m.by_aid[10107].name == "@107" and m.by_aid[10107].label == "HYPE/USDC"
    near(m.coins["xyz:MU"].taker_bp, 0.9)
    near(m.coins["xyz:NV"].taker_bp, 9.0)
    near(m.coins["@107"].taker_bp, 7.0)
    near(m.coins["AAA"].base, 1000.0)
    w.down = lambda ms, what: what == "spotMetaAndAssetCtxs"
    m = market.load(net.Client(cfg(), w.now, w.sleep, fetch=w.fetch), cfg())
    assert "BTC" in m.coins and "@107" not in m.coins and len(m.problems) == 1


# ---------------------------------------------------------------- TWAP の読み取り
def test_twap_list():
    m = market.Market()
    m.add(market.Coin("BTC", 0, "perp", mid=5.0))
    e = {"time": 1000000000000, "user": "0xAB", "action": {"twap": {"a": 0, "b": False, "s": "2", "r": True, "m": 30, "t": False}, "details": {"t": {"p": "5", "a": True}, "s": "7.5"}},
         "hash": "h1", "error": None, "ended": "error"}
    ls, st = twaps.from_list([e, dict(e, action={"twap": {"a": 999, "b": True, "s": "1", "m": 5}}), {"x": 1}, dict(e, error="だめ")], m)
    assert (len(ls), st["unknown"], st["bad"], st["n"]) == (1, 1, 2, 4)
    x = ls[0]
    assert (x.sign, x.sz, x.minutes, x.flag, x.stop_px, x.waiting, x.user, x.px) == (-1, 2, 30, True, 7.5, True, "0xab", 5.0)
    assert "ab" not in x.key or len(x.key) == 12


def test_twap_history():
    st = {"coin": "BTC", "user": "0xab", "side": "A", "sz": "2", "executedSz": "1", "minutes": 30, "timestamp": 1000000000123, "stopPx": None, "trigger": None, "reduceOnly": False}
    row = lambda t, s, i, **k: {"time": t, "state": dict(st, **k), "status": {"status": s}, "twapId": i}
    h = twaps.history([row(1000000900, "terminated", 1), row(1000000000, "activated", 1, executedSz="0"),
                       row(1000000000, "waitingForTrigger", 2, trigger={"px": "1", "above": True}), {"bad": 1},
                       {"time": 1000000000, "state": dict(st, sz="3"), "status": {"status": "activated"}},
                       row(1000005000, "activated", 3, sz="4", trigger={"px": "1", "above": True}), row(1000000000, "waitingForTrigger", 3, sz="4", trigger={"px": "1", "above": True})])
    a, b, c, d = h
    assert (a.state, a.t_start, a.t_end, a.status, a.part) == ("end", 1000000000123, 1000000900000, "terminated", 0.5)
    assert b.state == "wait" and c.state == "live" and c.sz == 3
    assert d.state == "live" and d.trig and d.t_start == 1000005000000
    q = Twap("k", "BTC", -1, 2.0, 30, 1000000000123)
    assert twaps.find(q, h) is a
    q.t_start += 5000                                               # 同じ人の似た注文と取り違えない
    assert twaps.find(q, h) is None


# ---------------------------------------------------------------- 並び
def test_series_next_trade():
    have = np.ones(12, bool)
    have[6:8] = False
    rows = [(T0 + 1, 10, 11, 9, 10.5, 100.0), (T0 + 4, 12, 13, 11, 12.5, 50.0), (T0 + 5, 9, 9, 9, 9, 0.0), (T0 + 7, 1, 1, 1, 1, 5.0), (T0 + 9, 20, 21, 19, 20.5, 70.0)]
    S = Series("C", "perp", "", T0, have, rows, 4.5)
    assert list(S.nx) == [1, 1, 4, 4, 4, 12, 12, 12, 9, 9, 12, 12]       # 5分目の次の売買は、足の無い所の向こうなので「無し」
    assert np.isnan(S.c[0]) and list(S.c[1:6]) == [10.5, 10.5, 10.5, 12.5, 12.5] and np.isnan(S.c[6:9]).all() and list(S.c[9:]) == [20.5] * 3
    assert list(S.v[:6]) == [0, 100, 0, 0, 50, 0] and np.isnan(S.v[6:8]).all() and S.known(2) == 10.5
    assert S.real.sum() == 3                                            # 売買代金0の行・取っていない分の行は使わない


def test_base_volume():
    rng = np.random.default_rng(0)
    v = rng.uniform(0, 100, 900)
    v[100:140] = np.nan
    got = series.base_volume(v, 360, 120)
    for i in (0, 50, 119, 120, 121, 150, 161, 400, 899):
        z = v[max(i - 360, 0):i]
        z = z[np.isfinite(z)]
        want = z.mean() if len(z) >= 120 else np.nan
        assert (np.isnan(want) and np.isnan(got[i])) or abs(want - got[i]) < 1e-9, i


def test_flows():
    r = cfg()["rule"]
    c = np.full(200, 10.0)
    c[60:70] = 12.0
    T = lambda *a, **k: Twap("a", "C", *a, **k)
    f, d, ab, bl = series.flows([T(1, 600.0, 60, (T0 + 20) * MIN + 5000)], T0, c, r)         # 1分あたり 600×10/60 = 100ドル
    on = np.where(f != 0)[0]
    assert on[0] == 21 and on[-1] == 74 and np.allclose(f[on], 100)                          # 始まり+35秒→21分、54分たった 74分5秒→75分から0
    assert np.where(d != 0)[0][-1] == 80 and np.where(ab != 0)[0][0] == 20 and not bl.any()
    f, d, _, _ = series.flows([T(-1, 600.0, 60, (T0 + 20) * MIN, (T0 + 40) * MIN + 10000)], T0, c, r)
    assert np.where(f != 0)[0][-1] == 40 and np.where(d != 0)[0][-1] == 40 and f[30] == -100  # 40分10秒で取り消し → 分かるのは 40分40秒 → 41分から0
    f, _, _, _ = series.flows([T(1, 600.0, 60, (T0 + 20) * MIN, stop_px=11.0)], T0, c, r)     # 値段が 12 の間（1分後に知る）は風なし
    assert f[60] == 100 and np.all(f[61:71] == 0) and f[71] == 100
    assert not series.flows([T(1, 600.0, 60, (T0 + 20) * MIN, waiting=True)], T0, c, r)[0].any()
    f, d, _, bl = series.flows([T(1, 600.0, 60, (T0 + 20) * MIN, (T0 + 40) * MIN, "lost", r24=0.5)], T0, c, r)
    assert np.where(f != 0)[0][-1] == 40 and list(np.where(bl)[0]) == list(range(40, 82))     # 見失った後は、予定の終わりまで合図を使わない
    assert not series.flows([T(1, 600.0, 60, (T0 + 20) * MIN, (T0 + 40) * MIN, "lost", r24=0.01)], T0, c, r)[3].any()
    f, _, _, _ = series.flows([T(1, 600.0, 600, (T0 - 300) * MIN, px=20.0)], T0, c, r)        # 足の始まりより前から動いているもの
    assert f[0] == 20 and f[100] == 20 and np.where(f != 0)[0][-1] == 199


def test_half_spreads():
    co = cfg()["cost"]
    hs, can = series.half_spreads([((T0 + 100) * MIN, 2.0, 4.0), ((T0 + 200) * MIN, None, 5.0), ((T0 + 300) * MIN, 5.0, 5.0)], T0, 900, co)
    near(hs[100], 300e-4)                                       # 前後の見本の悪い方（後ろが、食べきれない板）
    near(hs[50], 3e-4)
    near(hs[350], 5e-4)
    near(hs[899], 4e-4)                                         # 遠すぎる → 中央値
    assert can[150] and not can[250] and can[320] and can[899]
    hs, can = series.half_spreads([], T0, 5, co)
    assert np.isnan(hs).all() and not can.any()


def loop_episodes(w, w_in, out_ratio):
    out, n, lim, start, sg = [], len(w), w_in * out_ratio, -1, 0
    a = np.where(np.isfinite(w), w, 0.0)
    for i in range(n):
        if start >= 0 and sg * a[i] < lim:
            out.append((start, i, sg, a[start]))
            start = -1
        if start < 0 and abs(a[i]) >= w_in:
            start, sg = i, (1 if a[i] > 0 else -1)
    return out + ([(start, n, sg, a[start])] if start >= 0 else [])


def test_episodes():
    w = np.array([0, .3, .6, .4, .26, .24, 0, -.7, -.3, .6, np.nan, .1, .5, .5])
    assert [(a, b, s) for a, b, s, _ in series.episodes(w, 0.5, 0.5)] == [(2, 5, 1), (7, 9, -1), (9, 10, 1), (12, 14, 1)]
    rng = np.random.default_rng(3)
    for k in range(300):                                        # 1分ずつ数える書き方と、いつも同じ
        w = np.round(np.cumsum(rng.normal(0, 0.2, 80)), 1) if k % 2 else np.round(rng.normal(0, 0.6, 80), 1)
        w[rng.random(80) < 0.05] = np.nan
        for x in (0.2, 0.5, 1.0):
            assert series.episodes(w, x, 0.5) == loop_episodes(w, x, 0.5)
    assert series.episodes(np.zeros(0), 0.5, 0.5) == []


# ---------------------------------------------------------------- 売買の再現
def flat(n=400, px=100.0, w=None, hs=5e-4, quiet=(), hole=(), edit=None):
    """値段がずっと同じ銘柄。quiet: 売買の無い分、hole: 足を取っていない分、edit: {分: (始, 高, 安, 終)}。"""
    have = np.ones(n, bool)
    have[list(hole)] = False
    rows = []
    for i in range(n):
        if i not in quiet:
            rows.append((T0 + i, *(edit or {}).get(i, (px, px, px, px)), 1000.0))
    s = Series("C", "perp", "", T0, have, rows, 4.5, np.full(n, hs)).prepare([], cfg()["rule"])
    s.w_follow = np.zeros(n) if w is None else np.asarray(w, float)
    s.w_fade = s.w_follow.copy()
    return s


def sim(S, key, **k):
    c = cfg()
    return engine.simulate(S, key, c["rule"], c["cost"], **k)


def test_engine_by_hand():
    w = np.zeros(400)
    w[200:230] = 0.6
    p = (100.0,) * 4
    up = {i: (101.0,) * 4 for i in range(231, 400)}
    a, skip = sim(flat(w=w, edit=up), ("follow", 0.5, 60))
    assert len(a) == 1 and not skip
    t = a[0]
    assert (t["i_in"], t["i_out"], t["side"], t["why"]) == (201, 231, 1, "風が弱まった")
    near(t["gross"], 100.0)
    near(t["cost"], 9 + 15 + 2)                                             # 手数料 4.5×2、スプレッドの半分 5×3、滑り 1×2
    t = sim(flat(w=w, edit=up), ("follow", 0.5, 15))[0][0]
    assert (t["i_out"], t["why"]) == (216, "時間")
    t = sim(flat(w=w, edit=up), ("follow", 0.5, 15), delay=3)[0][0]
    assert (t["i_in"], t["i_out"]) == (203, 218)
    t = sim(flat(w=w, edit={i: (101.0,) * 4 for i in range(200, 240)}), ("fade", 0.5, 15))[0][0]
    assert (t["i_in"], t["i_out"], t["side"]) == (231, 246, -1)
    near(t["gross"], (1 - 100 / 101) * 1e4)
    t = sim(flat(w=w, edit={205: (100.0, 100.0, 97.5, 100.0)}), ("follow", 0.5, 60))[0][0]      # 2% = 98 を割る
    assert (t["i_out"], t["why"]) == (205, "損切り")
    near(t["gross"], -200)
    near(t["cost"], 9 + 15 + 2 + 10)
    near(sim(flat(w=w, edit={205: (97.0, 100.0, 97.0, 100.0)}), ("follow", 0.5, 60))[0][0]["gross"], -300)     # 飛んで始まった
    near(sim(flat(w=-w, edit={205: (103.0, 103.0, 100.0, 100.0)}), ("follow", 0.5, 60))[0][0]["gross"], -300)  # 売りの時は上に飛ぶ
    w5 = np.zeros(400)
    w5[380:] = 0.6
    a, skip = sim(flat(w=w5), ("follow", 0.5, 60))
    assert a == [] and skip == {"まだ途中": 1}                                # 終わりを見られない売買は数えない
    assert p


def test_engine_next_real_trade():
    """売買の無い分がある時: 前の値段のままではなく、次に実際に売買された値段で約定する。"""
    w = np.zeros(400)
    w[200:230] = 0.6
    ed = {204: (102.0, 102.0, 102.0, 102.0), 234: (103.0, 103.0, 103.0, 103.0)}
    q = list(range(199, 204)) + list(range(229, 234))
    t = sim(flat(w=w, quiet=q, edit=ed), ("follow", 0.5, 60))[0][0]
    assert (t["i_in"], t["i_out"], t["p_in"], t["p_out"]) == (204, 234, 102.0, 103.0)
    a, skip = sim(flat(w=w, quiet=range(199, 300)), ("follow", 0.5, 60))
    assert a == [] and skip == {"売買なし": 1}
    a, skip = sim(flat(w=w, hole=range(210, 220)), ("follow", 0.5, 60))
    assert a == [] and skip == {"足の欠け": 1}
    a, skip = sim(flat(w=w, hole=range(231, 240)), ("follow", 0.5, 60))
    assert a == [] and skip == {"足の欠け": 1}
    s = flat(w=w)
    s.can[201] = False
    a, skip = sim(s, ("follow", 0.5, 60))
    assert a == [] and skip == {"板が薄い": 1}
    s = flat(w=w)
    s.acc[200] = False                                                       # 見ていなかった分に始まった風には乗らない
    assert sim(s, ("follow", 0.5, 60))[0] == [] and len(sim(s, ("fade", 0.5, 15))[0]) == 1


def slow_sim(S, key, rule, delay):
    """確かめ用: 1分ずつ進める、別の書き方の再現。注文を出してから、最初に売買のあった分の始まりの値段で約定する。"""
    fam, w_in, hold = key
    w = S.w_follow if fam == "follow" else S.w_fade
    w = np.where(np.isfinite(w), w, 0)
    out, wind, start = [], 0, None
    plans = []                                              # 出した注文: dict(side, i=入る注文の分, x=出る注文の分, why)
    for i in range(S.n):                                    # まず、合図だけを1分ずつ作る
        if wind and wind * w[i] < w_in * rule["out_ratio"]:
            for q in plans:
                if fam == "follow" and q["dec"] > i:
                    q["dec"], q["why"] = i, "風が弱まった"
            if fam == "fade" and i - start >= rule["fade_min_len"]:
                plans.append(dict(side=-wind, sig=i, dec=i + hold, why="時間"))
            wind = 0
        if not wind and abs(w[i]) >= w_in:
            wind, start = (1 if w[i] > 0 else -1), i
            if fam == "follow":
                plans.append(dict(side=wind, sig=i, dec=i + hold, why="時間"))
    busy = -1
    for q in plans:                                         # 次に、1つずつ1分ごとに約定させる
        j, x = q["sig"] + delay, max(q["dec"] + delay, q["sig"] + delay + 1)
        if j <= busy or x >= S.n:
            continue
        pos = None
        for i in range(j, S.n):
            if not S.real[i]:
                continue
            if pos is None:
                if i >= x:
                    break
                pos = (i, S.o[i])
            if i >= x:
                out.append((pos[0], i, q["side"], pos[1], S.o[i], q["why"]))
                busy = i
                break
            sl = pos[1] * (1 - q["side"] * rule["sl"])
            if (S.lo[i] <= sl) if q["side"] > 0 else (S.hi[i] >= sl):
                px = min(S.o[i], sl) if q["side"] > 0 else max(S.o[i], sl)
                out.append((pos[0], i, q["side"], pos[1], px, "損切り"))
                busy = i
                break
    return out


def test_engine_against_slow_version():
    c = cfg()
    n_all = n_sl = 0
    for seed in range(6):
        ss, _ = fakeworld.synth(c["rule"], coins=2, days=3, drift=2.0, seed=seed, noise=14.0, per_day=8, prob=(1.0, 0.5, 0.1)[seed % 3])
        for S in ss:
            for k in engine.combos(c["rule"]):
                for d in (1, 3):
                    a = [(t["i_in"], t["i_out"], t["side"], round(t["p_in"], 9), round(t["p_out"], 9), t["why"]) for t in engine.simulate(S, k, c["rule"], c["cost"], d)[0]]
                    b = [(x[0], x[1], x[2], round(float(x[3]), 9), round(float(x[4]), 9), x[5]) for x in slow_sim(S, k, c["rule"], d)]
                    assert a == b, (seed, S.coin, k, d, [x for x in zip(a, b) if x[0] != x[1]][:2], len(a), len(b))
                    n_all += len(a)
                    n_sl += sum(x[5] == "損切り" for x in a)
    assert n_all > 300 and n_sl > 20, (n_all, n_sl)


def test_no_lookahead():
    """未来を切り落としても、それまでの売買が1件も変わらない。"""
    c = cfg()
    r = c["rule"]
    rng = np.random.default_rng(5)
    n, cut = 4000, 2600
    p = 100 * np.exp(np.cumsum(rng.normal(0, 5, n + 1)) / 1e4)
    v = np.where(rng.random(n) < 0.6, rng.uniform(500, 1500, n), 0.0)
    tw = [Twap(str(i), "C", int(rng.choice([-1, 1])), float(rng.uniform(300, 2500)), int(rng.integers(30, 300)), (T0 + int(m)) * MIN + int(rng.integers(0, 60000)),
               0 if rng.random() < 0.5 else (T0 + int(m) + int(rng.integers(3, 100))) * MIN, px=100.0, stop_px=float(p[int(m)] * 1.01) if rng.random() < 0.3 else 0.0)
          for i, m in enumerate(rng.integers(10, n - 10, 60))]

    def mk(m):
        o, cl = p[:m], p[1:m + 1]
        rows = np.column_stack([T0 + np.arange(m), o, np.maximum(o, cl), np.minimum(o, cl), cl, v[:m]])
        return Series("C", "perp", "", T0, np.ones(m, bool), rows, 4.5, np.full(m, 1e-4)).prepare(tw, r)
    A, B = mk(n), mk(cut)
    k = 0
    for key in engine.combos(r):
        a = [t for t in engine.simulate(A, key, r, c["cost"])[0] if t["i_out"] < cut - 60]
        b = [t for t in engine.simulate(B, key, r, c["cost"])[0] if t["i_out"] < cut - 60]
        assert [(t["i_in"], t["i_out"], t["net"]) for t in a] == [(t["i_in"], t["i_out"], t["net"]) for t in b], key
        k += len(a)
    assert k > 50, k


def test_market_index_alignment():
    """市場の動きは、入った分の始まりから出た分の始まりまでを測る。"""
    n = 300
    edit = {i: (100.0,) * 4 if i < 150 else (101.0,) * 4 for i in range(n)}
    ss = []
    for q in range(3):
        s = flat(n=n, edit=edit)
        s.coin = f"C{q}"
        ss.append(s)
    idx = engine.market_index(ss)
    row = lambda a, b: engine.add_market([dict(kind="perp", side=1, net=0.0, t_in=(T0 + a) * MIN, t_out=(T0 + b) * MIN)], idx)[0]["mkt"]
    near(row(100, 150), 0.0)
    near(row(100, 151), 100.0, 1e-6)
    near(row(151, 200), 0.0)


# ---------------------------------------------------------------- 通信
def test_net():
    w = fakeworld.World(T0 * MIN)
    c = cfg()
    c["net"]["weight_per_min"] = 600
    cl = net.Client(c, w.now, w.sleep, fetch=w.fetch)
    w.fail_next = [500]
    assert cl.info({"type": "perpDexs"}, 20)[1]["name"] == "xyz"
    w.fail_next = [429]
    cl.info({"type": "perpDexs"}, 20)
    assert cl.budget.n429 == 1 and cl.budget.limit() == 300
    w.fail_next = [400]
    n = w.hits["perpDexs"]
    with pytest.raises(net.NetError):
        cl.info({"type": "perpDexs"}, 20)
    assert w.hits["perpDexs"] == n + 1                                      # 頼み方の誤りは、やり直さない
    w.fail_next = [500] * 4
    with pytest.raises(net.NetError):
        cl.info({"type": "perpDexs"}, 20)
    b = net.Budget(600, w.now, w.sleep)
    t, log = w.t, []
    for _ in range(100):
        b.take(20)
        log.append(w.t)
    log = np.array(log)
    for s in log:
        assert np.sum((log > s - 60) & (log <= s)) * 20 <= 600
    assert w.t - t >= 100 * 20 / 600 * 60 - 61
    for page in (None, 500):                                                # 足が500本ずつしか返らない時も、つないで全部取る
        w.page = page
        cd = cl.candles("BTC", (w.ms() // MIN - 1800) * MIN, w.ms())
        assert len(cd) >= 1800 and len({x["t"] for x in cd}) == len(cd), page


def test_http_real_server():
    """本物の通信の部分（gzip・POST・エラー）を、この中だけで動くサーバーで確かめる。"""
    import gzip
    import json
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    seen = []

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def reply(self, obj, code=200):
            raw = gzip.compress(json.dumps(obj).encode())
            self.send_response(code)
            self.send_header("Content-Encoding", "gzip")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):
            seen.append(("GET", self.path, dict(self.headers)))
            self.reply([1, 2])

        def do_POST(self):
            q = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen.append(("POST", self.path, q))
            self.reply({"got": q}, 200 if q.get("ok") else 422)
    s = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    try:
        u = f"http://127.0.0.1:{s.server_address[1]}"
        assert net.http(u + "/a", None, 5) == [1, 2]
        assert net.http(u + "/info", {"ok": 1}, 5) == {"got": {"ok": 1}}
        with pytest.raises(urllib.error.HTTPError):
            net.http(u + "/info", {"ok": 0}, 5)
        assert seen[0][2]["User-Agent"] == net.UA and "@" not in net.UA
    finally:
        s.shutdown()
