#!/usr/bin/env bash
# 記録の置き場所（data ブランチ）の出し入れ。
#   tools/data_branch.sh open <フォルダ>            取り出す（ブランチがまだ無ければ、空で始める）
#   tools/data_branch.sh push <フォルダ> <ひとこと>  書き足した分を送る。ほかの仕事が先に書いていたら、取り込んでからやり直す
set -euo pipefail
cmd="$1"
dir="$2"
branch="${DATA_BRANCH:-data}"
wait_s="${DATA_WAIT:-5}"

case "$cmd" in
open)
  if [ -n "$(ls -A "$dir" 2>/dev/null)" ]; then
    echo "$dir には、もう何か入っています（上書きしません）"
    exit 1
  fi
  url="${DATA_REMOTE:-https://x-access-token:${GH_TOKEN:-}@github.com/${GITHUB_REPOSITORY:-}}"
  for i in 1 2 3 4 5; do
    rc=0
    git ls-remote --exit-code --heads "$url" "$branch" >/dev/null || rc=$?
    if [ "$rc" = 0 ]; then
      if git clone -q --depth 1 --single-branch --branch "$branch" "$url" "$dir"; then
        exit 0
      fi
    elif [ "$rc" = 2 ]; then # つながったが、そのブランチが無い → 最初の1回
      echo "$branch ブランチがまだ無いので、新しく作ります"
      git init -q -b "$branch" "$dir"
      git -C "$dir" remote add origin "$url"
      exit 0
    fi
    echo "取り出せません（$i 回目）。少し待ってやり直します"
    sleep $((i * wait_s))
  done
  exit 1
  ;;
push)
  cd "$dir"
  git config user.name "github-actions[bot]"
  git config user.email "41898282+github-actions[bot]@users.noreply.github.com"
  git add -A
  if git diff --cached --quiet; then
    echo "書き足す物がありません"
    exit 0
  fi
  git commit -q -m "$3"
  for i in 1 2 3 4 5 6; do
    if git push -q origin "HEAD:refs/heads/$branch"; then
      echo "送りました: $3"
      exit 0
    fi
    sleep $((i * wait_s))
    if git fetch -q origin "$branch"; then
      git rebase -q FETCH_HEAD || {
        git rebase --abort
        echo "ほかの仕事と同じファイルを書いていて、合わせられません"
        exit 1
      }
    fi
  done
  exit 1
  ;;
*)
  echo "使い方: tools/data_branch.sh open|push <フォルダ> [ひとこと]"
  exit 2
  ;;
esac
