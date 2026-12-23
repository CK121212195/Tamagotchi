# 記録を送る仕組みの試験: この中だけの git の置き場所で、同時に書いた時・つながらない時を試す。
import os
import subprocess

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SH = os.path.join(ROOT, "tools", "data_branch.sh")


def sh(remote, *a, ok=True):
    e = dict(os.environ, DATA_REMOTE=f"file://{remote}", DATA_BRANCH="data", DATA_WAIT="0", GIT_CONFIG_GLOBAL="/dev/null", GIT_CONFIG_SYSTEM="/dev/null")
    r = subprocess.run(["bash", SH, *map(str, a)], env=e, capture_output=True, text=True, timeout=60)
    assert (r.returncode == 0) == ok, r.stdout + r.stderr
    return r.stdout


def put(d, name, txt):
    p = os.path.join(str(d), name)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w") as f:
        f.write(txt)


def files(remote):
    r = subprocess.run(["git", "--git-dir", str(remote), "ls-tree", "-r", "--name-only", "data"], capture_output=True, text=True, check=True)
    return r.stdout.split()


@pytest.fixture
def remote(tmp_path):
    r = tmp_path / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", str(r)], check=True)
    return r


def test_two_jobs_write_at_once(remote, tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    assert "新しく作ります" in sh(remote, "open", a)                    # 2つの仕事が、同時に最初の1回を始めた
    sh(remote, "open", b)
    put(a, "raw/1.json", "1")
    put(b, "site/latest.json", "x")
    sh(remote, "push", a, "記録 1")
    sh(remote, "push", b, "まとめ 1")
    assert files(remote) == ["raw/1.json", "site/latest.json"]
    c, d = tmp_path / "c", tmp_path / "d"
    sh(remote, "open", c)
    sh(remote, "open", d)
    put(c, "raw/2.json", "2")
    put(d, "site/latest.json", "y")
    sh(remote, "push", d, "まとめ 2")
    shallow = subprocess.run(["git", "-C", str(c), "rev-parse", "--is-shallow-repository"], capture_output=True, text=True, check=True).stdout.strip()
    assert shallow == "true"
    sh(remote, "push", c, "記録 2")
    assert files(remote) == ["raw/1.json", "raw/2.json", "site/latest.json"]
    assert "ありません" in sh(remote, "push", c, "変わりなし")
    n = subprocess.run(["git", "--git-dir", str(remote), "log", "--format=%an <%ae> %s", "data"], capture_output=True, text=True, check=True).stdout.splitlines()
    assert len(n) == 4 and all("github-actions[bot]" in x for x in n)


def test_trouble(remote, tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    sh(remote, "open", a)
    put(a, "now.json", "1")
    sh(remote, "push", a, "1")
    sh(remote, "open", a, ok=False)                                     # もう中身のあるフォルダは、上書きしない
    sh(remote, "open", b)
    put(a, "now.json", "2")
    put(b, "now.json", "3")
    sh(remote, "push", a, "2")
    sh(remote, "push", b, "3", ok=False)                                # 同じファイルを書いていたら、黙って消さずに失敗する
    c = tmp_path / "c"
    sh(tmp_path / "nai.git", "open", c, ok=False)                       # つながらない時に「無いから新しく作る」をしない
    assert not os.path.exists(c / ".git")
