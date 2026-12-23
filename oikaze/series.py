# 1銘柄ぶんの「1分ごとの並び」。値段・費用・ふだんの売買代金・TWAP の流れ・風。
#   添字 i は「分 i の始まりの瞬間」。判断に使うのは i より前の分だけ（先読みしない）。
#   売買の無い分がある銘柄が多い（薄い市場では4割以上のことも）。前の値段のまま約定したことにすると、
#   動いた後の値段を知らずに得をしてしまうので、約定は「その分以降で最初に、実際に売買された値段」で行う。
import math

import numpy as np

MIN = 60000
DAY = 1440


class Series:
    def __init__(self, coin, kind, label, t0, have, rows, fee_bp, hs=None, can=None):
        """have: 足を取った分は True。rows: (分, 始, 高, 安, 終, 売買代金ドル) の並び（売買のあった分だけ）。"""
        self.coin, self.kind, self.label, self.t0, self.fee_bp = coin, kind, label or coin, int(t0), float(fee_bp)
        self.have = np.asarray(have, bool)
        n = self.n = len(self.have)
        a = np.arange(n)
        self.real = np.zeros(n, bool)
        o, h, lo, c, v = (np.full(n, np.nan) for _ in range(5))
        if len(rows):
            r = np.asarray(rows, float)
            i = r[:, 0].astype(int) - self.t0
            ok = (i >= 0) & (i < n) & (r[:, 5] > 0)
            i, r = i[ok], r[ok]
            i, r = i[self.have[i]], r[self.have[i]]
            o[i], h[i], lo[i], c[i], v[i] = r[:, 1], r[:, 2], r[:, 3], r[:, 4], r[:, 5]
            self.real[i] = True
        self.o = o
        self.hi, self.lo = np.where(self.real, h, -np.inf), np.where(self.real, lo, np.inf)
        self.v = np.where(self.real, v, np.where(self.have, 0.0, np.nan))
        hole = np.where(self.have, -1, a)
        last = np.maximum.accumulate(np.where(self.real, a, -1)) if n else a
        last = np.where(last > np.maximum.accumulate(hole), last, -1) if n else a
        self.c = np.where(last >= 0, c[np.maximum(last, 0)], np.nan) if n else c            # その分の終わりまでの、最後の値段
        nx = np.minimum.accumulate(np.where(self.real, a, n)[::-1])[::-1] if n else a
        nh = np.minimum.accumulate(np.where(self.have, n, a)[::-1])[::-1] if n else a
        self.nx = np.where(nx < nh, nx, n)                                                  # その分以降で、最初に売買のあった分（無ければ n）
        self.hs = np.full(n, 1e-4) if hs is None else np.asarray(hs, float)                 # スプレッドの半分（割合）。NaN = 分からない
        self.can = np.ones(n, bool) if can is None else np.asarray(can, bool)               # 500ドルを約定できる板か
        self.acc = np.ones(n, bool)                                                         # この分の合図を使ってよいか
        self.v_other = self.v
        self.f_follow, self.f_fade = np.zeros(n), np.zeros(n)
        self.V = self.w_follow = self.w_fade = None

    def known(self, i):
        """分 i の始まりに知っている、最後の値段。"""
        return self.c[i - 1] if i > 0 else np.nan

    def prepare(self, twaps, rule):
        self.f_follow, self.f_fade, own, blind = flows(twaps, self.t0, self.c, rule)
        self.v_other = np.maximum(self.v - own, 0.0)
        self.acc = self.acc & ~blind
        self.V = base_volume(self.v_other, rule["vol_win"], rule["vol_min_obs"])
        with np.errstate(divide="ignore", invalid="ignore"):
            ok = self.V >= rule["min_base"]
            self.w_follow = np.where(ok, self.f_follow / self.V, np.nan)
            self.w_fade = np.where(ok, self.f_fade / self.V, np.nan)
        return self


def base_volume(v, win, min_obs):
    """分 i より前の win 分の平均（分 i は含まない）。記録が min_obs 分に足りない時は NaN。"""
    v = np.asarray(v, float)
    good = np.isfinite(v)
    s = np.concatenate([[0.0], np.cumsum(np.where(good, v, 0.0))])
    k = np.concatenate([[0], np.cumsum(good)])
    i = np.arange(len(v))
    a = np.maximum(i - win, 0)
    cnt = k[i] - k[a]
    with np.errstate(divide="ignore", invalid="ignore"):
        return np.where(cnt >= min_obs, (s[i] - s[a]) / cnt, np.nan)


def flows(twaps, t0, close, rule):
    """予定表から、分ごとの流れを作る。
    戻り値 (追い風用, 吹き返し用, TWAP 自身の売買代金の見積もり, 見えなくなっていた分の印)。"""
    n = len(close)
    ff, fd, ab, blind = np.zeros(n), np.zeros(n), np.zeros(n), np.zeros(n, bool)
    lag = rule["known_lag_s"] * 1000
    prev = np.concatenate([[np.nan], close[:-1]]) if n else close       # 判断の瞬間に知っている最後の値段
    cut = lambda i: min(max(i, 0), n)
    for x in twaps:
        if x.waiting or x.minutes <= 0 or not n:
            continue
        end = x.t_end or x.t_sched
        if x.status == "lost" and x.r24 >= rule["hot_r24"]:             # 大きい TWAP を見失った: 予定の終わりまで、この銘柄の合図は使わない
            blind[cut(int(end // MIN) - t0):cut(int(x.t_sched // MIN) - t0 + 2)] = True
        if end <= x.t_start:
            continue
        i = int(x.t_start // MIN) - t0
        px = close[i] if 0 <= i < n and close[i] > 0 else x.px
        if not px > 0:
            continue
        f = x.per_min(px)
        a = math.ceil((x.t_start + lag) / MIN) - t0
        b1 = math.ceil(min(end + lag if x.t_end else end, x.t_start + rule["last_frac"] * x.minutes * MIN) / MIN) - t0
        b2 = math.ceil((min(end + lag, x.t_sched) if x.t_end else end) / MIN) - t0
        for buf, lo, hi, sg in ((ff, a, b1, x.sign), (fd, a, b2, x.sign), (ab, i, int(end // MIN) - t0 + 1, 1)):
            lo, hi = cut(lo), cut(hi)
            if hi <= lo:
                continue
            if x.stop_px > 0:                                           # 上限（買い）・下限（売り）を越えている間は約定しない
                with np.errstate(invalid="ignore"):
                    live = (prev[lo:hi] <= x.stop_px) if x.sign > 0 else (prev[lo:hi] >= x.stop_px)
                buf[lo:hi] += sg * f * live
            else:
                buf[lo:hi] += sg * f
    return ff, fd, ab, blind


def half_spreads(samples, t0, n, cost):
    """板の見本 [(ms, 買いbp, 売りbp)] から、分ごとの (スプレッドの半分, 入れる板か)。
    費用は、前後の見本の悪い方。入れるかどうかは、直前の見本（無ければ直後）で決める。遠すぎる時は、その銘柄の中央値。"""
    lim, thin = cost["book_max_min"], cost["thin_hs_bp"] / 1e4
    sm = sorted((int(t // MIN) - t0, None if b is None or s is None else max((b + s) / 2, 0.0) / 1e4) for t, b, s in samples)
    if not sm:
        return np.full(n, np.nan), np.zeros(n, bool)
    good = [x for _, x in sm if x is not None]
    mid = float(np.median(good)) if good else thin
    i = np.arange(n)
    ms = np.array([m for m, _ in sm])
    hv = np.array([thin if x is None else x for _, x in sm])
    ok = np.array([x is not None for _, x in sm])
    p = np.searchsorted(ms, i, side="right") - 1                        # 直前（同じ分を含む）
    q = np.minimum(p + 1, len(ms) - 1)                                  # 直後
    near_p = (p >= 0) & (i - ms[np.maximum(p, 0)] <= lim)
    near_q = (p + 1 < len(ms)) & (ms[q] - i <= lim)
    a = np.where(near_p, hv[np.maximum(p, 0)], -1.0)
    b = np.where(near_q, hv[q], -1.0)
    w = np.maximum(a, b)
    hs = np.where(w >= 0, w, mid)
    can = np.where(near_p, ok[np.maximum(p, 0)], np.where(near_q, ok[q], bool(good)))
    return hs, can


def episodes(w, w_in, out_ratio):
    """風のかたまり: (始まり, 終わり, 向き, 始まりの風)。終わり = 弱まったと分かった分。終わっていなければ len(w)。"""
    a = np.where(np.isfinite(w), w, 0.0)
    n, lim = len(a), w_in * out_ratio
    hot = np.flatnonzero(np.abs(a) >= w_in)
    if not len(hot):
        return []
    low = {1: np.flatnonzero(a < lim), -1: np.flatnonzero(-a < lim)}
    out, p = [], 0
    while p < len(hot):
        s = int(hot[p])
        sg = 1 if a[s] > 0 else -1
        q = np.searchsorted(low[sg], s)
        e = int(low[sg][q]) if q < len(low[sg]) else n
        out.append((s, e, sg, float(a[s])))
        p = np.searchsorted(hot, e)                                     # 終わった分に、反対向きが始まっていることもある
    return out
