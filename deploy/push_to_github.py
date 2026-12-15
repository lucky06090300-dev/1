"""把项目文件通过 GitHub API 提交到仓库（不需要 git，适合 github.com 直连不通的网）。

用法（在项目目录执行）：
    set GH_TOKEN=<你的 token>
    .venv\\Scripts\\python.exe deploy\\push_to_github.py --repo lucky06090300-dev/1
只上传代码与配置模板；config.json（含账号密码）、.venv、_debug、日志全部自动跳过。
"""

import argparse
import base64
import json
import os
import sys
import time
import urllib.error
import urllib.request

API = "https://api.github.com"
SKIP_DIRS = {".venv", "_debug", "__pycache__", ".git", ".idea", "node_modules"}
SKIP_FILES = {"config.json", "engine.log", ".web_token"}
SKIP_EXT = {".pyc", ".pyo", ".log"}


def call(method, path, token, payload=None):
    url = API + path
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Authorization", "Bearer " + token)
    req.add_header("Accept", "application/vnd.github+json")
    req.add_header("X-GitHub-Api-Version", "2022-11-28")
    if data:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            body = r.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "replace")[:300]
        raise RuntimeError("%s %s -> HTTP %s %s" % (method, path, e.code, detail))
    return json.loads(body) if body else {}


def collect(root):
    out = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for name in filenames:
            if name in SKIP_FILES or os.path.splitext(name)[1] in SKIP_EXT:
                continue
            full = os.path.join(dirpath, name)
            rel = os.path.relpath(full, root).replace("\\", "/")
            out.append((rel, full))
    return sorted(out)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", required=True, help="owner/repo")
    ap.add_argument("--branch", default="main")
    ap.add_argument("--message", default="seat engine: 首次上传")
    ap.add_argument("--root", default=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    ap.add_argument("--dry", action="store_true", help="只列出将要上传的文件")
    args = ap.parse_args()

    files = collect(args.root)
    print("将上传 %d 个文件：" % len(files))
    for rel, _ in files:
        print("  " + rel)
    if args.dry:
        return

    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    if not token:
        sys.exit("没有 GH_TOKEN 环境变量，先 set GH_TOKEN=<token>")

    ref = call("GET", "/repos/%s/git/ref/heads/%s" % (args.repo, args.branch), token)
    base_commit = ref["object"]["sha"]
    base_tree = call("GET", "/repos/%s/git/commits/%s" % (args.repo, base_commit), token)["tree"]["sha"]

    tree_items = []
    blob_map = {}
    for rel, full in files:
        with open(full, "rb") as f:
            raw = f.read()
        blob = call(
            "POST",
            "/repos/%s/git/blobs" % args.repo,
            token,
            {"content": base64.b64encode(raw).decode(), "encoding": "base64"},
        )
        blob_map[rel] = blob["sha"]
        print("  上传 " + rel)

    # 组装成目录树：GitHub 的 trees 接口不接受跨多层的路径，必须自底向上逐层建树
    root = {}
    for rel, sha in blob_map.items():
        parts = rel.split("/")
        node = root
        for p in parts[:-1]:
            node = node.setdefault(p, {})
        node[parts[-1]] = sha

    def make_tree(node):
        entries = []
        for name, val in node.items():
            if isinstance(val, dict):
                entries.append(
                    {"path": name, "mode": "040000", "type": "tree", "sha": make_tree(val)}
                )
            else:
                entries.append({"path": name, "mode": "100644", "type": "blob", "sha": val})
        return call("POST", "/repos/%s/git/trees" % args.repo, token, {"tree": entries})["sha"]

    root_entries = []
    for name, val in root.items():
        if isinstance(val, dict):
            root_entries.append(
                {"path": name, "mode": "040000", "type": "tree", "sha": make_tree(val)}
            )
        else:
            root_entries.append({"path": name, "mode": "100644", "type": "blob", "sha": val})
    # 顺手清掉仓库里遗留的探测文件（只删确实存在的，删不存在的会 422）
    for junk in ("probe2.txt", "probe.txt", "x1.txt"):
        try:
            call("GET", "/repos/%s/contents/%s" % (args.repo, junk), token)
        except RuntimeError:
            continue
        root_entries.append({"path": junk, "mode": "100644", "type": "blob", "sha": None})

    tree = call(
        "POST",
        "/repos/%s/git/trees" % args.repo,
        token,
        {"base_tree": base_tree, "tree": root_entries},
    )
    commit = call(
        "POST",
        "/repos/%s/git/commits" % args.repo,
        token,
        {"message": args.message, "tree": tree["sha"], "parents": [base_commit]},
    )
    # 更新分支指针。新提交刚创建时 GitHub 偶发 404（副本尚未同步），重试几次
    ref_path = "/repos/%s/git/refs/heads/%s" % (args.repo, args.branch)
    last_err = None
    for i in range(6):
        try:
            call("PATCH", ref_path, token, {"sha": commit["sha"], "force": True})
            last_err = None
            break
        except RuntimeError as e:
            last_err = e
            print("  更新分支失败（第 %d 次）：%s，等 3 秒重试" % (i + 1, e))
            time.sleep(3)
    if last_err:
        raise last_err
    print("完成：https://github.com/%s/tree/%s" % (args.repo, args.branch))


if __name__ == "__main__":
    main()
