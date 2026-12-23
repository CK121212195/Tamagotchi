# 記録の置き場所（data ブランチ）の読み書き。
#   raw/日/時刻.json      15分おきの記録。書いたら書き換えない
#   candles/日/銘柄.csv.gz  終わった日（UTC）の1分足。売買のあった分だけ
import gzip
import io
import json
import os
import time

from . import DAY_MS


def day_str(ms):
    return time.strftime("%Y-%m-%d", time.gmtime(ms / 1000))


def day_num(s):
    import calendar
    return calendar.timegm(time.strptime(s, "%Y-%m-%d")) // 86400


def safe(coin):
    return coin.replace(":", "_").replace("/", "_").replace("@", "at")


def write_json(path, obj, indent=None):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=indent, separators=None if indent else (",", ":"), allow_nan=False)
        f.write("\n")
    os.replace(tmp, path)


def read_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def write_raw(root, rec):
    p = os.path.join(root, "raw", day_str(rec["t"]), time.strftime("%H%M%S", time.gmtime(rec["t"] / 1000)) + ".json")
    write_json(p, rec)
    return p


def raw_files(root):
    base = os.path.join(root, "raw")
    out = []
    for d in sorted(os.listdir(base)) if os.path.isdir(base) else []:
        q = os.path.join(base, d)
        if os.path.isdir(q):
            out += [os.path.join(q, f) for f in sorted(os.listdir(q)) if f.endswith(".json")]
    return out


def read_raw(root, log=print):
    """記録を時刻の順に全部読む。読めないものは飛ばして、数を返す。"""
    out, bad = [], 0
    for p in raw_files(root):
        r = read_json(p)
        if not isinstance(r, dict) or r.get("v") != 1 or not isinstance(r.get("t"), int):
            bad += 1
            log(f"  読めない記録を飛ばしました: {os.path.relpath(p, root)}")
            continue
        out.append(r)
    out.sort(key=lambda r: r["t"])
    return out, bad


def last_raw_ms(root):
    """最後に記録した時刻（ファイル名から）。無ければ 0。"""
    import calendar
    f = raw_files(root)
    if not f:
        return 0
    d, h = os.path.basename(os.path.dirname(f[-1])), os.path.basename(f[-1])[:6]
    try:
        return calendar.timegm(time.strptime(d + h, "%Y-%m-%d%H%M%S")) * 1000
    except ValueError:
        return 0


# --- 1分足 -----------------------------------------------------------------
def candle_path(root, coin, day):
    return os.path.join(root, "candles", day_str(day * DAY_MS), safe(coin) + ".csv.gz")


def write_candles(root, coin, day, lo, hi, rows):
    """rows: (その日の何分目, 始, 高, 安, 終, 数量) を文字のまま。lo〜hi は、足を取った範囲（その日の何分目から何分目まで）。"""
    p = candle_path(root, coin, day)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    txt = f"# {coin} {day_str(day * DAY_MS)} {lo} {hi}\nm,o,h,l,c,v\n" + "".join(",".join(map(str, r)) + "\n" for r in rows)
    b = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=b, mtime=0) as z:       # 同じ中身なら、いつ書いても同じファイルになる
        z.write(txt.encode())
    with open(p + ".tmp", "wb") as f:
        f.write(b.getvalue())
    os.replace(p + ".tmp", p)
    return p


def read_candles(path):
    """戻り値 (銘柄, 日, lo, hi, [(分, 始, 高, 安, 終, 数量)])。"""
    with gzip.open(path, "rt", encoding="utf-8") as f:
        head = f.readline().split()
        f.readline()
        rows = []
        for line in f:
            q = line.rstrip("\n").split(",")
            rows.append((int(q[0]), float(q[1]), float(q[2]), float(q[3]), float(q[4]), float(q[5])))
    return head[1], day_num(head[2]), int(head[3]), int(head[4]), rows


def candle_index(root):
    """銘柄 -> {日: ファイル}。中身の1行目に書いた銘柄名を使う。"""
    out = {}
    base = os.path.join(root, "candles")
    for d in sorted(os.listdir(base)) if os.path.isdir(base) else []:
        q = os.path.join(base, d)
        if not os.path.isdir(q):
            continue
        for f in sorted(os.listdir(q)):
            if f.endswith(".csv.gz"):
                p = os.path.join(q, f)
                with gzip.open(p, "rt", encoding="utf-8") as h:
                    coin = h.readline().split()[1]
                out.setdefault(coin, {})[day_num(d)] = p
    return out
