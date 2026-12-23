# 時計の役。記録が終わるたびに、12分待ってから次の記録を呼ぶ。4時間おきのまとめも、ここから呼ぶ。標準ライブラリだけで動く。
#   GitHub の定期実行（schedule）だけには頼れない: 2026-12-23 に登録した時、70分・5回の枠で1回も始まらなかった。
#   待つのは GitHub の「Wait timer」（環境 wait-12min の設定）。待っている間はコンピューターを使わない。動く回数は、もとの予定（15分おき）と同じ。
#   手動・schedule・コードの変更で記録が重なっても、続きを呼ぶのは一番新しい1つだけ。
#   途切れにくくする工夫: 通信の不調は5分ほどやり直す。呼んだ記録が本当に作られたかまで見る。それでもだめなら、もう12分待って、もう一度だけ呼ぶ（collect.yml の again）。
import datetime
import json
import time
import urllib.error
import urllib.parse
import urllib.request

GAP_S = 10 * 60                                             # 前の記録の始まりから、これより早くは呼ばない（Wait timer が無い時に、休みなく回り続けないように）
SETTLE_S, SETTLE_OFF_S = 4 * 3600, (2 * 60 + 27) * 60       # まとめは 02:27 UTC から4時間おき（settle.yml の cron と同じ）
DEAD = ("cancelled", "skipped", "startup_failure")          # 続きを呼ばずに終わった実行
LOOK_S = (3, 7, 10, 20, 20)                                 # 呼んだ記録が作られたかを、この間をあけて見る（秒）


class ApiError(Exception):
    pass


class Api:
    """GitHub の API。このリポジトリの Actions を見る・動かすだけに使う。"""

    def __init__(self, repo, token, url="https://api.github.com", sleep=time.sleep):
        self.base, self.sleep = f"{url}/repos/{repo}", sleep
        self.head = {"Accept": "application/vnd.github+json", "Content-Type": "application/json", "User-Agent": "oikaze", "Authorization": f"Bearer {token}"}

    def call(self, path, body=None, tries=8):
        """body があれば POST。通信の不調は、間をあけてやり直す。"""
        for k in range(tries):
            try:
                q = urllib.request.Request(self.base + path, None if body is None else json.dumps(body).encode(), self.head)
                with urllib.request.urlopen(q, timeout=30) as r:
                    return json.loads(r.read() or b"{}")
            except urllib.error.HTTPError as e:
                msg = f"HTTP {e.code} " + e.read()[:300].decode("utf-8", "replace")
                if e.code < 500 and e.code not in (408, 429):
                    break                                   # 頼み方か権限の問題。やり直しても同じ
            except (OSError, ValueError) as e:
                msg = f"{type(e).__name__}: {e}"
            if k < tries - 1:
                self.sleep(10 * (k + 1))
        raise ApiError(f"{path.split('?')[0]}: {msg}")


def sec(s):
    return datetime.datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()


def newer(runs, n):
    """n 番より新しくて、続きを呼ぶはずの記録があるか。"""
    return any(r["run_number"] > n and r["conclusion"] not in DEAD for r in runs)


def plan(now, me, runs, settles):
    """me: この実行。runs・settles: 記録とまとめの、最近の実行。戻り値 (次の記録を呼ぶか, まとめを呼ぶか, 呼ばない理由)。"""
    if newer(runs, me["run_number"]):
        return False, False, "もっと新しい記録があるので、続きはそちらに任せます。"
    if now - sec(me["run_started_at"]) < GAP_S:
        return False, False, "待ち時間がまだ設定されていないので、次は呼びません（Settings → Environments → wait-12min の Wait timer を 12 にすると、15分おきに続きます）。"
    slot = (now - SETTLE_OFF_S) // SETTLE_S * SETTLE_S + SETTLE_OFF_S
    return True, all(sec(r["created_at"]) < slot for r in settles if r["conclusion"] not in DEAD), ""


def recent(api, f, ref):
    return api.call(f"/actions/workflows/{f}/runs?branch={urllib.parse.quote(ref, safe='')}&per_page=20")["workflow_runs"]


def start(api, f, ref):
    api.call(f"/actions/workflows/{f}/dispatches", dict(ref=ref))


def hand_over(api, ref, n):
    """次の記録を呼んで、本当に作られたところまで見る。受け付けられたのに作られなければ、呼び直す。"""
    for _ in range(3):
        start(api, "collect.yml", ref)
        for s in LOOK_S:
            api.sleep(s)
            if newer(recent(api, "collect.yml", ref), n):
                return
    raise ApiError("次の記録を呼びましたが、作られません。")


def run(api, run_id, now):
    """次を呼ぶ。戻り値は、したことの並び。"""
    me = api.call(f"/actions/runs/{run_id}")
    ref = me["head_branch"]
    go, sum_up, why = plan(now, me, recent(api, "collect.yml", ref), recent(api, "settle.yml", ref))
    out = [why] if why else []
    for on, ja, call in ((go, "次の記録", lambda: hand_over(api, ref, me["run_number"])), (sum_up, "まとめ", lambda: start(api, "settle.yml", ref))):
        if on:
            try:
                call()
                out.append(f"{ja}を呼びました。")
            except ApiError as e:
                if "disabled" not in str(e):
                    raise
                out.append(f"{ja}は、Actions の画面で止められているので、呼びません。")
    return out
