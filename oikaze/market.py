# 銘柄の一覧と、銘柄ごとの費用。
#   番号の決まり（公式の Asset IDs）: 主な無期限 = 並び順、HIP-3 = 100000 + 取引所の番号×10000 + 並び順、現物 = 10000 + spot の番号
#   手数料の決まり（公式の Fees の式）: HIP-3 は deployerFeeScale が 1 未満なら ×(1+scale)、1 以上なら ×(scale×2)。growth mode は ×0.1
from dataclasses import dataclass, field

STABLES = {"USDC", "USDT", "USDT0", "USDH", "USDE", "USDHL", "FEUSD", "USDXL"}
KIND_JA = {"perp": "主な無期限", "hip3": "HIP-3", "spot": "現物"}


@dataclass
class Coin:
    name: str               # API で使う名前（BTC、xyz:NVDA、@107 など）
    aid: int
    kind: str               # perp / hip3 / spot
    label: str = ""         # 人が読む名前（現物は HYPE/USDC など）
    taker_bp: float = 4.5
    day_ntl: float = 0.0    # 24時間の売買代金（ドル）
    mid: float = 0.0
    delisted: bool = False

    @property
    def base(self):
        """24時間の平均の、1分あたりの売買代金（ドル）。"""
        return self.day_ntl / 1440


@dataclass
class Market:
    coins: dict = field(default_factory=dict)       # name -> Coin
    by_aid: dict = field(default_factory=dict)
    problems: list = field(default_factory=list)

    def add(self, c):
        self.coins[c.name] = c
        self.by_aid[c.aid] = c


def fnum(x, default=0.0):
    try:
        v = float(x)
        return v if v == v and abs(v) != float("inf") else default
    except (TypeError, ValueError):
        return default


def hip3_fee_bp(base_bp, scale, growth):
    s = (scale + 1) if scale < 1 else scale * 2
    return base_bp * s * (0.1 if growth else 1.0)


def _is_growth(v):
    return v is True or str(v).lower() in ("enabled", "true", "on")


def _perp_coins(res, dex_index, cfg, dex_scale):
    meta, ctxs = res[0], res[1]
    out = []
    for i, u in enumerate(meta.get("universe", [])):
        x = ctxs[i] if i < len(ctxs) and isinstance(ctxs[i], dict) else {}
        mid = fnum(x.get("midPx")) or fnum(x.get("markPx"))
        fee, aid, kind = cfg["cost"]["perp_taker_bp"], i, "perp"
        if dex_index:
            aid, kind = 100000 + dex_index * 10000 + i, "hip3"
            sc = u.get("deployerFeeScale", dex_scale)
            fee = hip3_fee_bp(fee, fnum(sc, 1.0) if sc is not None else 1.0, _is_growth(u.get("growthMode")))
        name = u.get("name", f"?{i}")
        out.append(Coin(name, aid, kind, name, fee, fnum(x.get("dayNtlVlm")), mid, bool(u.get("isDelisted"))))
    return out


def load(client, cfg):
    m = Market()
    dexs = client.info({"type": "perpDexs"}, 20)
    if not isinstance(dexs, list) or not dexs:
        dexs = [None]
    for k, d in enumerate(dexs):
        body = {"type": "metaAndAssetCtxs"}
        if k:
            body["dex"] = d.get("name", "") if isinstance(d, dict) else ""
        try:
            for c in _perp_coins(client.info(body, 20), k, cfg, d.get("deployerFeeScale") if isinstance(d, dict) else None):
                m.add(c)
        except Exception as e:                      # 1つの取引所が読めなくても、ほかは続ける
            if k == 0:
                raise
            m.problems.append(f"HIP-3 の {body.get('dex')} が読めません: {e}")
    try:
        meta, ctxs = client.info({"type": "spotMetaAndAssetCtxs"}, 20)
        tok = {t.get("index"): t.get("name", "?") for t in meta.get("tokens", [])}
        by_name = {x.get("coin"): x for x in ctxs if isinstance(x, dict)}
        for u in meta.get("universe", []):
            x = by_name.get(u.get("name"), {})
            pair = [tok.get(i, "?") for i in u.get("tokens", [])]
            fee = cfg["cost"]["spot_taker_bp"]
            if len(pair) == 2 and pair[0] in STABLES and pair[1] in STABLES:
                fee *= 0.2
            m.add(Coin(u.get("name", "?"), 10000 + int(u.get("index", 0)), "spot", "/".join(pair) or "?", fee,
                       fnum(x.get("dayNtlVlm")), fnum(x.get("midPx")) or fnum(x.get("markPx"))))
    except Exception as e:
        m.problems.append(f"現物の一覧が読めません: {e}")
    return m


def walk_book(book, usd):
    """板を usd ぶん食べた時の (中値, 買いの費用bp, 売りの費用bp)。厚みが足りない側は None。板が読めなければ None。"""
    lv = book.get("levels") if isinstance(book, dict) else None
    if not lv or len(lv) < 2 or not lv[0] or not lv[1]:
        return None

    def eat(side):
        left, qty = usd, 0.0
        for x in side:
            px, sz = fnum(x.get("px")), fnum(x.get("sz"))
            if px <= 0 or sz <= 0:
                continue
            take = min(left, px * sz)
            qty += take / px
            left -= take
            if left <= 1e-9:
                return usd / qty
        return None
    bid, ask = fnum(lv[0][0].get("px")), fnum(lv[1][0].get("px"))
    if bid <= 0 or ask < bid:
        return None
    mid = (bid + ask) / 2
    buy, sell = eat(lv[1]), eat(lv[0])
    return mid, (buy / mid - 1) * 1e4 if buy else None, (1 - sell / mid) * 1e4 if sell else None
