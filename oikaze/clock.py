# 時計の役。記録が終わるたびに、12分待ってから次の記録を呼ぶ。4時間おきのまとめも、ここから呼ぶ。標準ライブラリだけで動く。
#   GitHub の定期実行（schedule）だけには頼れない: 2026-12-23 に登録した時、70分・5回の枠で1回も始まらなかった。
#   待つのは GitHub の「Wait timer」（環境 wait-12min の設定）。待っている間はコンピューターを使わない。動く回数は、もとの予定（15分おき）と同じ。
#   手動・schedule・コードの変更で記録が重なっても、続きを呼ぶのは一番新しい1つだけ。
import datetime
import json
import time
import urllib.error
import urllib.parse
import urllib.request

GAP_S = 10 * 60                                             # 前の記録の始まりから、これより早くは呼ばない（Wait timer が無い時に、休みなく回り続けないように）
SETTLE_S, SETTLE_OFF_S = 4 * 3600, (2 * 60 + 27) * 60       # まとめは 02:27 UTC から4時間おき（settle.yml の cron と同じ）
DEAD = ("cancelled", "skipped", "startup_failure")          # 続きを呼ばずに終わった実行


class ApiError(Exception):
    pass


class Api:
    """GitHub の API。このリポジトリの Actions を見る・動かすだけに使う。"""

    def __init__(self, repo, token, url="https://api.github.com", sleep=time.sleep):
        self.base, self.sleep = f"{url}/repos/{repo}", sleep
        self.head = {"Accept": "application/vnd.github+json", "Content-Type": "application/json", "User-Agent": "oikaze", "Authorization": f"Bearer {token}"}

    def call(self, path, body=None, tries=5):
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


def plan(now, me, runs, settles):
    """me: この実行。runs・settles: 記録とまとめの、最近の実行。戻り値 (次の記録を呼ぶか, まとめを呼ぶか, 呼ばない理由)。"""
    if any(r["run_number"] > me["run_number"] and r["conclusion"] not in DEAD for r in runs):
        return False, False, "もっと新しい記録があるので、続きはそちらに任せます。"
    if now - sec(me["run_started_at"]) < GAP_S:
        return False, False, "待ち時間がまだ設定されていないので、次は呼びません（Settings → Environments → wait-12min の Wait timer を 12 にすると、15分おきに続きます）。"
    slot = (now - SETTLE_OFF_S) // SETTLE_S * SETTLE_S + SETTLE_OFF_S
    return True, all(sec(r["created_at"]) < slot for r in settles if r["conclusion"] not in DEAD), ""


def run(api, run_id, now):
    """次を呼ぶ。戻り値は、したことの並び。"""
    me = api.call(f"/actions/runs/{run_id}")
    ref = me["head_branch"]
    runs, settles = (api.call(f"/actions/workflows/{f}/runs?branch={urllib.parse.quote(ref, safe='')}&per_page=20")["workflow_runs"] for f in ("collect.yml", "settle.yml"))
    go, sum_up, why = plan(now, me, runs, settles)
    out = [why] if why else []
    for f, on, ja in (("collect.yml", go, "次の記録"), ("settle.yml", sum_up, "まとめ")):
        if on:
            try:
                api.call(f"/actions/workflows/{f}/dispatches", dict(ref=ref))
                out.append(f"{ja}を呼びました。")
            except ApiError as e:
                if "disabled" not in str(e):
                    raise
                out.append(f"{ja}は、Actions の画面で止められているので、呼びません。")
    return out
