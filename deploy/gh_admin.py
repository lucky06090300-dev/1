"""GitHub 管理小工具（走 api.github.com，不需要 git）。

子命令：
  secrets  --repo owner/repo --usernames U --passwords P   写入 Actions secrets（用 PyNaCl 加密）
  trigger  --repo owner/repo [--workflow reserve.yml]       手动触发 workflow_dispatch
  status   --repo owner/repo                                查看最近几次运行状态
  logs     --repo owner/repo [--tail 60]                    下载最近一次运行的日志并打印尾部

token 从环境变量 GH_TOKEN 读。
"""

import argparse
import base64
import io
import json
import os
import sys
import urllib.request
import zipfile

API = "https://api.github.com"


def call(method, path, token, payload=None, raw=False):
    url = API + path
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Authorization", "Bearer " + token)
    req.add_header("Accept", "application/vnd.github+json")
    req.add_header("X-GitHub-Api-Version", "2022-11-28")
    if data:
        req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, timeout=120) as r:
        body = r.read()
    if raw:
        return body
    return json.loads(body.decode()) if body else {}


def set_secret(repo, name, value, token):
    from nacl import encoding, public

    key = call("GET", "/repos/%s/actions/secrets/public-key" % repo, token)
    pub = public.PublicKey(key["key"].encode(), encoding.Base64Encoder())
    sealed = public.SealedBox(pub)
    enc = base64.b64encode(sealed.encrypt(value.encode())).decode()
    call(
        "PUT",
        "/repos/%s/actions/secrets/%s" % (repo, name),
        token,
        {"encrypted_value": enc, "key_id": key["key_id"]},
    )
    print("已写入 secret %s" % name)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["secrets", "trigger", "status", "logs"])
    ap.add_argument("--repo", required=True)
    ap.add_argument("--workflow", default="reserve.yml")
    ap.add_argument("--usernames")
    ap.add_argument("--passwords")
    ap.add_argument("--tail", type=int, default=60)
    args = ap.parse_args()

    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    if not token:
        sys.exit("没有 GH_TOKEN")

    if args.cmd == "secrets":
        if not args.usernames or not args.passwords:
            sys.exit("需要 --usernames 和 --passwords")
        set_secret(args.repo, "USERNAMES", args.usernames, token)
        set_secret(args.repo, "PASSWORDS", args.passwords, token)

    elif args.cmd == "trigger":
        call(
            "POST",
            "/repos/%s/actions/workflows/%s/dispatches" % (args.repo, args.workflow),
            token,
            {"ref": "main"},
        )
        print("已触发 %s" % args.workflow)

    elif args.cmd == "status":
        runs = call("GET", "/repos/%s/actions/runs?per_page=5" % args.repo, token)
        total = runs.get("total_count", 0)
        if not total:
            print("还没有任何运行记录")
            return
        for r in runs["workflow_runs"]:
            print(
                "#%s %s status=%s conclusion=%s %s"
                % (r["run_number"], r["name"], r["status"], r["conclusion"], r["created_at"])
            )

    elif args.cmd == "logs":
        runs = call("GET", "/repos/%s/actions/runs?per_page=1" % args.repo, token)
        if not runs.get("workflow_runs"):
            print("还没有运行记录")
            return
        run = runs["workflow_runs"][0]
        print("=== run #%s status=%s conclusion=%s" % (run["run_number"], run["status"], run["conclusion"]))
        if run["status"] != "completed":
            print("还在跑，稍后再取日志")
        try:
            blob = call("GET", "/repos/%s/actions/runs/%s/logs" % (args.repo, run["id"]), token, raw=True)
            zf = zipfile.ZipFile(io.BytesIO(blob))
            for name in zf.namelist():
                text = zf.read(name).decode("utf-8", "replace")
                lines = [ln for ln in text.splitlines() if ln.strip()]
                print("---- %s ----" % name)
                print("\n".join(lines[-args.tail:]))
        except Exception as e:  # noqa: BLE001
            print("取日志失败：%s" % e)


if __name__ == "__main__":
    main()
