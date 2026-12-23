# 事前登録の判定。前半で形を1つ選び、後半でそのまま測る。基準（M1〜M5・S1〜S5）は v0 から変えていない。
import numpy as np

from . import DAY_MS, HOUR, engine

BLOCK_MS = 4 * HOUR


def day_of(ms):
    return int(ms // DAY_MS)


def boot_pos(rows, field="net", n=5000, seed=11):
    """4時間のかたまりを引き直して、1回あたりの平均がプラスになる割合。かたまりが2つ未満なら NaN。"""
    if not rows:
        return float("nan")
    b = np.array([int(r["t_in"] // BLOCK_MS) for r in rows])
    x = np.array([r[field] for r in rows], float)
    u, inv = np.unique(b, return_inverse=True)
    if len(u) < 2:
        return float("nan")
    s, c = np.bincount(inv, x), np.bincount(inv).astype(float)
    idx = np.random.default_rng(seed).integers(0, len(u), (n, len(u)))
    return float(np.mean(s[idx].sum(1) / c[idx].sum(1) > 0))


def share(rows, key):
    """儲けた分の合計のうち、一番儲けたかたまりの割合。"""
    g = {}
    for r in rows:
        k = key(r)
        g[k] = g.get(k, 0.0) + r["net"]
    pos = [v for v in g.values() if v > 0]
    return max(pos) / sum(pos) if pos else 1.0


def mean(rows, field="net"):
    return float(np.mean([r[field] for r in rows])) if rows else float("nan")


def placebo_p(real_mean, table, seed=5, n=2000):
    """なんでもない時の表から1回ずつ引いた平均が、本物の平均以上になる割合。戻り値 (割合, なんでもない時の平均)。"""
    ok = np.isfinite(table).sum(1) > 0
    t = table[ok]
    if len(t) < 5:
        return float("nan"), float("nan")
    rng = np.random.default_rng(seed)
    acc = np.zeros(n)
    for row in t:
        v = row[np.isfinite(row)]
        acc += v[rng.integers(0, len(v), n)]
    acc /= len(t)
    return float((1 + np.sum(acc >= real_mean)) / (n + 1)), float(acc.mean())


def decide(m, s, extra):
    """m: 必須（M1〜M5）、s: 補助（S1〜S5）の真偽。extra: p, n。"""
    if all(m.values()):
        k = sum(s.values())
        if k >= 4:
            return "GO_SMALL"
        if k == 3:
            return "MARGINAL"
    if m["M1"] and m["M4"] and m["M5"] and s["S1"] and s["S4"] and extra["p"] >= 0.90 and extra["n"] >= 15:
        return "GO_TEST"
    if not m["M3"]:
        return "INSUFFICIENT"
    return "NO_GO"


def table(results, days=None):
    """形ごとの成績。"""
    out = []
    for k, rows in results.items():
        r = rows if days is None else [x for x in rows if day_of(x["t_sig"]) in days]
        out.append(dict(key=k, n=len(r), coins=len({x["coin"] for x in r}), gross=mean(r, "gross"), cost=mean(r, "cost"), net=mean(r),
                        win=float(np.mean([x["net"] > 0 for x in r])) if r else float("nan"), sum=float(sum(x["net"] for x in r))))
    return out


def evaluate(sers, rule, cost, train_days, test_days, fam, idx=None, results=None):
    """1つの型を判定する。results を渡せば、それを使う（同じ計算を繰り返さないため）。"""
    keys = engine.combos(rule, fam)
    if results is None:
        results, _ = engine.run_all(sers, rule, cost, keys=keys)
        for k in keys:
            engine.add_market(results[k], idx or {})
    tr, te = set(train_days), set(test_days)
    part = lambda rows, days: [r for r in rows if day_of(r["t_sig"]) in days]
    out = {"fam": fam, "key": None, "rows": [], "rows_train": [], "M": None, "S": None, "x": None, "why": ""}
    best, best_sum, n_pos = None, -np.inf, []
    for k in keys:
        a, b = part(results[k], tr), part(results[k], te)
        if b:
            n_pos.append(mean(b) > 0)
        if len(a) >= 10 and sum(r["net"] for r in a) > best_sum:
            best, best_sum = k, sum(r["net"] for r in a)
    if best is None:
        out.update(verdict="INSUFFICIENT", why="前半に10回以上売買した形が無く、形を選べない")
        return out
    rows = part(results[best], te)
    out.update(key=best, rows=rows, rows_train=part(results[best], tr))
    if not rows:
        out.update(verdict="INSUFFICIENT", why="後半に売買が無い")
        return out
    p = boot_pos(rows)
    late, _ = engine.run_all(sers, rule, cost, delay=rule["delay_check"], keys=[best])
    late = part(late[best], te)
    pp, pm = placebo_p(mean(rows), engine.placebo(sers, rows, rule, cost))
    coins = len({r["coin"] for r in rows})
    cost15 = float(np.mean([r["gross"] - 1.5 * r["cost"] for r in rows]))
    sh_c, sh_b = share(rows, lambda r: r["coin"]), share(rows, lambda r: r["t_in"] // BLOCK_MS)
    m = {
        "M1": mean(rows) > 0,
        "M2": p >= 0.975,
        "M3": len(rows) >= 30 and coins >= 5,
        "M4": pp <= 0.05,
        "M5": mean(rows, "adj") > 0,
    }
    s = {
        "S1": bool(late) and mean(late) > 0,
        "S2": sh_c < 0.5,
        "S3": sh_b < 0.4,
        "S4": cost15 > 0,
        "S5": bool(n_pos) and float(np.mean(n_pos)) >= 0.5,
    }
    m, s = {k: bool(v) for k, v in m.items()}, {k: bool(v) for k, v in s.items()}
    x = dict(p=p, n=len(rows), coins=coins, placebo_p=pp, placebo_mean=pm, delay_net=mean(late), delay_n=len(late), coin_share=sh_c, block_share=sh_b,
             net=mean(rows), gross=mean(rows, "gross"), cost=mean(rows, "cost"), adj=mean(rows, "adj"), cost15=cost15, form_pos=float(np.mean(n_pos)) if n_pos else float("nan"))
    out.update(M=m, S=s, x=x, verdict=decide(m, s, x))
    return out


EXPLAIN = {
    "M1": "後半の1回あたりの純益 > 0",
    "M2": "プラスの確率 ≥ 97.5%（4時間のかたまりのブートストラップ）",
    "M3": "後半 30回以上・5銘柄以上",
    "M4": "なんでもない時と比べて上（p ≤ 0.05）",
    "M5": "市場全体の動きを引いても > 0",
    "S1": "約定が3分後でも > 0",
    "S2": "一番儲けた銘柄の取り分 < 50%",
    "S3": "一番儲けた4時間の取り分 < 40%",
    "S4": "費用1.5倍でも > 0",
    "S5": "この型の形の半分以上がプラス",
}


def numbers(x):
    pct = lambda v: "—" if v != v else f"{v * 100:.1f}%"
    return {
        "M1": f"{x['net']:+.1f}bp（費用の前 {x['gross']:+.1f}・費用 {x['cost']:.1f}）", "M2": pct(x["p"]),
        "M3": f"{x['n']}回・{x['coins']}銘柄",
        "M4": ("—" if x["placebo_p"] != x["placebo_p"] else "p<0.001" if x["placebo_p"] < 0.001 else f"p={x['placebo_p']:.3f}") + f"（なんでもない時の平均 {x['placebo_mean']:+.1f}bp）",
        "M5": f"{x['adj']:+.1f}bp", "S1": f"{x['delay_net']:+.1f}bp（{x['delay_n']}回）", "S2": f"{x['coin_share'] * 100:.0f}%",
        "S3": f"{x['block_share'] * 100:.0f}%", "S4": f"{x['cost15']:+.1f}bp", "S5": f"{x['form_pos'] * 100:.0f}%"}
