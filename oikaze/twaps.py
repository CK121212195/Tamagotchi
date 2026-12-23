# TWAP の一覧（Hypurrscan）と、人ごとの履歴（Hyperliquid の twapHistory）を、同じ形にそろえる。
#   確かめた事実（2026-12-23）: 一覧の「終わった」印（ended）は当てにならない。印の無いもののうち23%は、履歴ではもう終わっていた。
#   だから印は「履歴を見に行くきっかけ」にだけ使い、始まりと終わりは必ず履歴の時刻を使う。
import hashlib
from dataclasses import dataclass, field

from .market import fnum

ENDED = ("finished", "terminated", "stopped", "error")


@dataclass
class Twap:
    key: str
    coin: str
    sign: int               # +1 買い / -1 売り
    sz: float               # 予定の数量（枚）
    minutes: float          # 予定の長さ
    t_start: int            # 動き出した時刻（ms）
    t_end: int = 0          # 途中で終わった・完了した時刻（ms）。0 = まだ
    status: str = ""
    stop_px: float = 0.0    # 0 = 上限・下限なし
    waiting: bool = False   # 値段の条件を待っている
    px: float = 0.0         # 初めて見た時の値段
    r24: float = 0.0        # 24時間の平均の売買代金に対する割合
    flag: bool = False      # 一覧の「終わった」印（当てにならない）
    user: str = ""          # 公開アドレス。履歴を確かめるためだけに使い、記録には残さない
    exec_sz: float = 0.0

    @property
    def t_sched(self):
        return int(self.t_start + self.minutes * 60000)

    @property
    def dud(self):
        """出した直後に止まって、1度も動かなかったもの（残高が足りない時など。確認した日は、記録した588本のうち467本がこれだった）。"""
        return self.t_end > 0 and self.status != "lost" and self.t_end - self.t_start < 60000

    def per_min(self, px):
        return self.sz * px / self.minutes if self.minutes > 0 else 0.0


def make_key(coin, sign, sz, minutes, t):
    """TWAP を見分けるための短い印。人の番号は入れない。"""
    return hashlib.blake2s(f"{coin}|{sign}|{sz:.12g}|{minutes:g}|{t}".encode(), digest_size=6).hexdigest()


def _ms(x):
    """秒でもミリ秒でも受ける（履歴の time は秒、state.timestamp はミリ秒）。"""
    v = fnum(x)
    return int(v * 1000) if 0 < v < 1e11 else int(v)


def from_list(entries, market):
    """一覧の1件ずつを Twap に。戻り値 (並び, 数えたもの)。"""
    out, st = {}, dict(n=len(entries), unknown=0, bad=0)
    for e in entries:
        try:
            a = e["action"]["twap"]
            sz, m, t = fnum(a["s"]), fnum(a["m"]), _ms(e["time"])
            if sz <= 0 or m <= 0 or t <= 0 or e.get("error"):       # error = 注文そのものが受け付けられなかった
                st["bad"] += 1
                continue
            c = market.by_aid.get(int(a["a"]))
            if c is None:                                           # 予測市場など
                st["unknown"] += 1
                continue
            d = e["action"].get("details") or {}
            sg = 1 if a["b"] else -1
            k = make_key(c.name, sg, sz, m, t)
            x = Twap(k, c.name, sg, sz, m, t, stop_px=fnum(d.get("s")), waiting=bool(d.get("t")), px=c.mid,
                     r24=0.0, flag=bool(e.get("ended")), user=str(e.get("user", "")).lower())
            if k in out:                                            # 同じ瞬間に同じ注文が2つ: 印が付いていない方を残す
                x.flag = x.flag and out[k].flag
            out[k] = x
        except (KeyError, TypeError, ValueError, AttributeError):
            st["bad"] += 1
    return list(out.values()), st


@dataclass
class Hist:
    """履歴の1本。履歴は「動き出した」「終わった」などの記録が別々の行で来るので、1本にまとめたもの。"""
    coin: str
    sign: int
    sz: float
    minutes: float
    stamps: set = field(default_factory=set)        # state.timestamp（ms）。一覧の time と同じ値になる
    t_act: int = 0
    t_end: int = 0
    status: str = ""
    exec_sz: float = 0.0
    trig: bool = False
    stop_px: float = 0.0

    @property
    def t_start(self):
        """値段の条件つきは、動き出した記録の時刻。条件なしは、出した時刻。"""
        return self.t_act if self.trig else (min(self.stamps) if self.stamps else self.t_act)

    @property
    def state(self):
        return "end" if self.t_end else ("wait" if self.trig and not self.t_act else "live")

    @property
    def part(self):
        return round(self.exec_sz / self.sz, 4) if self.sz > 0 else 0.0


def history(items):
    g = {}
    for it in items if isinstance(items, list) else []:
        try:
            s = it["state"]
            tid = it.get("twapId")
            k = f"id{tid}" if tid is not None else f"{s['coin']}|{s['side']}|{s['sz']}|{s['timestamp']}"
            g.setdefault(k, []).append((_ms(it["time"]), str(it["status"]["status"]), s))
        except (KeyError, TypeError):
            continue
    out = []
    for rows in g.values():
        rows.sort(key=lambda r: r[0])
        s = rows[-1][2]
        sz, m = fnum(s.get("sz")), fnum(s.get("minutes"))
        if sz <= 0 or m <= 0:
            continue
        act = [t for t, st, _ in rows if st == "activated"]
        end = [(t, st) for t, st, _ in rows if st in ENDED]
        out.append(Hist(str(s.get("coin")), 1 if s.get("side") == "B" else -1, sz, m, {_ms(r[2].get("timestamp")) for r in rows},
                        act[0] if act else 0, end[-1][0] if end else 0, end[-1][1] if end else rows[-1][1],
                        max(fnum(r[2].get("executedSz")) for r in rows),
                        bool(s.get("trigger")) or any(st == "waitingForTrigger" for _, st, _ in rows), fnum(s.get("stopPx"))))
    return out


def find(x, hist):
    """一覧の1本に当たる履歴。同じ人が似た注文をたくさん出すので、時刻は1秒以内の一致で照合する。"""
    best = None
    for h in hist:
        if h.coin == x.coin and h.sign == x.sign and abs(h.sz - x.sz) <= 1e-6 * max(h.sz, x.sz) and h.stamps:
            d = min(abs(s - x.t_start) for s in h.stamps)
            if d <= 1000 and (best is None or d < best[0]):
                best = (d, h)
    return best[1] if best else None


def cancel_stats(tw):
    """終わりが分かっている本数と、そのうち予定より前に終わった本数。"""
    done = [x for x in tw if x.t_end or x.status == "over"]
    return len(done), sum(0 < x.t_end < x.t_sched - 90000 for x in done)            # 90秒以内の早終わりは、予定どおりとみなす
