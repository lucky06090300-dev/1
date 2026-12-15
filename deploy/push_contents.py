"""逐文件通过 GitHub Contents API 提交（最稳，缺点是每个文件一个 commit）。

用法：
    set GH_TOKEN=<token>
    .venv\\Scripts\\python.exe deploy\\push_contents.py --repo owner/repo
"""

import argparse
import base64
import json
import os
import sys
import urllib.error
import urllib.request

API = "https://api.github.com"
SKIP_DIRS = {".venv", "_debug", "__pycache__", ".git", ".idea", "node_modules"}
SKIP_FILES = {"config.json", "engine.log", ".web_token"}
SKIP_EXT = {".pyc", ".pyo", ".log"}
JUNK = ("probe.txt", "probe2.txt", "x1.txt", "zz_test.txt", "_dbg.py", "_dbg6.py", "_dbg7.py")


def call(method, path, token, payload=None):
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(API + path, data=data, method=method)
    req.add_header("Authorization", "Bearer " + token)
    req.add_header("Accept", "application/vnd.github+json")
    req.add_header("X-GitHub-Api-Version", "2022-11-28")
    if data:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            body = r.read().decode("utf-8")
            return r.status, (json.loads(body) if body else {})
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")[:200]


def collect(root):
    out = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for name in filenames:
            if name in SKIP_FILES or os.path.splitext(name)[1] in SKIP_EXT:
                continue
            full = os.path.join(dirpath, name)
            out.append((os.path.relpath(full, root).replace("\\", "/"), full))
    return sorted(out)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", required=True)
    ap.add_argument("--branch", default="main")
    ap.add_argument("--root", default=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    args = ap.parse_args()

    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    if not token:
        sys.exit("没有 GH_TOKEN")

    files = collect(args.root)
    print("共 %d 个文件" % len(files))
    ok = 0
    for rel, full in files:
        st, cur = call("GET", "/repos/%s/contents/%s?ref=%s" % (args.repo, rel, args.branch), token)
        sha = cur.get("sha") if st == 200 else None
        with open(full, "rb") as f:
            content = base64.b64encode(f.read()).decode()
        payload = {"message": "update " + rel, "content": content, "branch": args.branch}
        if sha:
            payload["sha"] = sha
        st, res = call("PUT", "/repos/%s/contents/%s" % (args.repo, rel), token, payload)
        if st in (200, 201):
            ok += 1
            print("  OK  %s" % rel)
        else:
            print("  FAIL %s -> %s %s" % (rel, st, res))

    # 清掉探测/调试留下的文件
    for junk in JUNK:
        st, cur = call("GET", "/repos/%s/contents/%s?ref=%s" % (args.repo, junk, args.branch), token)
        if st == 200:
            st2, res2 = call(
                "DELETE",
                "/repos/%s/contents/%s" % (args.repo, junk),
                token,
                {"message": "remove " + junk, "sha": cur["sha"], "branch": args.branch},
            )
            print("  删除 %s -> %s" % (junk, st2))

    print("完成 %d/%d 个文件" % (ok, len(files)))


if __name__ == "__main__":
    main()
