# 追い風（Oikaze）クラウド版の入口。注文は出しません。鍵も読みません。
#   python run.py collect --data 記録の置き場所 --state 状態のファイル    15分おきの記録（標準ライブラリだけで動く）
#   python run.py settle  --data 記録の置き場所 [--offline]              影の売買の再現と判定（numpy が要る）
#   python run.py preview --data 記録の置き場所                          初日の下見（1回だけ。判定には使わない）
import argparse
import os
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)


def show(title, lines):
    """画面と、GitHub の実行結果のページに書く。"""
    print(f"\n== {title}")
    for x in lines:
        print("  " + x)
    p = os.environ.get("GITHUB_STEP_SUMMARY")
    if p:
        with open(p, "a", encoding="utf-8") as f:
            f.write(f"### {title}\n\n" + "".join(f"- {x}\n" for x in lines) + "\n")


def meta():
    e = os.environ
    m = dict(sha=e.get("GITHUB_SHA", ""), run=e.get("GITHUB_RUN_ID", ""))
    return {k: v for k, v in m.items() if v}


def collect(args, cfg, client):
    from oikaze import collect as co
    from oikaze import store
    if store.read_json(os.path.join(args.data, "site", "latest.json"), {}).get("done"):
        show("記録", ["全部の判定が決まったので、記録を終わりました。"])
        return 0
    state = co.load_state(args.state)
    last = max(state["t_last"], store.last_raw_ms(args.data))
    from oikaze.net import NetError
    try:
        rec, now = co.run(cfg, client, state, meta(), print)
    except NetError as e:                               # 一時的な不調では失敗にしない（次の回が、抜けた分もたいてい拾う）
        gap = (client.ms() - last) / 3600000 if last else 0
        show("記録できませんでした", [str(e), f"最後に記録できたのは {gap:.1f}時間前" if last else "まだ1回も記録できていません"])
        return 1 if not last or gap >= cfg["collect"]["fail_h"] else 0
    store.write_raw(args.data, rec)
    store.write_json(os.path.join(args.data, "now.json"), now)
    store.write_json(args.state, state)
    show("記録", co.lines(rec))
    return 0


def settle(args, cfg, client):
    from oikaze import settle as se
    if se.finished(args.data, cfg) and not args.offline:
        show("まとめ", ["全部の判定が決まっているので、何もしませんでした。"])
        return 0
    show("まとめ", se.log_lines(se.run(args.data, cfg, None if args.offline else client, meta())))
    return 0


def preview(args, cfg, client):
    from oikaze import preview as pv
    if os.path.exists(os.path.join(args.data, "site", "preview.json")):
        show("下見", ["もう済んでいます（下見は1回だけ）。"])
        return 0
    show("下見", pv.log_lines(pv.run(args.data, cfg, client, meta())))
    return 0


def main(argv):
    for s in (sys.stdout, sys.stderr):
        s.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
    p = argparse.ArgumentParser(description="追い風（Oikaze）クラウド版。注文は出しません。")
    p.add_argument("cmd", choices=["collect", "settle", "preview"])
    p.add_argument("--data", default="data")
    p.add_argument("--state", default="state/state.json")
    p.add_argument("--offline", action="store_true", help="通信せず、保存してある足だけで計算し直す")
    args = p.parse_args(argv)
    from oikaze import config, net
    cfg = config.default()
    client = net.Client(cfg, log=print)
    return dict(collect=collect, settle=settle, preview=preview)[args.cmd](args, cfg, client)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
