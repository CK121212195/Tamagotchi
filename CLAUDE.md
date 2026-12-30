# 追い風（Oikaze）クラウド版 — 次に作業する Claude へ

Hyperliquid の大口 TWAP に乗る戦略を、注文を出さずに検証するリポジトリ。GitHub Actions が記録・計算し、結果は GitHub Pages の `index.html` が `data` ブランチから読んで出す。
持ち主とは日本語でやりとりする。嘘をつかない・ミスは認める・隠さない、が一番の約束。

## 守ること

- **結果を見てから、決まりを変えない。** `oikaze/config.py` の `RULE` と `COST` は `docs/事前登録.md` と同じ数字（`tests/test_flow.py::test_numbers_match_preregistration` が確かめる）。変えるなら、理由を文書に残し、新しい期間で最初からやり直す。良く見える形・銘柄・日だけを後から選ばない。
- **`data` ブランチの `raw/` と `results/decisions.json` を書き換えない・消さない。** 正式な判定は、一度書いたら変えない。
- **途中経過を「合格」と呼ばない。** 正式な判定は `decisions.json` にあるものだけ。
- 注文の口（exchange）にはつながない。鍵を扱わない。
- 公開リポジトリ。個人情報・持ち主のほかの BOT の話・手元のパスを書かない。TWAP を出している人の公開アドレスも git に残さない（状態のファイル＝Actions のキャッシュの中だけ）。
- GitHub Actions を、つけっぱなしのサーバーとして使わない（規約）。短い仕事を間をあけて動かす。待つ時は `sleep` ではなく Wait timer（待つ間はコンピューターを使わない）。

## 結果を読む

```bash
git clone -q --depth 1 --branch data https://github.com/CK121212195/Tamagotchi.git data
```

- `data/README.md` … 人が読む要約 ／ `data/results/decisions.json` … 正式な判定 ／ `data/results/trades.csv` … 影の売買の全部
- `data/site/latest.json` … 画面が読む形（`groups` の `thin-follow` など4つに、`final`＝正式・`now`＝途中経過・`forms`＝形ごと）／ `site/preview.json` … 初日の下見（判定には使わない）
- `data/raw/日/時刻.json` … 15分おきの記録 ／ `data/candles/日/銘柄.csv.gz` … 1分足（売買のあった分だけ）

計算し直す（通信なし。同じ答えになる）: `python run.py settle --data data --offline`。正式な判定から計算し直す時は、手元の写しの `results/decisions.json` を消してから動かす（台帳があると、それをそのまま使うため）。

## 作り

- `oikaze/collect.py`（標準ライブラリだけ）… 一覧 → 本人の履歴で始まり・終わりを確かめる → 板を見る → `raw` に1つ書く
- `oikaze/settle.py` … `raw` を表に（`Record`）→ 1分足（`Candles`）→ 並び（`series.py`）→ 影の売買（`engine.py`）→ 判定（`judge.py`）
- `oikaze/clock.py`（標準ライブラリだけ）… 時計。記録が終わると、環境 `wait-12min` の Wait timer で12分待ってから次の記録を呼ぶ（4時間おきのまとめも）。重なっても続けるのは一番新しい1つだけ。Wait timer が無ければ呼ばない（回り続けない歯止め）。呼んだ記録が本当に作られたかまで見て、失敗したら `again` の仕事がもう12分待って、もう一度だけ呼ぶ。`schedule` は途切れた時の控え
- `tools/data_branch.sh` … `data` ブランチの取り出しと送信。`main` 以外のブランチで動かすと `data-dev` に書く
- 画面を開発用の記録で見る: `index.html?branch=data-dev`

試験（本物の取引所にはつながない。15秒ほど）: `pip install -r requirements.txt pytest && python -m pytest -q`

## 確かめた事実（2026-12-23）

- GitHub の `schedule` は当てにならない。登録から70分・5回の枠で1回も始まらなかった。2026年は「何時間も遅れる」「枠のほとんどが抜ける」という報告が多い（GitHub の community の 185355・201738・202602）。だから時計を別に作った。
- 環境（Environments）の設定は、持ち主が画面で行う。Claude の接続からは、読むことも書くこともできない。`wait-12min` の Wait timer（12）は、2026-12-23 08:48 UTC に効いているのを確かめた（12分2秒待って、次の記録が `github-actions[bot]` の `workflow_dispatch` で始まった）。待っている実行の `GET /actions/runs/<番号>/pending_deployments` には `wait_timer` が出るので、効いているかはここで分かる。
- 時計の役は、3つとも本物で動いた（2026-12-23）。次の記録を呼ぶ（09:22 UTC から、およそ13分おきに続いた）・まとめを呼ぶ（10:27 UTC の枠を 10:39 に呼んで成功）・`again`（使い捨てのブランチで試した。前の仕事が失敗した時だけ、12分待って動いた）。
- `main` 以外のブランチは、どれも同じ `data-dev` に書く。2つのブランチを同時に push すると `now.json` がぶつかって「記録を送る」が失敗する（2026-12-23 に1回あった）。本番では起きない: `data` に書く「記録」は同時に1つだけで、「まとめ」とは書くファイルが別。
- Hypurrscan の一覧の `ended` の印は当てにならない（印の無い22本のうち5本は、もう終わっていた）。始まりと終わりは `twapHistory` の時刻を使う。
- 1分足は、売買の無い分も前の終値で埋めて返る。`v` が 0 の分の値段で約定させてはいけない。
- 一覧に出るのは、直近24時間に始まって、予定がまだ終わっていないものだけ。`status: error` はほぼ全部、出した瞬間に止まったもの。
- 決まりを作る前に見た数字の全部は `shape-out` ブランチの `shape.txt`・`shape.json`（消さない。事前登録の証拠）。
- 1分足は直近5000本まで（約83時間）。だから、まとめが3日以上止まると足が欠ける。

## 判定のあと

**結果（2026-12-29 06:44 UTC・有効日 6日目）: 4つとも `NO_GO`。検証は終わり、記録は自動で止まった。** 数字と予想の答え合わせは `docs/事前登録.md` の13章。`schedule` は残っていて、1日に数回起きるが、何もせずに終わる。

「試す価値あり」以上が出ても、いきなり本番にしない。`docs/事前登録.md` の「11. 判定のあと」を読む。`NO_GO` なら閉じる。
