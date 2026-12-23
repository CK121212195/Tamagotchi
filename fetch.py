# Hyperliquid の公開 API から、過去の日足と資金調達料を1回だけ集める。注文の口にはつながない。鍵も使わない。標準ライブラリだけで動く。
#   want.json が {"stage": "candles"} なら、全部の銘柄（上場廃止も含む）の日足
#   want.json が {"stage": "funding", "ranges": [[銘柄, はじめ(ミリ秒), おわり(ミリ秒)], ...]} なら、その範囲の資金調達料
import collections
import gzip
import hashlib
import json
import os
import sys
import time
import urllib.error
import urllib.request

URL = os.environ.get("HL_URL", "https://api.hyperliquid.xyz/info")
PER_MIN = float(os.environ.get("WEIGHT_PER_MIN", "800"))         # 取引所の決まりは 1200
START = 1672531200000                                            # 2023-01-01
used = collections.deque()


def take(w):
    while sum(x for _, x in used) + w > max(PER_MIN, w):
        time.sleep(0.2)
        while used and used[0][0] < time.time() - 60:
            used.popleft()
    used.append((time.time(), w))


def info(body, weight, per_items=0, tries=6):
    last = ""
    for k in range(tries):
        take(weight)
        try:
            r = urllib.request.Request(URL, data=json.dumps(body).encode(), headers={"Content-Type": "application/json", "User-Agent": "read-only research"})
            with urllib.request.urlopen(r, timeout=40) as f:
                res = json.loads(f.read())
            if per_items and isinstance(res, list):
                used.append((time.time(), len(res) // per_items))
            return res
        except urllib.error.HTTPError as e:
            last = f"HTTP {e.code}"
            time.sleep(20 * (k + 1) if e.code == 429 else 3 * (k + 1))
        except (OSError, ValueError) as e:
            last = f"{type(e).__name__}: {e}"
            time.sleep(3 * (k + 1))
    raise RuntimeError(f"{body.get('type')} {body.get('coin') or (body.get('req') or {}).get('coin') or ''}: {last}")


def save(name, obj):
    os.makedirs("out", exist_ok=True)
    raw = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode()
    with open(f"out/{name}", "wb") as f:
        f.write(gzip.compress(raw, 9, mtime=0) if name.endswith(".gz") else raw)
    return {"bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}


def candles():
    now = int(time.time() * 1000)
    meta = info({"type": "metaAndAssetCtxs"}, 20)
    names = [u["name"] for u in meta[0]["universe"]]
    out, empty = {}, []
    for k, n in enumerate(names):
        r = info({"type": "candleSnapshot", "req": {"coin": n, "interval": "1d", "startTime": START, "endTime": now}}, 20, 60)
        out[n] = [[x["t"], x["o"], x["h"], x["l"], x["c"], x["v"], x["n"]] for x in r]
        if not r:
            empty.append(n)
        if (k + 1) % 20 == 0:
            print(f"{k + 1}/{len(names)}", flush=True)
    m = {"stage": "candles", "asked_at_ms": now, "coins": len(names), "delisted": sum(bool(u.get("isDelisted")) for u in meta[0]["universe"]), "empty": empty,
         "bars": sum(len(v) for v in out.values()), "meta.json": save("meta.json", meta), "candles_1d.json.gz": save("candles_1d.json.gz", out)}
    save("manifest_candles.json", m)
    print(json.dumps(m, ensure_ascii=False, indent=1))


def funding(ranges):
    out, short = [], []
    for k, (n, a, b) in enumerate(ranges):
        got, t = [], int(a)
        for _ in range(200):
            r = info({"type": "fundingHistory", "coin": n, "startTime": t, "endTime": int(b)}, 20, 20)
            got += [[x["time"], x["fundingRate"]] for x in r]
            if len(r) < 500:
                break
            t = int(r[-1]["time"]) + 1
        out.append([n, int(a), int(b), got])
        if len(got) < 0.9 * (b - a) / 3600000:
            short.append([n, int(a), int(b), len(got)])
        if (k + 1) % 20 == 0:
            print(f"{k + 1}/{len(ranges)}", flush=True)
    m = {"stage": "funding", "asked_at_ms": int(time.time() * 1000), "ranges": len(ranges), "rows": sum(len(x[3]) for x in out), "short": short, "funding.json.gz": save("funding.json.gz", out)}
    save("manifest_funding.json", m)
    print(json.dumps(m, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    want = json.load(open("want.json", encoding="utf-8"))
    t0 = time.time()
    candles() if want["stage"] == "candles" else funding(want["ranges"])
    print(f"{(time.time() - t0) / 60:.1f} 分")
    sys.exit(0)
