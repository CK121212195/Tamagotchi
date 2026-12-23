# 設定。RULE と COST は事前登録の数字（docs/事前登録.md と同じ。tests で一致を確かめている）。
# 結果を見てから変えない。変える時は理由を残し、新しい期間でやり直す。
import copy
import hashlib
import json

RULE = {
    # --- v0 の事前登録から、そのまま引き継いだ数字 ---
    "w_in": [0.2, 0.5, 1.0],        # 風のかたまりが始まる強さ（ふだんの売買代金に対する割合）
    "out_ratio": 0.5,               # w_in のこの割合を下回ったら終わり
    "follow_hold": [15, 60, 240],   # 追い風: 最長で何分持つか
    "fade_hold": [15, 60],          # 吹き返し: 何分持つか
    "fade_min_len": 10,             # 吹き返しは、10分以上続いた風だけ
    "sl": 0.02,                     # 損切り 2%
    "delay": 1,                     # 判断から何分後の値段で約定したとみなすか
    "delay_check": 3,               # 点検（S1）用の遅れ
    "vol_win": 360,                 # ふだんの売買代金を測る長さ（分）
    "vol_min_obs": 120,
    "min_base": 100.0,              # ふだんの売買代金がこれ未満（ドル/分）の市場は対象外
    "known_lag_s": 30,              # TWAP の始まり・終わりを知るまでの遅れ（秒）
    "last_frac": 0.9,               # 予定のここまで来たら、追い風は止んだとみなす
    # --- クラウド版（v1）で加えた数字 ---
    "min_minutes": 30,              # 予定がこれより短い TWAP は数えない（15分おきの記録では、見えたり見えなかったりするため）
    "hot_r24": 0.05,                # 24時間の平均に対して、この割合以上の TWAP がある銘柄だけを調べる
    "hot_keep_h": 72,               # 最後にそうなってから、この時間は調べ続ける
    "hot_back_min": 60,             # 記録が遅れて届くぶん、合図の後この分以内に見つかった銘柄も認める
    "gap_min": 60,                  # 記録の間隔がこれより長い所は「見ていなかった」とみなす
    "day_hours": 18,                # 有効な日: 1日（UTC）のうち、見ていた時間がこれ以上
    "looks": [6, 10, 14, 21, 28],   # 正式に判定する有効日数
    "lost_h": 3,                    # 大きい TWAP の続きをこの時間確かめられなければ、見失ったとみなす
}
COST = {
    "perp_taker_bp": 4.5,           # 主な無期限のテイカー手数料（一番下の段）
    "spot_taker_bp": 7.0,
    "extra_slip_bp": 1.0,           # 片道の余分な滑り
    "sl_slip_bp": 10.0,             # 損切りの時だけ足す滑り
    "notional_usd": 500.0,          # 1回の大きさ（板を食べた値段の見積もりに使う）
    "trade_px_hs": 1.0,             # 足の値段は約定の値段なので、スプレッドの半分をもう1回足す
    "thin_hs_bp": 300.0,            # 板が薄くて 500ドルを約定できない時の、片道の費用
    "book_max_min": 180,            # 板の見本を、前後この分まで使う
}
NET = {
    "hl_url": "https://api.hyperliquid.xyz/info",
    "twap_url": "https://api.hypurrscan.io/twap/*",
    "weight_per_min": 900,          # IP ごとの上限は 1200
    "timeout_s": 25,
}
COLLECT = {
    "rec_r24": 0.002,               # 24時間の平均に対してこの割合未満の TWAP は記録しない（風としては無いのと同じ）
    "big_min": 40,                  # 大きい TWAP（hot_r24 以上）の続きを確かめる間隔（分）。終わった時刻は履歴に残るので、毎回でなくても正確に分かる
    "check_min": 110,               # 小さい TWAP は、この間隔（分）
    "hist_weight": 1800,            # 1回の記録で、履歴の確認に使う重みの上限
    "max_users": 60,
    "book_keep_h": 5,               # 風が吹いた銘柄の板を、この時間は見続ける
    "miss_max": 3,                  # 履歴に見つからないことがこの回数続いたら、あきらめる
    "deadline_s": 420,
    "fail_h": 6,                    # この時間以上1回も記録できていない時だけ、失敗として知らせる
    "skip_min": 6,                  # 控えの時計（schedule）で起きた時、この分以内に記録があれば何もしない
}
SETTLE = {
    "back_h": 80,                   # 風が吹いた時点からさかのぼって足を取る時間（1分足は直近5000本 = 約83時間まで）
    "after_h": 78,                  # 風が吹いた後、足を取り続ける時間
    "settle_h": 6,                  # 日が終わってからこの時間がたったら、その日を数える（出口まで見届けるため）
    "bench": {"perp": 8, "hip3": 8, "spot": 4},     # 市場全体の動きを測るために、いつも足を取る銘柄の数（売買代金の上位）
}
PREVIEW = {
    "hours": 80,
    "max_users": 150,
    "max_coins": 60,
    "min_r24": 0.1,
}


def default():
    return copy.deepcopy(dict(rule=RULE, cost=COST, net=NET, collect=COLLECT, settle=SETTLE, preview=PREVIEW))


def rule_id(cfg=None):
    """事前登録の数字の指紋。1つでも変わると別の値になる。"""
    c = cfg or dict(rule=RULE, cost=COST)
    s = json.dumps(dict(rule=c["rule"], cost=c["cost"]), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(s.encode()).hexdigest()[:12]


def diffs(cfg):
    """事前登録から変えた所。"""
    out = []
    for name, base in (("rule", RULE), ("cost", COST)):
        for k in sorted(set(base) | set(cfg[name])):
            if base.get(k) != cfg[name].get(k):
                out.append(f"{name}.{k}: 登録 {base.get(k)} → 今回 {cfg[name].get(k)}")
    return out
