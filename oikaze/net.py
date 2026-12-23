# 公開データを読むだけの通信。注文の口には一切つながない。標準ライブラリだけで動く。
import collections
import gzip
import json
import time
import urllib.error
import urllib.request
import zlib

UA = "Oikaze/1.0 (read-only research)"


class NetError(Exception):
    pass


class Budget:
    """直近60秒に使った重みの合計を、上限以下に保つ。429 が来たら10分間、上限を半分にする。"""

    def __init__(self, per_min, now=time.time, sleep=time.sleep):
        self.per_min = float(per_min)
        self.now, self.sleep = now, sleep
        self.q = collections.deque()
        self.slow_until = 0.0
        self.total = 0.0
        self.n429 = 0

    def limit(self):
        return self.per_min * (0.5 if self.now() < self.slow_until else 1.0)

    def used(self):
        t = self.now()
        while self.q and self.q[0][0] <= t - 60:
            self.q.popleft()
        return sum(w for _, w in self.q)

    def take(self, w):
        w = float(w)
        while self.used() + w > max(self.limit(), w):
            wait = self.q[0][0] + 60 - self.now() if self.q else 1.0
            self.sleep(min(max(wait, 0.05), 5.0))
        self.q.append((self.now(), w))
        self.total += w

    def add(self, w):
        """応答の件数で後から増える重み（待たずに足すだけ）。"""
        if w > 0:
            self.q.append((self.now(), float(w)))
            self.total += float(w)

    def penalty(self):
        self.n429 += 1
        self.slow_until = self.now() + 600


def http(url, body, timeout):
    """1回だけ読む。body があれば POST。"""
    head = {"Accept": "application/json", "Accept-Encoding": "gzip", "User-Agent": UA}
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        head["Content-Type"] = "application/json"
    with urllib.request.urlopen(urllib.request.Request(url, data=data, headers=head), timeout=timeout) as r:
        raw = r.read()
        enc = (r.headers.get("Content-Encoding") or "").lower()
    if enc == "gzip":
        raw = gzip.decompress(raw)
    elif enc == "deflate":
        raw = zlib.decompress(raw)
    return json.loads(raw)


class Client:
    def __init__(self, cfg, now=time.time, sleep=time.sleep, log=None, fetch=http):
        n = cfg["net"]
        self.hl_url, self.twap_url, self.timeout = n["hl_url"], n["twap_url"], n["timeout_s"]
        self.budget = Budget(n["weight_per_min"], now, sleep)
        self.now, self.sleep, self.fetch = now, sleep, fetch
        self.log = log or (lambda s: None)
        self.n_req = self.n_fail = 0

    def ms(self):
        return int(self.now() * 1000)

    def _go(self, url, body, weight, what, tries=4):
        last = None
        for k in range(tries):
            if weight:
                self.budget.take(weight)
            self.n_req += 1
            try:
                return self.fetch(url, body, self.timeout)
            except urllib.error.HTTPError as e:
                last = f"HTTP {e.code}"
                if e.code == 429:
                    self.budget.penalty()
                    self.log(f"  429（混みすぎ）: {what}。10分間ゆっくりにします")
                    self.sleep(10 * (k + 1))
                    continue
                if 400 <= e.code < 500 and e.code != 408:
                    try:
                        last += " " + e.read()[:200].decode("utf-8", "replace")
                    except Exception:
                        pass
                    break                                   # 頼み方が違う。やり直しても同じ
            except ValueError as e:                          # JSON でない応答
                last = f"応答が読めません: {e}"
            except (urllib.error.URLError, OSError, EOFError, zlib.error) as e:
                last = f"{type(e).__name__}: {e}"
            self.sleep(1.5 * (k + 1))
        self.n_fail += 1
        raise NetError(f"{what}: {last}")

    def info(self, body, weight=20, per_items=0):
        """Hyperliquid の info。per_items>0 なら、応答の件数÷per_items を重みに足す。"""
        res = self._go(self.hl_url, body, weight, f"info {body.get('type')}")
        if per_items and isinstance(res, list):
            self.budget.add(len(res) // per_items)
        return res

    # --- 使う口はこれだけ -------------------------------------------------
    def twap_list(self):
        """直近24時間に始まり、予定がまだ終わっていない TWAP の一覧（Hypurrscan の公開 API）。"""
        res = self._go(self.twap_url, None, 0, "TWAP の一覧")
        if not isinstance(res, list):
            raise NetError(f"TWAP の一覧の形が違います: {str(res)[:120]}")
        return res

    def twap_history(self, user):
        res = self.info({"type": "twapHistory", "user": user}, 20, 20)
        if not isinstance(res, list):
            raise NetError("TWAP の履歴の形が違います")
        return res

    def book(self, coin):
        return self.info({"type": "l2Book", "coin": coin}, 2)

    def candles(self, coin, start_ms, end_ms):
        """1分足。80時間（4800本）までなら1回で返る（2026-12-23 に確認）。切れていたら続きを取りに行く。"""
        got, lo, hi = {}, int(start_ms), int(end_ms)
        for _ in range(12):
            if hi - lo < 60000:
                break
            r = self.info({"type": "candleSnapshot", "req": {"coin": coin, "interval": "1m", "startTime": lo, "endTime": hi}}, 20, 60)
            r = r if isinstance(r, list) else []
            new = {int(x["t"]): x for x in r if int(x["t"]) not in got}
            if not new:
                break
            got.update(new)
            a, b = min(new), max(new)
            if len(r) < 400:                    # 切れていない（取引の無い分も埋めて返ってくるので、短い期間は少ない）
                break
            if b < hi - 120000 and len(r) % 500 == 0:       # きりのいい本数で切れている → 続きを
                lo = b + 60000
            elif a > lo + 60000 and len(r) % 500 == 0:      # 新しい方から返ってきた → さらに前を
                hi = a - 1
            else:
                break
        return [got[t] for t in sorted(got)]
