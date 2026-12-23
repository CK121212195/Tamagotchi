# 判定の試験: 答えの分かっている作り物の世界で、正しい判定が出るか。
import numpy as np

from oikaze import config, engine, judge

import fakeworld


def verdicts(fams=("follow", "fade"), **kw):
    c = config.default()
    ss, days = fakeworld.synth(c["rule"], **kw)
    idx = engine.market_index(ss)
    h = len(days) // 2
    return [judge.evaluate(ss, c["rule"], c["cost"], days[:h], days[h:], f, idx) for f in fams]


def test_world_where_wind_works():
    a, _ = verdicts(drift=0.8, seed=2)
    assert a["verdict"] == "GO_SMALL", (a["verdict"], a["M"], a["S"], a["x"])
    a, = verdicts(("follow",), drift=1.2, seed=2, prob=0.4)                 # 売買がまばらな市場でも
    assert a["verdict"] == "GO_SMALL", (a["verdict"], a["M"], a["S"], a["x"])


def test_world_where_reversal_works():
    a, b = verdicts(back=1.2, seed=3)
    assert b["verdict"] == "GO_SMALL", (b["verdict"], b["M"], b["S"], b["x"])
    assert a["verdict"] in ("NO_GO", "INSUFFICIENT"), a["verdict"]


def test_world_with_nothing():
    bad = []
    for s in range(8):
        for r in verdicts(seed=100 + s, coins=10, days=6, prob=(1.0, 0.4)[s % 2]):
            if r["verdict"] not in ("NO_GO", "INSUFFICIENT"):
                bad.append((s, r["fam"], r["verdict"]))
    assert not bad, bad


def test_market_move_is_not_skill():
    """相場全体が一方向に動いただけの儲けを、M5（市場の動きを引く）が見抜く。"""
    c = config.default()
    ss, days = fakeworld.synth(c["rule"], seed=8, coins=8, days=6)
    up = np.exp(np.arange(ss[0].n) * 0.5 / 1e4)                              # 全銘柄が1分 0.5bp ずつ上がり続ける
    for S in ss:
        for q in ("o", "hi", "lo", "c"):
            setattr(S, q, getattr(S, q) * up)
        S.w_follow, S.w_fade = np.abs(S.w_follow), np.abs(S.w_fade)          # TWAP は全部「買い」
    r = judge.evaluate(ss, c["rule"], c["cost"], days[:3], days[3:], "follow", engine.market_index(ss))
    assert r["x"]["net"] > 0 and not r["M"]["M5"], r["x"]


def test_decide():
    T, F = True, False
    M = lambda **k: dict(dict(M1=T, M2=T, M3=T, M4=T, M5=T), **k)
    S = lambda **k: dict(dict(S1=T, S2=T, S3=T, S4=T, S5=T), **k)
    x = dict(p=0.99, n=40)
    d = judge.decide
    assert d(M(), S(), x) == "GO_SMALL" and d(M(), S(S2=F), x) == "GO_SMALL"
    assert d(M(), S(S2=F, S3=F), x) == "MARGINAL" and d(M(), S(S1=F, S3=F), x) == "MARGINAL"
    assert d(M(), S(S2=F, S3=F, S5=F), x) == "GO_TEST" and d(M(), S(S1=F, S2=F, S3=F), x) == "NO_GO"
    assert d(M(M2=F), S(), dict(p=0.92, n=40)) == "GO_TEST" and d(M(M2=F), S(), dict(p=0.85, n=40)) == "NO_GO"
    assert d(M(M3=F), S(), dict(p=0.92, n=16)) == "GO_TEST" and d(M(M3=F), S(), dict(p=0.92, n=14)) == "INSUFFICIENT"
    assert d(M(M2=F, M4=F), S(), dict(p=0.95, n=40)) == "NO_GO"


def test_stats():
    rng = np.random.default_rng(1)
    mk = lambda mu, n=200: [dict(t_in=int(i * 3600000), net=float(x)) for i, x in enumerate(rng.normal(mu, 10, n))]
    assert judge.boot_pos(mk(5)) > 0.99 and judge.boot_pos(mk(-5)) < 0.01
    ps = [judge.boot_pos(mk(0), n=500, seed=k) for k in range(60)]
    assert 0.3 < np.mean(ps) < 0.7
    tab = rng.normal(0, 10, (50, 200))
    p1, m1 = judge.placebo_p(6.0, tab)
    p0, _ = judge.placebo_p(0.0, tab)
    assert p1 < 0.01 and 0.2 < p0 < 0.8 and abs(m1) < 1
