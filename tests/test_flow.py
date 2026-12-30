# 通しの試験: にせの取引所で、記録 → まとめ → 判定。取りこぼし・状態の喪失・通信の失敗も試す。
import json
import os
import re

import numpy as np
import pytest

import run as entry
from oikaze import collect, config, net, preview, settle, store
from oikaze.series import DAY, MIN

import fakeworld

T0 = 20000 * DAY
HOUR = 3600000
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def client(w, cfg=None):
    return net.Client(cfg or config.default(), w.now, w.sleep, fetch=w.fetch)


def step(w, state, root, cfg=None):
    """本物と同じく、状態はファイルを通して受け渡す。"""
    cfg = cfg or config.default()
    state = json.loads(json.dumps(state))
    rec, now = collect.run(cfg, client(w, cfg), state, {}, lambda s: None)
    store.write_raw(root, rec)
    store.write_json(os.path.join(root, "now.json"), now)
    return rec, state, now


def all_text(root):
    import gzip
    for base, _, fs in os.walk(root):
        for f in fs:
            p = os.path.join(base, f)
            with (gzip.open(p, "rt", encoding="utf-8") if f.endswith(".gz") else open(p, encoding="utf-8-sig")) as h:
                yield p, h.read()


def test_collect_events(tmp_path):
    root = str(tmp_path)
    w = fakeworld.World(T0 * MIN)
    s0 = w.ms()
    U = "0xsecret"
    a = w.add("xyz:MU", True, 0.5, 240, s0 - 5 * MIN, cancel_ms=s0 + 40 * MIN, user=U + "1", mark="no")     # 取り消しても、一覧に印が付かない
    w.add("AAA", False, 0.3, 240, s0 - 5 * MIN, user=U + "2", mark="wrong")                                 # 動いているのに、印が付いている
    w.add("BBB", True, 0.3, 120, s0 - 60 * MIN, cancel_ms=s0 - 30 * MIN, user=U + "3")                      # 見つけた時には、もう終わっていた
    w.add("@107", True, 0.4, 60, s0 - 5 * MIN, user=U + "4", trig_ms=s0 + 20 * MIN)                          # 値段の条件つき
    w.add("ETH", True, 0.3, 240, s0 - 5 * MIN, user=U + "5", hide=True)                                     # 履歴に出てこない
    w.add("BTC", True, 0.3, 20, s0 - 5 * MIN, user=U + "6")                                                 # 30分未満
    w.add("BTC", True, 0.001, 240, s0 - 5 * MIN, user=U + "7")                                              # 小さすぎ
    w.add("xyz:TH", True, 0.5, 240, s0 - 5 * MIN, user=U + "8")                                             # 売買が少なすぎる市場
    w.add("xyz:TB", True, 0.5, 240, s0 - 5 * MIN, user=U + "9")                                             # 板が薄い市場
    w.add("xyz:NV", True, 0.5, 240, s0 - 5 * MIN, cancel_ms=s0 - 5 * MIN + 300, user=U + "a")                # 出した直後に止まった
    st = collect.blank()
    r1, st, now = step(w, st, root)
    key = {x["c"]: x["k"] for x in r1["new"]}
    assert r1["fresh"] and set(key) == {"xyz:MU", "AAA", "BBB", "@107", "ETH", "xyz:TH", "xyz:TB", "xyz:NV"}
    assert (r1["list"]["short"], r1["list"]["tiny"], r1["list"]["unknown"]) == (1, 1, 1)
    assert set(r1["ok"]) == {key["xyz:MU"], key["AAA"], key["xyz:TH"], key["xyz:TB"]}
    end = {e[0]: e for e in r1["end"]}
    assert set(end) == {key["BBB"], key["xyz:NV"]} and end[key["BBB"]][1:3] == ["terminated", (s0 - 30 * MIN) // 1000 * 1000] and abs(end[key["BBB"]][3] - 0.25) < 1e-3
    assert set(r1["hot"]) == {"xyz:MU", "AAA", "BBB", "ETH", "xyz:TB", "xyz:NV"}                                     # 条件待ちと、売買が少なすぎる市場は含まない
    assert r1["hot"]["AAA"] < 0 and r1["hot"]["BBB"] == 0
    b = r1["book"]
    assert b["xyz:TB"][1] is not None and b["xyz:TB"][2:] == [None, None] and abs(b["xyz:MU"][2] - 1.5) < 0.01
    assert {x["c"] for x in now["winds"]} == {"xyz:MU", "AAA", "ETH", "xyz:TB"} and {x["s"] for x in now["big"] if x["c"] == "@107"} == {"条件待ち"}
    assert "xyz:TH" not in {x["c"] for x in now["big"]}
    w.t += 30 * 60
    r2, st, _ = step(w, st, root)
    assert not r2["fresh"] and not r2["new"] and r2["act"] == [[key["@107"], (s0 + 20 * MIN) // 1000 * 1000]] and key["@107"] in r2["ok"]
    w.t += 30 * 60
    r3, st, _ = step(w, st, root)
    assert [e[:3] for e in r3["end"]] == [[key["xyz:MU"], "terminated", a["cancel"] // 1000 * 1000]]          # 印が無くても、履歴で正しく終わりが分かる
    assert r3["lost"] == [key["ETH"]]                                                                       # 3回見つからない → 見失った
    w.t += 60 * 60
    r4, st, _ = step(w, st, root)
    assert [e[:2] for e in r4["end"]] == [[key["@107"], "finished"]] and not r4["lost"]
    w.t += 26 * 3600
    r5, st, _ = step(w, st, root)
    assert not st["tw"] and not st["rows"]                                                                  # 終わったら、公開アドレスも忘れる
    for p, txt in all_text(root):
        assert "secret" not in txt, p
    R = settle.Record(store.read_raw(root)[0], config.default()["rule"])
    x = {c: R.tw[k] for c, k in key.items()}
    assert x["ETH"].status == "lost" and x["ETH"].t_end == x["ETH"].t_start
    assert x["@107"].t_start == (s0 + 20 * MIN) // 1000 * 1000 and not x["@107"].waiting
    assert x["AAA"].status == "finished" and x["BBB"].t_end == (s0 - 30 * MIN) // 1000 * 1000
    assert {c for c, q in x.items() if q.dud} == {"xyz:NV"}


def test_state_lost(tmp_path):
    """状態（キャッシュ）が消えても、一覧に残っている TWAP は続きから。24時間を過ぎて一覧に無いものは「見失った」になる。"""
    root = str(tmp_path)
    w = fakeworld.World(T0 * MIN)
    s0 = w.ms()
    w.add("AAA", True, 0.5, 4320, s0 - 1430 * MIN, user="0xa")                 # 10分後に一覧から消える、3日の TWAP
    w.add("BBB", True, 0.5, 600, s0 - 10 * MIN, user="0xb")
    st = collect.blank()
    r1, st, _ = step(w, st, root)
    k = {x["c"]: x["k"] for x in r1["new"]}
    for _ in range(3):
        w.t += 2700
        r, st, _ = step(w, st, root)
        assert set(r["ok"]) == set(k.values())                                 # 一覧から消えても、履歴で確かめ続ける
    t_ok = r["t"]
    st = collect.blank()
    for _ in range(6):
        w.t += 2700
        r, st, _ = step(w, st, root)
        assert r["ok"] == [k["BBB"]]
    R = settle.Record(store.read_raw(root)[0], config.default()["rule"])
    assert R.tw[k["AAA"]].status == "lost" and R.tw[k["AAA"]].t_end == t_ok and R.tw[k["BBB"]].status == "" and R.fresh == 2


def test_not_lost_at_first_sight():
    """何時間も前に始まった TWAP を初めて見ただけで「見失った」と数えない。3時間確かめられなければ、見失った。"""
    rule, t = config.default()["rule"], T0 * MIN
    new = dict(k="a", c="AAA", d=1, s=1.0, m=1440, t=t - 10 * HOUR, px=10.0, r=0.5, stop=0.0, trig=0)
    rec = lambda h, **k: dict(dict(v=1, t=t + h * HOUR, new=[], ok=[], act=[], end=[], lost=[], hot={}, book={}, coins={}), **k)
    one = lambda *rs: settle.Record(list(rs), rule).tw["a"]
    assert one(rec(0, new=[new])).status == "" and one(rec(0, new=[new]), rec(2)).status == ""
    x = one(rec(0, new=[new]), rec(4))
    assert x.status == "lost" and x.t_end == new["t"]
    x = one(rec(0, new=[new]), rec(1, ok=["a"]), rec(5))
    assert x.status == "lost" and x.t_end == t + HOUR
    assert one(rec(0, new=[new]), rec(1, ok=["a"]), rec(5), rec(6, ok=["a"])).status == ""


def test_history_budget(tmp_path):
    """人が多い時: 大きい TWAP を先に確かめ、残りは次の回に回す。全員がいつかは確かめられる。"""
    root = str(tmp_path)
    w = fakeworld.World(T0 * MIN)
    s0 = w.ms()
    for i in range(60):
        w.add(("AAA", "BBB")[i % 2], i % 3 > 0, 0.004, 1200, s0 - (i + 1) * MIN, user=f"0xs{i}")
    w.add("xyz:MU", True, 0.5, 1200, s0 - MIN, user="0xbig")
    st = collect.blank()
    seen = set()
    cfg = config.default()
    cfg["collect"]["max_users"] = 25
    when = []
    for i in range(6):
        r, st, _ = step(w, st, root, cfg)
        big = next(k for k, q in st["tw"].items() if q["c"] == "xyz:MU")
        when += [i] if big in r["ok"] else []
        assert r["net"]["users"] <= 25 and r["net"]["sec"] < 120, r["net"]
        seen |= set(r["ok"])
        w.t += 900
    assert len(seen) == 61 and when == [0, 3]                                   # 大きいものは最初に。その後は40分以上あけて


def cron(w, root, hours, state=None, seed=0, lose_state=(), skip=(), cfg=None):
    """15分おき（実際には遅れたり抜けたりする）の記録を、hours 時間ぶん。"""
    rng = np.random.default_rng(seed)
    state = state or collect.blank()
    end, n = w.t + hours * 3600, 0
    while w.t < end:
        h = (w.ms() - T0 * MIN) / HOUR
        n += 1
        if n in lose_state:
            state = collect.blank()
        if not any(a <= h < b for a, b in skip) and rng.random() > 0.1:
            _, state, _ = step(w, state, root, cfg)
        w.t = (w.t // 900 + 1) * 900 + float(rng.uniform(5, 400))
    return state


def windy(w, days, seed=1, drift=0.0, per_day=5):
    """作り物の TWAP を並べる。drift: 風の向きへの1分あたりの動き（bp）。"""
    rng = np.random.default_rng(seed)
    s0 = w.ms()
    shocks = {c: [] for c in w.base}
    for ci, c in enumerate(["AAA", "BBB", "xyz:MU", "xyz:NV", "@107", "PURR/USDC"]):
        m = float(rng.uniform(30, 200))
        while m < days * DAY - 60:
            dur = int(rng.integers(40, 200))
            t = s0 + int(m * MIN)
            cancel = t + int(dur * rng.uniform(0.3, 0.9)) * MIN if rng.random() < 0.4 else None
            buy = bool(rng.random() < 0.5)
            w.add(c, buy, float(rng.uniform(0.4, 2.0)), dur, t, cancel, user=f"0xsecret{int(rng.integers(0, 9))}", mark=str(rng.choice(["yes", "yes", "no"])))
            shocks[c].append((t, min(cancel or 1e18, t + dur * MIN), 1 if buy else -1))
            m += dur + float(rng.exponential(DAY / per_day)) + 60
    g = s0 - 2 * DAY * MIN + MIN * np.arange(int((days + 4) * DAY))
    for i, c in enumerate(w.base):
        z = sum((sg * np.clip(g - a, 0, b - a) for a, b, sg in shocks[c]), np.zeros(len(g))) / MIN * drift / 1e4
        w.moves[c] = fakeworld.Grid(g[0], np.exp(z + 0.004 * np.sin(g / MIN / 97 + i) + 0.002 * np.sin(g / MIN / 13 + 2 * i)))


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    """8日と7時間の記録と、12時間ごとのまとめ。途中で状態を1回失い、3時間の停止が1回ある。"""
    root = str(tmp_path_factory.mktemp("data"))
    w = fakeworld.World(T0 * MIN + 7 * HOUR)                                    # 日の途中から始まる
    windy(w, 8, drift=1.5)
    st, log = None, []
    for i in range(16):
        st = cron(w, root, 12, st, seed=i, lose_state=(5,) if i == 4 else (), skip=((60, 63),))
        o = settle.run(root, config.default(), client(w), {"sha": "test"}, log.append)
    return w, root, o, log


def test_full_run(world):
    w, root, o, log = world
    ok = [d for d in o["days"] if d["ok"]]
    assert o["valid"] == len(ok) == 7 and not o["days"][0]["ok"], o["days"]     # 1日目は途中から始まったので数えない
    assert 60 < o["health"]["gap_max"] and o["health"]["n_gap"] >= 1 and o["health"]["fresh"] == 2
    assert o["health"]["tw"] > 60 and o["health"]["px"]["n"] > 50 and o["health"]["px"]["med"] < 5
    g = o["groups"]["thin-follow"]
    assert [q["look"] for q in g["looks"]] == [6] and g["looks"][0]["verdict"] in ("GO_SMALL", "MARGINAL", "GO_TEST"), g["looks"]
    assert g["final"]["look"] == 6 and len(g["final"]["train"]) == len(g["final"]["test"]) == 3
    assert any("正式な判定: 有効日 6日目" in x for x in log)
    for name in ("latest.json",):
        with open(os.path.join(root, "site", name), encoding="utf-8") as f:
            json.load(f, parse_constant=lambda s: pytest.fail("NaN が入っている: " + s))
    for p, txt in all_text(root):
        assert "secret" not in txt, p
    with open(os.path.join(root, "README.md"), encoding="utf-8") as f:
        md = f.read()
    assert "薄い市場（HIP-3・現物）・追い風" in md and "見失った大きいもの 0本" in md, md[:900]


def test_trades_match_truth(world):
    """影の売買の入り・出の時刻と値段が、にせの取引所の本当の値と合う。"""
    w, root, o, _ = world
    n = 0
    for name in ("thin-follow", "main-follow"):
        for f in o["groups"][name]["forms"]:
            for a, b, label, side, gross, cost, net_, why, wind in f["last"]:
                c = {"HYPE/USDC": "@107", "PURR/USDC": "PURR/USDC"}.get(label, label)
                if why != "損切り":
                    want = side * (w.px(c, b * MIN) / w.px(c, a * MIN) - 1) * 1e4
                    assert abs(want - gross) < 0.11, (label, a, b, want, gross)
                    n += 1
                assert abs(gross - cost - net_) < 0.16
    assert n > 100, n


def test_recompute_gives_same_answer(world):
    """同じ記録から計算し直すと、正式な判定が1つも変わらない。後から増えた記録も、影響しない。"""
    _, root, o, _ = world
    p = settle.ledger_path(root)
    before = store.read_json(p)
    os.rename(p, p + ".keep")
    try:
        settle.run(root, config.default(), None, {"sha": "test"}, lambda s: None)
        assert store.read_json(p) == before
        settle.run(root, config.default(), None, {"sha": "another"}, lambda s: None)
        assert store.read_json(p) == before                                     # 一度書いた判定は、書き換えない
    finally:
        os.replace(p + ".keep", p)


def test_stops_when_all_decided(world, tmp_path, monkeypatch):
    """4つの判定が全部決まったら、結果を書いてから、記録もまとめも自動で止まる。"""
    import shutil
    w, root, o, _ = world
    d = str(tmp_path / "data")
    shutil.copytree(root, d)
    assert not o["done"]
    monkeypatch.setattr(net, "Client", lambda cfg, log=None, C=net.Client: C(cfg, w.now, w.sleep, log, w.fetch))
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    a = ["--data", d, "--state", str(tmp_path / "state" / "s.json")]
    L = store.read_json(settle.ledger_path(d))
    last = config.RULE["looks"][-1]
    for looks in L["groups"].values():                                          # まだ決まっていない組は、28日目でも足りなかったことにする
        if not settle.final_of(looks, config.RULE["looks"]):
            looks.append(dict(looks[-1], look=last))
    store.write_json(settle.ledger_path(d), L, indent=1)
    settle.run(d, config.default(), None, {}, lambda s: None)
    o2 = store.read_json(os.path.join(d, "site", "latest.json"))
    assert o2["done"] and {g["final"]["verdict"] for g in o2["groups"].values()} > {"INSUFFICIENT"}
    with open(os.path.join(d, "README.md"), encoding="utf-8") as f:
        assert "足りないまま終わり（28日目）" in f.read()
    n, t = len(store.raw_files(d)), os.path.getmtime(os.path.join(d, "site", "latest.json"))
    assert entry.main(["collect"] + a) == 0 and entry.main(["settle"] + a) == 0
    assert len(store.raw_files(d)) == n and os.path.getmtime(os.path.join(d, "site", "latest.json")) == t


def test_verdict_day_is_kept(world, tmp_path, monkeypatch):
    """4つが同じ日に決まって止まっても、判定に使ったその日の朝の足が後から保存され、台帳を消して計算し直すと同じ答えになる。"""
    import shutil
    w, root, _, _ = world
    d, p = str(tmp_path / "data"), settle.ledger_path(str(tmp_path / "data"))
    shutil.copytree(root, d)
    until = store.read_json(p)["groups"]["thin-follow"][0]["t"]
    day = until // MIN // DAY
    for f in store.raw_files(d):                                                # 6日目の判定をする、その時まで戻す
        if store.read_json(f)["t"] > until + 30 * MIN:
            os.remove(f)
    for c, ds in store.candle_index(d).items():
        for k in ds:
            if k >= day:
                os.remove(ds[k])
    os.remove(p)
    monkeypatch.setitem(config.RULE, "looks", [6])                              # 6日目で、4つとも決まる
    monkeypatch.setattr(w, "t", (until + 40 * MIN) / 1000)
    monkeypatch.setattr(net, "Client", lambda cfg, log=None, C=net.Client: C(cfg, w.now, w.sleep, log, w.fetch))
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    monkeypatch.delenv("GITHUB_SHA", raising=False)
    monkeypatch.delenv("GITHUB_RUN_ID", raising=False)
    a = ["settle", "--data", d]
    assert entry.main(a) == 0
    L, site = store.read_json(p), os.path.join(d, "site", "latest.json")
    assert store.read_json(site)["done"] and len(L["groups"]) == 4 and {q["t"] for g in L["groups"].values() for q in g} == {until}

    def again():
        os.rename(p, p + ".keep")
        try:
            entry.main(a + ["--offline"])
            return store.read_json(p)
        finally:
            os.replace(p + ".keep", p)
    shutil.copy(site, site + ".keep")
    assert again() is None                                                      # 朝の足が無いと、計算し直せない（ここが抜けていた）
    os.replace(site + ".keep", site)
    before = open(site, "rb").read()
    assert entry.main(a) == 0 and not any(day in ds for ds in store.candle_index(d).values())        # その日が終わるまでは、待つ
    w.t = ((day + 1) * DAY + 6) * 60
    assert entry.main(a) == 0
    got = {c for c, ds in store.candle_index(d).items() if day in ds}
    assert len(got) >= 6 and open(site, "rb").read() == before and store.read_json(p) == L          # 足のほかは、何も変えない
    seen, fetch = [], w.fetch
    monkeypatch.setattr(w, "fetch", lambda *x, **k: seen.append(x) or fetch(*x, **k))
    assert entry.main(a) == 0 and not [x for x in seen if "candleSnapshot" in str(x)]                 # 2回目は、足を読まない
    assert again() == L


def test_settle_survives_trouble(world, tmp_path):
    """足が読めない・記録が1つ壊れている、でも止まらない。足が欠けている時は、正式な判定をしない。"""
    import shutil
    w, root, o, _ = world
    d = str(tmp_path / "copy")
    shutil.copytree(root, d)
    f = store.raw_files(d)
    with open(f[10], "w") as h:
        h.write('{"v": 1, "t": 12')
    os.remove(settle.ledger_path(d))
    w.down = lambda ms, what: what == "candleSnapshot"
    try:
        o2 = settle.run(d, config.default(), client(w), {}, lambda s: None, now_ms=o["t"])
    finally:
        w.down = lambda ms, what: False
    assert o2["health"]["bad"] == 1 and o2["health"]["candle_fail"] > 0 and o2["valid"] == o["valid"]
    assert not o2["groups"]["thin-follow"]["looks"] and o2["groups"]["thin-follow"]["final"] is None


def test_preview(tmp_path):
    w = fakeworld.World(T0 * MIN)
    windy(w, 3.4, seed=5, per_day=7)
    w.t += 80 * 3600
    for i, c in enumerate(("AAA", "BBB", "xyz:MU", "xyz:NV", "@107", "PURR/USDC", "xyz:TB")):
        for u in range(2):
            w.add(c, True, 0.5, 600, w.ms() - 30 * MIN, user=f"0xsecret{(i * 2 + u) % 9}", ghost=c == "BBB")
    root = str(tmp_path)
    o = preview.run(root, config.default(), client(w), {}, lambda s: None)
    assert o["tw"] > 40 and o["early"] > 5 and o["ghost"] >= 2 and o["thin"] == ["xyz:TB"]
    assert sum(f["n"] for g in o["groups"].values() for f in g["forms"]) > 100
    assert o["paths"]["thin"]["start"][1]["n"] > 5 and "final" not in o["groups"]["thin-follow"]
    for p, txt in all_text(root):
        assert "secret" not in txt, p


def test_entry_failures(tmp_path, monkeypatch, capsys):
    """通信できない時: すぐには失敗にしない。6時間続いたら、失敗として知らせる。"""
    w = fakeworld.World(T0 * MIN)
    w.add("AAA", True, 0.5, 600, w.ms() - 10 * MIN)
    monkeypatch.setattr(net, "Client", lambda cfg, log=None, C=net.Client: C(cfg, w.now, w.sleep, log, w.fetch))
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    a = ["--data", str(tmp_path / "data"), "--state", str(tmp_path / "state" / "s.json")]
    w.down = lambda ms, what: True
    assert entry.main(["collect"] + a) == 1                                      # 1回も成功していない
    w.down = lambda ms, what: False
    assert entry.main(["collect"] + a) == 0 and len(store.raw_files(str(tmp_path / "data"))) == 1
    w.down = lambda ms, what: what == "list"
    w.t += 3600
    assert entry.main(["collect"] + a) == 0
    w.t += 6 * 3600
    assert entry.main(["collect"] + a) == 1
    os.remove(str(tmp_path / "state" / "s.json"))                               # 状態が無くても、記録のファイル名から分かる
    assert entry.main(["collect"] + a) == 1
    w.down = lambda ms, what: False
    assert entry.main(["collect"] + a) == 0 and entry.main(["settle"] + a) == 0
    assert "記録" in capsys.readouterr().out


def test_collect_needs_only_standard_library():
    """記録の仕事は、numpy などを入れていない所で動く。"""
    import subprocess
    import sys
    code = "import sys; sys.modules['numpy'] = None; import run; from oikaze import collect, config, net, store; print('ok')"
    r = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=60)
    assert r.stdout.strip() == "ok", r.stderr


def test_rules_of_the_house():
    """注文の口・鍵を読む所が無い。公開する文章に、個人のメールアドレスや PC の場所が無い。"""
    bad = re.compile("/" + "exchange|private_?key|secret_?key|eth_" + "account|sign_l1", re.I)
    mail = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+")
    path = re.compile(r"[A-Z]:\\|/Users/|/home/")
    n = 0
    for base, ds, fs in os.walk(ROOT):
        ds[:] = [d for d in ds if d not in (".git", ".venv", "__pycache__", ".pytest_cache", "data", "state")]
        for f in fs:
            if not f.endswith((".py", ".md", ".yml", ".html", ".sh")) or f == os.path.basename(__file__):
                continue
            with open(os.path.join(base, f), encoding="utf-8") as h:
                txt = h.read()
            n += 1
            if f.endswith((".py", ".yml", ".sh", ".html")):
                assert not bad.search(txt), f
            assert not [m for m in mail.findall(txt) if not m.endswith("users.noreply.github.com")], f
            assert not path.search(txt), f
    assert n > 10


def test_numbers_match_preregistration():
    """コードの数字が、事前登録の文書と1つも違わない。"""
    with open(os.path.join(ROOT, "docs", "事前登録.md"), encoding="utf-8") as h:
        txt = h.read()
    doc = json.loads(re.search(r"```json\n(.*?)\n```", txt, re.S).group(1))
    assert doc == dict(rule=config.RULE, cost=config.COST)
    assert re.search(r"指紋.*`([0-9a-f]{12})`", txt).group(1) == config.rule_id() and config.diffs(config.default()) == []
    c = config.default()
    c["rule"]["sl"] = 0.03
    assert len(config.diffs(c)) == 1 and config.rule_id(c) != config.rule_id()
