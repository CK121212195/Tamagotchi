# 時計の役の試験: 次の記録を呼ぶか・重なった時にどれが続けるか・止められている時・通信の不調・呼んだのに作られない時。
import datetime
import heapq
import http.server
import json
import os
import random
import re
import threading

import pytest

import run as entry
from oikaze import clock, config, net, store

import fakeworld

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DAY0 = 20000 * 86400


def iso(t):
    return datetime.datetime.fromtimestamp(t, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def job(n, t, conclusion=None):
    return dict(id=1000 + n, run_number=n, run_started_at=iso(t), created_at=iso(t), conclusion=conclusion, head_branch="main")


def test_plan():
    now = DAY0 + 6 * 3600 + 20 * 60                                                             # 06:20
    me, old = job(5, now - 14 * 60), job(4, now - 29 * 60, "success")
    fresh = [job(1, DAY0 + 2 * 3600 + 30 * 60, "success")]
    assert clock.plan(now, me, [me, old], fresh) == (True, False, "")
    assert clock.plan(now, me, [], fresh)[0]                                                    # 一覧に自分がまだ出ていなくても続ける
    assert not clock.plan(now, me, [job(6, now - 60), me, old], fresh)[0]                       # 新しい記録が動いている → 任せる
    assert not clock.plan(now, me, [job(6, now - 60, "failure"), me], fresh)[0]                 # 失敗しても、続きは呼ぶ作りになっている
    assert clock.plan(now, me, [job(6, now - 60, "cancelled"), me], fresh)[0]
    go, sum_up, why = clock.plan(now, job(5, now - 90), [], [])
    assert not go and not sum_up and "Wait timer" in why                                        # 待ち時間が無い → 呼ばない
    later = now + 600                                                                           # 06:30 = 次のまとめの時刻を過ぎた
    late = job(5, later - 14 * 60)
    assert clock.plan(later, late, [late], fresh)[1] and clock.plan(later, late, [late], [])[1]
    assert not clock.plan(later, late, [late], [job(2, later - 60)] + fresh)[1]                 # もう始まっている
    assert clock.plan(later, late, [late], [job(2, later - 60, "cancelled")] + fresh)[1]
    assert clock.sec("2026-12-23T13:00:19.000+09:00") == clock.sec("2026-12-23T04:00:19Z")


def test_same_clock_as_workflows():
    with open(os.path.join(ROOT, ".github", "workflows", "settle.yml"), encoding="utf-8") as f:
        m, h = re.search(r'cron: "(\d+) ([\d,]+) \* \* \*"', f.read()).groups()
    assert {int(x) * 3600 + int(m) * 60 for x in h.split(",")} == {clock.SETTLE_OFF_S + k * clock.SETTLE_S for k in range(6)}
    with open(os.path.join(ROOT, ".github", "workflows", "collect.yml"), encoding="utf-8") as f:
        txt = f.read()
    env = re.findall(r"name: (wait-(\d+)min)", txt)
    assert len(env) == 2 and len(set(env)) == 1                                                   # ふだんの仕事と、失敗した時のやり直し。どちらも同じだけ待つ
    assert int(env[0][1]) * 60 > clock.GAP_S and env[0][0] in "".join(clock.plan(0, job(1, 0), [], [])[2:])
    limit = [int(x) * 60 for x in re.findall(r"timeout-minutes: (\d+)", txt.split("\n  next:")[1])]
    assert len(limit) == 2 and min(limit) > 8 * 30 + sum(10 * (k + 1) for k in range(7)) + 60      # 通信のやり直しを使い切っても、時間切れにならない


def simulate(hours, wait_s, events, rng, broken=(), stuck=()):
    """小さな GitHub。events: (時刻, きっかけ)。記録は約80秒、その後 wait_s 待って plan に聞く。戻り値は、記録の始まりの時刻と、同時に待っていた数の最大。
    broken: 記録に失敗する番号。stuck: 次を呼ぶのに失敗する番号（9分ねばってだめで、もう一度 wait_s 待って、やり直す）。"""
    q, runs, settles, k, most, waiting = [], [], [], 0, 0, 0
    for t, why in events:
        k += 1
        heapq.heappush(q, (t, k, "start", why))
    while q and q[0][0] < DAY0 + hours * 3600:
        t, _, what, x = heapq.heappop(q)
        k += 1
        if what == "start":
            r = job(len(runs) + 1, t)
            runs.insert(0, r)
            waiting += 1
            most = max(most, waiting)
            heapq.heappush(q, (t + rng.uniform(60, 140) + wait_s + rng.uniform(3, 25), k, "next", r))
            continue
        if what == "next" and x["run_number"] in stuck:
            heapq.heappush(q, (t + 540 + wait_s + rng.uniform(3, 25), k, "again", x))
            continue
        waiting -= 1
        x["conclusion"] = "failure" if x["run_number"] in broken else "success"
        go, sum_up, _ = clock.plan(t, x, runs[:20], settles[:20])
        if sum_up:
            settles.insert(0, job(len(settles) + 1, t, "success"))
        if go:
            heapq.heappush(q, (t + rng.uniform(2, 15), k, "start", "chain"))
    return sorted(clock.sec(r["created_at"]) for r in runs), most, [clock.sec(s["created_at"]) for s in settles]


def test_chain_never_multiplies_nor_runs_away():
    rng = random.Random(3)
    gaps = lambda ts: [b - a for a, b in zip(ts, ts[1:])]
    ts, most, st = simulate(72, 720, [(DAY0 + 60, "手動")], rng)
    assert most == 1 and max(gaps(ts)) < 17 * 60 and min(gaps(ts)) > 12 * 60 and len(ts) > 72 * 60 / 17
    assert len(st) in (18, 19) and all(0 <= (s - clock.SETTLE_OFF_S) % clock.SETTLE_S < 17 * 60 for s in st[:-1])          # 予定の時刻から17分以内に1回ずつ
    ev = [(DAY0 + 60, "手動")] + [(DAY0 + rng.uniform(0, 48 * 3600), "schedule") for _ in range(60)]
    ts, _, _ = simulate(48, 720, ev, rng, broken=(5, 17))
    assert max(gaps(ts)) < 17 * 60 and len(ts) < 48 * 60 / 13 + 61                                # 重なっても、輪は増えない・途切れない
    assert sum(t > DAY0 + 47 * 3600 for t in ts) <= 8
    ts, most, _ = simulate(48, 720, [(DAY0 + 60, "手動")], rng, stuck=(5, 17, 18, 60))
    assert most == 1 and 30 * 60 < max(gaps(ts)) < 40 * 60 and ts[-1] > DAY0 + 47 * 3600            # 次を呼べない時があっても続く。空きは60分より短い（有効な日が欠けない）
    ts, _, _ = simulate(24, 0, [(DAY0 + 60, "手動")], rng)
    assert len(ts) == 1                                                                           # 待ち時間の設定が無ければ、1回で止まる（回り続けない）


class Fake:
    """小さな GitHub の API。lost: 受け付けても作られない回数。"""

    def __init__(self, me, runs, settles, refuse=None, lost=0):
        self.me, self.lists, self.refuse, self.lost = me, {"collect.yml": runs, "settle.yml": settles}, refuse or {}, lost
        self.sent, self.slept = [], 0

    def sleep(self, s):
        self.slept += s

    def call(self, path, body=None):
        if path.startswith("/actions/runs/"):
            return self.me
        f = path.split("/")[3]
        if body is None:
            assert path.endswith("/runs?branch=main&per_page=20")
            return dict(workflow_runs=self.lists[f])
        assert path.endswith("/dispatches")
        if f in self.refuse:
            raise clock.ApiError(self.refuse[f])
        self.sent.append((f, body))
        if self.lost and f == "collect.yml":
            self.lost -= 1
        else:
            rows = self.lists[f]
            rows.insert(0, job(max([r["run_number"] for r in rows], default=0) + 1, clock.sec(self.me["created_at"]) + 900))
        return {}


def test_run():
    now = DAY0 + 6 * 3600 + 40 * 60
    me = job(5, now - 14 * 60)
    a = Fake(me, [me], [])
    assert clock.run(a, 1005, now) == ["次の記録を呼びました。", "まとめを呼びました。"]
    assert a.sent == [("collect.yml", {"ref": "main"}), ("settle.yml", {"ref": "main"})] and a.slept <= 3
    off = "HTTP 422 Cannot trigger a 'workflow_dispatch' on a disabled workflow"
    a = Fake(me, [me], [], {"collect.yml": off, "settle.yml": off})
    assert all("止められている" in s for s in clock.run(a, 1005, now)) and not a.sent             # Disable workflow で止めた時は、静かに終わる
    with pytest.raises(clock.ApiError):
        clock.run(Fake(me, [me], [], {"collect.yml": "HTTP 403 Resource not accessible by integration"}), 1005, now)
    a = Fake(me, [job(6, now), me], [])
    assert "任せます" in clock.run(a, 1005, now)[0] and not a.sent


def test_lost_dispatch():
    """受け付けられたのに記録が作られない時は、呼び直す。それでもだめなら失敗として終わる（やり直しの仕事が、もう一度呼ぶ）。"""
    now = DAY0 + 3 * 3600
    me = job(5, now - 14 * 60)
    done = [job(1, now - 60, "success")]
    a = Fake(me, [me], done, lost=2)
    assert clock.run(a, 1005, now) == ["次の記録を呼びました。"] and [f for f, _ in a.sent] == ["collect.yml"] * 3 and a.slept == 2 * sum(clock.LOOK_S) + clock.LOOK_S[0]
    a = Fake(me, [me], done, lost=9)
    with pytest.raises(clock.ApiError, match="作られません"):
        clock.run(a, 1005, now)
    assert len(a.sent) == 3 and a.slept == 3 * sum(clock.LOOK_S)
    a.lost = 0                                                                                   # 12分後の、やり直しの仕事
    assert clock.run(a, 1005, now + 15 * 60) == ["次の記録を呼びました。"] and len(a.sent) == 4
    assert "任せます" in clock.run(a, 1005, now + 16 * 60)[0] and len(a.sent) == 4                  # もう続いていれば、重ねて呼ばない


def test_api_with_a_real_server(monkeypatch, capsys):
    seen, codes = [], [500, 200, 204, 404]

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            n = int(self.headers.get("Content-Length") or 0)
            seen.append((self.command, self.path, self.headers["Authorization"], json.loads(self.rfile.read(n) or b"null")))
            c = codes.pop(0)
            b = b"" if c == 204 else json.dumps(dict(code=c)).encode()
            self.send_response(c)
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)

        do_POST = do_GET
        log_message = lambda *a: None

    s = http.server.HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    try:
        slept = []
        a = clock.Api("o/r", "T0KEN", f"http://127.0.0.1:{s.server_port}", slept.append)
        assert a.call("/x") == dict(code=200) and slept == [10]
        assert a.call("/y/dispatches", dict(ref="main")) == {}
        with pytest.raises(clock.ApiError, match="404") as e:
            a.call("/z?q=1")
        assert "T0KEN" not in str(e.value) and len(slept) == 1
        assert seen[2][:2] == ("POST", "/repos/o/r/y/dispatches") and seen[2][2:] == ("Bearer T0KEN", {"ref": "main"})
    finally:
        s.shutdown()


def test_entry(tmp_path, monkeypatch, capsys):
    """控えの時計で起きた時、直前に記録があれば何もしない。全部決まっていたら、次も呼ばないと伝える。"""
    w = fakeworld.World(DAY0 * 1000)
    w.add("AAA", True, 0.5, 600, w.ms() - 600000)
    monkeypatch.setattr(net, "Client", lambda cfg, log=None, C=net.Client: C(cfg, w.now, w.sleep, log, w.fetch))
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    out, d = tmp_path / "out", str(tmp_path / "data")
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    a = ["collect", "--data", d, "--state", str(tmp_path / "state" / "s.json")]
    n = lambda: len(store.raw_files(d))
    monkeypatch.setenv("GITHUB_EVENT_NAME", "schedule")
    assert entry.main(a) == 0 and n() == 1
    w.t += 120
    assert entry.main(a) == 0 and n() == 1
    monkeypatch.setenv("GITHUB_EVENT_NAME", "workflow_dispatch")
    assert entry.main(a) == 0 and n() == 2
    w.t += config.COLLECT["skip_min"] * 60
    monkeypatch.setenv("GITHUB_EVENT_NAME", "schedule")
    assert entry.main(a) == 0 and n() == 3 and not out.exists()
    store.write_json(os.path.join(d, "site", "latest.json"), dict(done=True))
    assert entry.main(a) == 0 and n() == 3 and out.read_text() == "done=1\n"
    now = DAY0 + 3 * 3600
    me = job(5, now - 14 * 60)
    f = Fake(me, [me], [])
    monkeypatch.setattr(clock, "Api", lambda repo, token: f)
    monkeypatch.setattr(entry.time, "time", lambda: now)
    for k, v in dict(GITHUB_REPOSITORY="o/r", GH_TOKEN="x", GITHUB_RUN_ID="1005").items():
        monkeypatch.setenv(k, v)
    assert entry.main(["next"]) == 0 and [x[0] for x in f.sent] == ["collect.yml", "settle.yml"]
    assert "次の記録を呼びました" in capsys.readouterr().out
