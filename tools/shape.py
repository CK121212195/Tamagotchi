"""本物の API の「形」と「量」だけを調べる一度きりの道具。

損益は計算しない（事前登録より先に結果を見ないため）。人の番号（アドレス）と hash は出力しない。
"""
import collections
import gzip
import json
import statistics as st
import sys
import time
import urllib.error
import urllib.request

HL = "https://api.hyperliquid.xyz/info"
TW = "https://api.hypurrscan.io/twap/*"
UA = "Oikaze/1.0 (personal research; read-only)"
ORIGIN = "https://ck121212195.github.io"
OUT = {}


def call(url, body=None, headers=None, tries=3):
    h = {"User-Agent": UA, "Accept": "application/json", "Accept-Encoding": "gzip", "Origin": ORIGIN}
    h.update(headers or {})
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        h["Content-Type"] = "application/json"
    last = None
    for k in range(tries):
        t = time.time()
        try:
            with urllib.request.urlopen(urllib.request.Request(url, data=data, headers=h), timeout=30) as r:
                raw = r.read()
                hd = {k.lower(): v for k, v in r.headers.items()}
                n = len(raw)
                if hd.get("content-encoding") == "gzip":
                    raw = gzip.decompress(raw)
                return json.loads(raw), dict(ms=round((time.time() - t) * 1000), kb=round(n / 1024, 1), status=r.status, hd=hd)
        except urllib.error.HTTPError as e:
            last = f"HTTP {e.code} {e.read()[:300]!r} headers={dict(list(e.headers.items())[:12])}"
        except Exception as e:
            last = f"{type(e).__name__}: {e}"
        time.sleep(2 * (k + 1))
    return None, dict(error=last)


def section(name):
    def deco(f):
        print(f"\n===== {name}")
        try:
            OUT[name] = f()
        except Exception as e:
            OUT[name] = dict(error=f"{type(e).__name__}: {e}")
        print(json.dumps(OUT[name], ensure_ascii=False, indent=1)[:6000])
        return f
    return deco


def q(v, ps=(0, .05, .1, .25, .5, .75, .9, .95, 1)):
    v = sorted(v)
    return {f"p{int(p * 100)}": round(v[min(int(p * (len(v) - 1) + .5), len(v) - 1)], 4) for p in ps} if v else {}


def f(x, d=0.0):
    try:
        return float(x)
    except (TypeError, ValueError):
        return d


def mask(o):
    if isinstance(o, dict):
        return {k: ("***" if k in ("user", "hash", "cloid", "twapHash") else mask(v)) for k, v in o.items()}
    if isinstance(o, list):
        return [mask(x) for x in o[:3]]
    if isinstance(o, str) and o.startswith("0x") and len(o) > 20:
        return "***"
    return o


HDR = ("server", "cf-ray", "cf-cache-status", "cache-control", "access-control-allow-origin", "x-cache", "via", "content-type", "date", "x-ratelimit-remaining")
C = {}


@section("dexs")
def _():
    r, m = call(HL, {"type": "perpDexs"})
    if r is None:
        return m
    C["dexs"] = r
    return dict(meta={k: v for k, v in m.items() if k != "hd"}, headers={k: m["hd"].get(k) for k in HDR if k in m["hd"]}, n=len(r), names=[None if d is None else d.get("name") for d in r],
                keys=sorted({k for d in r if d for k in d}), scale=[None if d is None else d.get("deployerFeeScale") for d in r],
                sample={k: (v if len(str(v)) < 200 else str(v)[:200]) for k, v in mask(r[1] or {}).items()} if len(r) > 1 else None)


COINS = {}


@section("perp_ctxs")
def _():
    out = {}
    for i, d in enumerate(C["dexs"]):
        name = "" if d is None else d["name"]
        body = {"type": "metaAndAssetCtxs"}
        if i:
            body["dex"] = name
        r, m = call(HL, body)
        if r is None:
            out[name or "main"] = m
            continue
        uni, ctx = r[0]["universe"], r[1]
        vols = [f(x.get("dayNtlVlm")) for x in ctx]
        for j, (u, x) in enumerate(zip(uni, ctx)):
            aid = j if i == 0 else 100000 + i * 10000 + j
            COINS[aid] = dict(name=u["name"], kind="perp" if i == 0 else "hip3", vol=f(x.get("dayNtlVlm")), mid=f(x.get("midPx")) or f(x.get("markPx")), imp=x.get("impactPxs"), dl=bool(u.get("isDelisted")))
        o = dict(n=len(uni), n_ctx=len(ctx), delisted=sum(bool(u.get("isDelisted")) for u in uni), n_vol=sum(v > 0 for v in vols), vol_sum=round(sum(vols)), ms=m["ms"], kb=m["kb"],
                 ukeys=dict(collections.Counter(k for u in uni for k in u)), growth=dict(collections.Counter(str(u.get("growthMode")) for u in uni)), names=[u["name"] for u in uni][:6])
        if i <= 1:
            o["ctx_keys"] = sorted(ctx[0])
            o["sample_u"], o["sample_ctx"] = uni[0], ctx[0]
            o["meta_keys"] = sorted(r[0])
        out[name or "main"] = o
    return out


@section("spot_ctxs")
def _():
    r, m = call(HL, {"type": "spotMetaAndAssetCtxs"})
    if r is None:
        return m
    meta, ctx = r
    by = {x.get("coin"): x for x in ctx}
    tok = {t["index"]: t["name"] for t in meta["tokens"]}
    for u in meta["universe"]:
        x = by.get(u["name"], {})
        COINS[10000 + u["index"]] = dict(name=u["name"], kind="spot", vol=f(x.get("dayNtlVlm")), mid=f(x.get("midPx")) or f(x.get("markPx")), imp=None, dl=False, pair="/".join(tok.get(i, "?") for i in u["tokens"]))
    return dict(ms=m["ms"], kb=m["kb"], n=len(meta["universe"]), n_ctx=len(ctx), missing=sum(u["name"] not in by for u in meta["universe"]), sample_u=meta["universe"][:2], sample_ctx=ctx[:1],
                top=sorted([(round(c["vol"]), c["name"], c["pair"]) for c in COINS.values() if c["kind"] == "spot"], reverse=True)[:12], n_vol=sum(c["vol"] > 0 for c in COINS.values() if c["kind"] == "spot"))


LIST = []


@section("twap_list")
def _():
    r, m = call(TW)
    if r is None:
        return m
    now = time.time() * 1000
    LIST.extend(r)
    ks = collections.Counter(tuple(sorted(e)) for e in r)
    tk = collections.Counter(tuple(sorted(e.get("action", {}).get("twap", {}))) for e in r)
    dk = collections.Counter(json.dumps({k: type(v).__name__ for k, v in (e.get("action", {}).get("details") or {}).items()}, sort_keys=True) for e in r)
    ms = [f(e["time"]) for e in r]
    mins = [f(e["action"]["twap"]["m"]) for e in r]
    left = [(t + mm * 60000 - now) / 60000 for t, mm in zip(ms, mins)]
    aid = [int(e["action"]["twap"]["a"]) for e in r]
    kind = collections.Counter("unknown" if a not in COINS else COINS[a]["kind"] for a in aid)
    err = [e for e in r if e.get("error")]
    end = [e for e in r if e.get("ended")]
    return dict(meta={k: v for k, v in m.items() if k != "hd"}, headers={k: m["hd"].get(k) for k in HDR if k in m["hd"]}, n=len(r), entry_keys=[[list(k), v] for k, v in ks.most_common(5)], twap_keys=[[list(k), v] for k, v in tk.most_common(5)],
                details=[[k, v] for k, v in dk.most_common(6)], ended=dict(collections.Counter(str(e.get("ended")) for e in r)), error=dict(collections.Counter(str(e.get("error"))[:60] for e in r)),
                age_h=q([(now - t) / 3600000 for t in ms]), minutes=q(mins), minutes_top=collections.Counter(mins).most_common(15), left_min=q(left), n_past_sched=sum(x < 0 for x in left),
                n_over24h_old=sum(now - t > 86400000 for t in ms), users=len({e["user"] for e in r}), per_user=q(list(collections.Counter(e["user"] for e in r).values())), kind=dict(kind), unknown_ids=sorted({a for a in aid if a not in COINS})[:12],
                trig=sum(bool(e["action"]["twap"].get("t")) for e in r), samples=[mask(e) for e in (r[:2] + end[:2] + err[:2])], long=sum(x > 1440 for x in mins))


@section("twap_size_vs_volume")
def _():
    now = time.time() * 1000
    rat, coins = [], collections.defaultdict(list)
    for e in LIST:
        a = e["action"]["twap"]
        c = COINS.get(int(a["a"]))
        if not c or c["mid"] <= 0 or e.get("error"):
            continue
        ntl = f(a["s"]) * c["mid"]
        base = c["vol"] / 1440
        if base < 100 or ntl < 5000 or f(a["m"]) <= 0:
            continue
        r = ntl / f(a["m"]) / base
        rat.append(r)
        coins[c["name"]].append((r, c["kind"], bool(e.get("ended")), e["user"]))
    out = dict(n=len(rat), ratio=q(rat))
    for th in (.02, .05, .1, .2, .5, 1.0):
        s = {k: v for k, v in coins.items() if max(x[0] for x in v) >= th}
        out[f"coins>={th}"] = dict(n=len(s), kind=dict(collections.Counter(v[0][1] for v in s.values())), twaps=sum(x[0] >= th for v in coins.values() for x in v), users=len({x[3] for v in coins.values() for x in v if x[0] >= th}))
    out["ok_base_coins"] = dict(collections.Counter(c["kind"] for c in COINS.values() if c["vol"] / 1440 >= 100))
    return out


@section("twap_history")
def _():
    now = time.time() * 1000
    users = list(dict.fromkeys(e["user"] for e in LIST if e.get("ended")))[:6] + list(dict.fromkeys(e["user"] for e in LIST if not e.get("ended")))[:6]
    cnt = collections.Counter(e["user"] for e in LIST)
    users += [u for u, _ in cnt.most_common(2)]
    out, cmp, stat, keys, skeys, smp = [], [], collections.Counter(), collections.Counter(), collections.Counter(), []
    nm = {c["name"]: a for a, c in COINS.items()}
    for u in dict.fromkeys(users):
        r, m = call(HL, {"type": "twapHistory", "user": u})
        if r is None:
            out.append(m)
            continue
        ts = [f(x["time"]) for x in r]
        out.append(dict(n=len(r), ms=m["ms"], kb=m["kb"], old_days=round((now / 1000 - min(ts)) / 86400, 1) if ts and max(ts) < 1e11 else (round((now - min(ts)) / 86400000, 1) if ts else None), n_in_list=cnt[u]))
        for x in r:
            keys[tuple(sorted(x))] += 1
            skeys[tuple(sorted(x["state"]))] += 1
            stat[json.dumps(x["status"].get("status"))] += 1
        if len(smp) < 4 and r:
            smp += [mask(x) for x in r[:2]]
        g = collections.defaultdict(list)
        for x in r:
            g[x.get("twapId")].append(x)
        for e in LIST:
            if e["user"] != u or e.get("error"):
                continue
            a = e["action"]["twap"]
            coin = COINS.get(int(a["a"]), {}).get("name")
            hit = None
            for tid, xs in g.items():
                s = xs[0]["state"]
                if s["coin"] == coin and (s["side"] == "B") == a["b"] and abs(f(s["sz"]) - f(a["s"])) <= 1e-6 * max(f(a["s"]), 1e-9) and abs(f(s["timestamp"]) - e["time"]) < 120000:
                    hit = xs
                    break
            if hit is None:
                cmp.append(dict(found=False, ended=e.get("ended"), m=a["m"], age_min=round((now - e["time"]) / 60000, 1)))
            else:
                sts = [(x["status"].get("status"), round(((f(x["time"]) * (1000 if f(x["time"]) < 1e11 else 1)) - e["time"]) / 60000, 2)) for x in hit]
                cmp.append(dict(found=True, ended=e.get("ended"), m=a["m"], age_min=round((now - e["time"]) / 60000, 1), dt_ms=f(hit[0]["state"]["timestamp"]) - e["time"], hist=sts,
                                exec=round(max(f(x["state"].get("executedSz")) for x in hit) / max(f(a["s"]), 1e-12), 3)))
    return dict(users=out, keys=[[list(k), v] for k, v in keys.items()], state_keys=[[list(k), v] for k, v in skeys.items()], status=dict(stat), samples=smp, compare=cmp[:60])


@section("candles")
def _():
    now = int(time.time() * 1000)
    hip = sorted([c for c in COINS.values() if c["kind"] == "hip3"], key=lambda c: -c["vol"])
    sp = sorted([c for c in COINS.values() if c["kind"] == "spot"], key=lambda c: -c["vol"])
    pick = ["BTC"] + [c["name"] for c in (hip[0], hip[min(40, len(hip) - 1)], sp[0], sp[min(12, len(sp) - 1)])]
    out = {}
    for n in pick:
        for hrs in ((80, 6) if n == "BTC" else (80,)):
            r, m = call(HL, {"type": "candleSnapshot", "req": {"coin": n, "interval": "1m", "startTime": now - hrs * 3600000, "endTime": now}})
            if not isinstance(r, list) or not r:
                out[f"{n}/{hrs}h"] = dict(m if r is None else m, empty=True, hd=None)
                continue
            t = [x["t"] for x in r]
            d = collections.Counter((b - a) // 60000 for a, b in zip(t, t[1:]))
            out[f"{n}/{hrs}h"] = dict(n=len(r), first_h=round((now - t[0]) / 3600000, 2), last_min=round((now - t[-1]) / 60000, 2), ms=m["ms"], kb=m["kb"], gaps=dict(d.most_common(5)), zero_vol=sum(f(x["v"]) == 0 for x in r), sample=r[0])
    return out


@section("books")
def _():
    hip = sorted([c for c in COINS.values() if c["kind"] == "hip3"], key=lambda c: -c["vol"])
    pick = ["BTC"] + [hip[i]["name"] for i in (0, 20, 60, 100) if i < len(hip)]
    out = {}
    for n in pick:
        r, m = call(HL, {"type": "l2Book", "coin": n})
        if r is None:
            out[n] = m
            continue
        lv = r["levels"]
        b, a = f(lv[0][0]["px"]), f(lv[1][0]["px"])
        dep = [sum(f(x["px"]) * f(x["sz"]) for x in s) for s in lv]
        out[n] = dict(keys=sorted(r), nlev=[len(lv[0]), len(lv[1])], hs_bp=round((a - b) / (a + b) * 1e4, 3), depth_usd=[round(x) for x in dep], ms=m["ms"], skew_ms=round(time.time() * 1000 - f(r.get("time"))), cors=m["hd"].get("access-control-allow-origin"))
    return out


@section("mids")
def _():
    r, m = call(HL, {"type": "allMids"})
    d = next((x["name"] for x in C["dexs"] if x), None)
    r2, m2 = call(HL, {"type": "allMids", "dex": d})
    return dict(n=len(r or {}), ms=m.get("ms"), kinds=dict(collections.Counter("@" if k.startswith("@") else "/" if "/" in k else "#" if k.startswith("#") else ":" if ":" in k else "perp" for k in (r or {}))), dex=d, dex_n=len(r2 or {}), dex_sample=list((r2 or {}).items())[:3])


with open(sys.argv[1] if len(sys.argv) > 1 else "shape.json", "w", encoding="utf-8") as h:
    json.dump(OUT, h, ensure_ascii=False, indent=1)
txt = json.dumps(OUT)
assert not any(e["user"] in txt for e in LIST), "人の番号が出力に混ざっている"
print("\n書き出しました")
