# 試験用の、にせの取引所と作り物の並び（すべて架空の数字）。本物の判定には使わない。
#   応答の形は、2026-12-23 に GitHub の実行環境から見た本物の応答に合わせてある。
#   （一覧の「終わった」印の欠けと誤り・売買の無い分を埋めて返す足・最後の売買より後の欠け・履歴は新しい順で2000行まで）
import hashlib
import io
import json
import math
import urllib.error
import zlib

import numpy as np

from oikaze.series import DAY, MIN, Series
from oikaze.twaps import Twap


def dice(*a):
    """決まった乱数（0〜1）。同じ引数なら、いつも同じ値。"""
    return zlib.crc32("|".join(map(str, a)).encode()) / 2 ** 32


class World:
    """決まった式で値段が動く、小さな取引所。時計も自分で進める。"""

    def __init__(self, t0_ms):
        self.t = t0_ms / 1000.0
        # 値段, ふだんの売買（ドル/分）, 半スプレッドbp, 1分のうちに売買がある確率
        self.base = {"BTC": (50000.0, 1e6, 0.1, 1.0), "ETH": (2000.0, 5e5, 0.2, 1.0), "AAA": (10.0, 1000.0, 2.0, 0.9), "BBB": (5.0, 800.0, 3.0, 0.7),
                     "xyz:NV": (200.0, 9000.0, 1.0, 1.0), "xyz:MU": (100.0, 2000.0, 1.5, 0.6), "xyz:TH": (3.0, 20.0, 30.0, 0.1), "xyz:TB": (7.0, 500.0, 20.0, 0.5),
                     "PURR/USDC": (0.1, 300.0, 8.0, 0.4), "@107": (40.0, 1500.0, 2.0, 0.8)}
        self.main = ["BTC", "ETH", "AAA", "BBB"]
        self.xyz = ["xyz:NV", "xyz:MU", "xyz:TH", "xyz:TB"]     # TH は売買が少ない市場、TB は板が薄い市場
        self.spot = [("PURR/USDC", 0), ("@107", 107)]
        self.twaps = []
        self.of = {c: [] for c in self.base}        # 銘柄ごとの TWAP
        self.moves = {}             # coin -> 関数(ms) -> 何倍か
        self.fail_next = []         # 次の応答に使う HTTP の番号
        self.down = lambda ms, what: False          # True の間、その口は落ちている
        self.hits = {}
        self.page = None            # 足の応答を何本で切るか

    def now(self):
        return self.t

    def sleep(self, s):
        self.t += max(float(s), 0.001)

    def ms(self):
        return int(self.t * 1000)

    def aid(self, coin):
        if coin in self.main:
            return self.main.index(coin)
        if coin in self.xyz:
            return 110000 + self.xyz.index(coin)
        return 10000 + dict(self.spot)[coin]

    def px(self, coin, ms):
        f = self.moves.get(coin)
        return float(self.base[coin][0] * (f(ms) if f else 1.0))

    def add(self, coin, buy, ratio, minutes, start_ms, cancel_ms=None, user="0xaa", stop=None, trig_ms=None, ghost=False, mark="yes", hide=False):
        """ふだんの売買の ratio 倍の強さの TWAP を足す。
        mark: yes = 取り消したら印が付く / no = 取り消しても印が付かない / wrong = 動いているのに印が付く。
        trig_ms: 値段の条件つき。この時刻に動き出す。hide: 履歴に出てこない。"""
        px, v = self.base[coin][:2]
        self.twaps.append(dict(coin=coin, b=buy, s=round(ratio * v * minutes / px, 6), m=minutes, t=int(start_ms), cancel=cancel_ms and int(cancel_ms), user=user, stop=stop,
                               trig=trig_ms and int(trig_ms), ghost=ghost, mark=mark, hide=hide, hash="0x" + hashlib.sha256(str(len(self.twaps)).encode()).hexdigest()))
        self.of[coin].append(self.twaps[-1])
        return self.twaps[-1]

    @staticmethod
    def start(x):
        return x["trig"] or x["t"]

    def end(self, x):
        return min(x["cancel"] or 1e18, self.start(x) + x["m"] * MIN)

    # --- 応答 ---
    def fetch(self, url, body, timeout=None):
        what = "list" if body is None else body["type"]
        self.hits[what] = self.hits.get(what, 0) + 1
        self.t += 0.2
        if self.fail_next:
            code = self.fail_next.pop(0)
            raise urllib.error.HTTPError(url, code, "test", {}, io.BytesIO(b"test"))
        if self.down(self.ms(), what):
            raise urllib.error.URLError("test: down")
        return json.loads(json.dumps(self.twap_list() if body is None else self.info(body)))

    def twap_list(self):
        now = self.ms()
        out = []
        for x in self.twaps:
            if not (now - DAY * MIN <= x["t"] <= now < x["t"] + x["m"] * MIN):
                continue
            e = {"time": x["t"], "user": x["user"], "action": {"type": "twapOrder", "twap": {"a": self.aid(x["coin"]), "b": x["b"], "s": repr(x["s"]), "r": False, "m": x["m"], "t": True}},
                 "block": 1, "hash": x["hash"], "error": None}
            if x["stop"] or x["trig"]:
                e["action"]["details"] = {"t": {"p": "1", "a": True} if x["trig"] else None, "s": str(x["stop"]) if x["stop"] else None}
            if x["mark"] == "wrong" or (x["mark"] == "yes" and x["cancel"] and now >= x["cancel"]):
                e["ended"] = "error"
            out.append(e)
        out.append({"time": now - 5000, "user": "0xff", "action": {"type": "twapOrder", "twap": {"a": 100000010, "b": True, "s": "5", "r": False, "m": 30, "t": False}},
                    "block": 1, "hash": "0xoutcome", "error": None})
        return out

    def traded(self, c, m):
        return self.on(c, m) or dice(c, m) < self.base[c][3]

    def on(self, c, m):
        """分 m に動いている TWAP の、1分あたりの売買代金。"""
        return sum(x["s"] * self.base[c][0] / x["m"] for x in self.of[c] if not x["ghost"] and self.start(x) <= m * MIN < self.end(x))

    def info(self, q):
        now, ty = self.ms(), q["type"]

        def ctx(c):
            v, hs = self.base[c][1:3]
            m = self.px(c, now)
            return {"dayNtlVlm": str(v * DAY), "markPx": str(m), "midPx": str(m), "impactPxs": [str(m * (1 - hs / 1e4)), str(m * (1 + hs / 1e4))], "funding": "0", "openInterest": "1"}
        if ty == "perpDexs":
            return [None, {"name": "xyz"}]
        if ty == "metaAndAssetCtxs":
            cs = self.xyz if q.get("dex") else self.main
            u = [{"name": c, "szDecimals": 2, "maxLeverage": 10} for c in cs]
            if q.get("dex"):
                for z in u:
                    z["deployerFeeScale"] = "1.0"
                u[1].update(growthMode="enabled")
            return [{"universe": u}, [ctx(c) for c in cs]]
        if ty == "spotMetaAndAssetCtxs":
            meta = {"universe": [{"name": n, "tokens": [i + 1, 0], "index": ix} for i, (n, ix) in enumerate(self.spot)],
                    "tokens": [{"name": "USDC", "index": 0}, {"name": "PURR", "index": 1}, {"name": "HYPE", "index": 2}]}
            return [meta, [dict(ctx(n), coin=n) for n, _ in reversed(self.spot)]]
        if ty == "l2Book":
            hs = self.base[q["coin"]][2]
            m = self.px(q["coin"], now)
            deep = 30.0 if q["coin"] == "xyz:TB" else 1e6
            lv = lambda s: [{"px": repr(m * (1 + s * hs * k / 1e4)), "sz": repr(deep / m), "n": 1} for k in range(1, 5)]
            return {"coin": q["coin"], "time": now, "levels": [lv(-1), lv(1)]}
        if ty == "candleSnapshot":
            return self.candles(q["req"], now)
        if ty == "twapHistory":
            return self.history(q["user"], now)
        raise KeyError(ty)

    def candles(self, r, now):
        c = r["coin"]
        v, prob = self.base[c][1], self.base[c][3]
        a = max(int(math.ceil(r["startTime"] / MIN)), now // MIN - 4999)
        z = int(min(r["endTime"], now) // MIN)
        last = next((m for m in range(a - 1, a - 500, -1) if self.traded(c, m)), a - 1)
        out, keep = [], 0
        for m in range(a, z + 1):
            tw = self.on(c, m)
            if tw or dice(c, m) < prob:
                p0, p1 = self.px(c, m * MIN), self.px(c, (m + 1) * MIN - 1)
                usd = tw + (v / prob if dice(c, m) < prob else 0.0)
                last, n = m, 3
            else:                                                   # 売買の無い分は、前の終値のまま・数量0で返る
                p0 = p1 = self.px(c, (last + 1) * MIN - 1)
                usd, n = 0.0, 0
            out.append({"t": m * MIN, "T": m * MIN + 59999, "s": c, "i": "1m", "o": repr(p0), "c": repr(p1), "h": repr(max(p0, p1)), "l": repr(min(p0, p1)),
                        "v": repr(usd / ((p0 + p1) / 2)), "n": n})
            keep = len(out) if n else keep
            if self.page and len(out) >= self.page:
                break
        return out[:keep]                                           # 最後の売買より後の分は、返ってこない

    def history(self, user, now):
        out = []
        for i, x in enumerate(self.twaps):
            if x["user"] != user or x["t"] > now or x["hide"]:
                continue
            st = {"coin": x["coin"], "user": x["user"], "side": "B" if x["b"] else "A", "sz": repr(x["s"]), "executedSz": "0.0", "executedNtl": "0.0", "minutes": x["m"],
                  "reduceOnly": False, "randomize": False, "timestamp": x["t"], "stopPx": x["stop"] and str(x["stop"]), "trigger": {"px": "1", "above": True} if x["trig"] else None}
            row = lambda ms, s, ex=0.0: out.append({"time": int(ms) // 1000, "state": dict(st, executedSz=repr(round(ex, 6))), "status": {"status": s}, "twapId": i})
            if x["trig"]:
                row(x["t"], "waitingForTrigger")
            if self.start(x) <= now:
                row(self.start(x), "activated")
                end = self.end(x)
                if end <= now:
                    done = 0.0 if x["ghost"] else x["s"] * (end - self.start(x)) / (x["m"] * MIN)
                    row(end, "terminated" if x["cancel"] and end == x["cancel"] else "finished", done)
        out.sort(key=lambda r: -r["time"])
        return out[:2000]


class Grid:
    """1分ごとの表を直線でつないだ値動き。moves に入れて使う。"""

    def __init__(self, t0_ms, values):
        self.t0, self.v = t0_ms, [float(x) for x in values]

    def __call__(self, ms):
        q = min(max((ms - self.t0) / MIN, 0.0), len(self.v) - 1.001)
        i = int(q)
        return self.v[i] + (self.v[i + 1] - self.v[i]) * (q - i)


# --- 判定の試験に使う、作り物の並び（架空） -------------------------------------------
def synth(rule, coins=12, days=8, drift=0.0, back=0.0, seed=1, noise=3.0, hs_bp=1.0, kind="perp", per_day=3.0, t0=20000 * DAY, prob=1.0, fee=4.5):
    """drift: 風の最中の、風の向きへの1分あたりの動き（bp）。back: 風が止んだ後30分の、逆向きの1分あたりの動き（bp）。prob: 1分のうちに売買がある確率。"""
    rng = np.random.default_rng(seed)
    n = days * DAY
    out = []
    for ci in range(coins):
        r = rng.normal(0, noise, n)
        tw, live = [], np.zeros(n, bool)
        m = int(rng.integers(400, 700))
        while m < n - 300:
            dur, sg, ratio = int(rng.integers(40, 180)), int(rng.choice([-1, 1])), float(rng.uniform(0.6, 2.5))
            tw.append(Twap(f"{ci}-{m}", f"C{ci}", sg, ratio * 1000.0 * dur / 100.0, dur, (t0 + m) * MIN + 1000, r24=ratio, px=100.0))
            r[m + 1:m + dur + 1] += sg * drift
            r[m + dur + 1:m + dur + 31] -= sg * back
            live[m:m + dur + 1] = True
            m += dur + int(rng.exponential(DAY / per_day)) + 120
        p = 100 * np.exp(np.concatenate([[0], np.cumsum(r)]) / 1e4)
        o, c = p[:-1], p[1:]
        S0 = Series(f"C{ci}", kind, "", t0, np.ones(n, bool), np.column_stack([t0 + np.arange(n), o, np.maximum(o, c), np.minimum(o, c), c, np.ones(n)]), fee)
        own = S0.prepare(tw, rule).f_fade                               # TWAP 自身の売買代金も、足の売買代金に入れる
        real = live | (rng.random(n) < prob)
        usd = np.where(real, 1000.0 / max(prob, 1e-9) * rng.uniform(0.7, 1.3, n) + np.abs(own), 0.0)
        S = Series(f"C{ci}", kind, "", t0, np.ones(n, bool), np.column_stack([t0 + np.arange(n), o, np.maximum(o, c), np.minimum(o, c), c, usd]), fee, np.full(n, hs_bp / 1e4))
        out.append(S.prepare(tw, rule))
    return out, [t0 // DAY + d for d in range(days)]
