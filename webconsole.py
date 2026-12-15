"""手机控制台：改座位/时段、手动抢一次、看实时日志。
启动：  .venv/bin/python webconsole.py      （Windows 用 .venv/Scripts/python.exe）
访问：  http://<主机IP>:8000/?k=<token>      token 存在项目根目录的 .web_token
"""
import html
import json
import os
import secrets
import subprocess
import sys

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

ROOT = os.path.dirname(os.path.abspath(__file__))
CONFIG = os.path.join(ROOT, "config.json")
LOG = os.path.join(ROOT, "engine.log")
TOKEN_FILE = os.path.join(ROOT, ".web_token")
PORT = int(os.environ.get("PORT", "8000"))
_running = {"proc": None}


def token():
    if os.path.exists(TOKEN_FILE):
        return open(TOKEN_FILE, encoding="utf-8").read().strip()
    t = secrets.token_urlsafe(12)
    with open(TOKEN_FILE, "w", encoding="utf-8") as f:
        f.write(t)
    return t


def tail(n=200):
    if not os.path.exists(LOG):
        return "(还没有 engine.log)"
    with open(LOG, "r", encoding="utf-8", errors="ignore") as f:
        return "".join(f.readlines()[-n:])


def load_engine():
    with open(CONFIG, encoding="utf-8") as f:
        return json.load(f)


def save_engine(seatnums, time1, time2):
    data = load_engine()
    e = data["engine"][0]
    e["seatNum"] = [s.strip().zfill(3) for s in seatnums.split(",") if s.strip()]
    e["time"] = [time1.strip(), time2.strip()]
    with open(CONFIG, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=4)
    return "已保存：%d 个座位 %s~%s" % (len(e["seatNum"]), e["time"][0], e["time"][1])


PAGE = """<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>座位预约控制台</title>
<style>
*{box-sizing:border-box}
body{background:#0f1115;color:#d7dce3;font:15px/1.6 -apple-system,system-ui;margin:0;padding:14px}
h1{font-size:17px;color:#7ee787;margin:0 0 12px}
h2{font-size:14px;color:#9aa4b2;margin:18px 0 6px}
input{width:100%;padding:10px;border-radius:8px;border:1px solid #2a2f3a;background:#171b22;color:#fff;font-size:15px}
button{padding:11px 16px;border-radius:8px;border:0;background:#2ea043;color:#fff;font-size:15px;margin-right:8px}
button.g{background:#30363d}
pre{background:#0b0d11;border:1px solid #222732;border-radius:8px;padding:10px;
white-space:pre-wrap;word-break:break-all;font:12px/1.5 Menlo,monospace;max-height:46vh;overflow:auto}
.msg{color:#e3b341;font-size:13px;min-height:20px}
</style></head><body>
<h1>座位预约控制台</h1>
<div class="msg">__MSG__</div>

<h2>座位号（逗号分隔，自动补 3 位）</h2>
<form method="post" action="/save?k=__TOKEN__">
<input name="seatnums" value="__SEATS__">
<h2>时段</h2>
<input name="time1" value="__T1__" style="width:45%;display:inline-block">
<span> ~ </span>
<input name="time2" value="__T2__" style="width:45%;display:inline-block">
<p><button class="__S__" type="submit">保存配置</button></p>
</form>

<h2>操作</h2>
<form method="post" action="/run?k=__TOKEN__" style="display:inline">
<button type="submit">立刻抢一次</button>
</form>
<a href="/?k=__TOKEN__"><button class="g" type="button">刷新</button></a>
<p class="msg">房间 __ROOM__ · 状态 __STATE__</p>

<h2>engine.log（每 8 秒自动刷新）</h2>
<pre id="log">__LOG__</pre>
<script>
setInterval(function(){
  fetch('/log?k=__TOKEN__').then(r=>r.text()).then(t=>{document.getElementById('log').textContent=t})
},8000);
</script>
</body></html>"""


class H(BaseHTTPRequestHandler):
    def _send(self, code, body, ctype="text/html; charset=utf-8"):
        data = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _auth(self, q):
        return q.get("k", [""])[0] == token()

    def do_GET(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        if not self._auth(q):
            self._send(403, "token 不对，请用 http://IP:%d/?k=<.web_token 里的值>" % PORT)
            return
        if u.path == "/log":
            self._send(200, tail(), "text/plain; charset=utf-8")
            return
        if u.path not in ("/", "/index.html"):
            self._send(404, "not found")
            return
        e = load_engine()["engine"][0]
        proc = _running["proc"]
        state = "运行中" if proc and proc.poll() is None else (
            "上次退出码 %s" % proc.returncode if proc else "空闲")
        page = (PAGE.replace("__TOKEN__", token())
                    .replace("__SEATS__", html.escape(",".join(e.get("seatNum", []))))
                    .replace("__T1__", html.escape(e["time"][0]))
                    .replace("__T2__", html.escape(e["time"][1]))
                    .replace("__ROOM__", str(e.get("roomid")))
                    .replace("__STATE__", state)
                    .replace("__MSG__", "")
                    .replace("__S__", "")
                    .replace("__LOG__", html.escape(tail())))
        self._send(200, page)

    def do_POST(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        if not self._auth(q):
            self._send(403, "token 不对")
            return
        n = int(self.headers.get("Content-Length") or 0)
        form = parse_qs(self.rfile.read(n).decode("utf-8"))
        msg = ""
        if u.path == "/save":
            msg = save_engine(
                form.get("seatnums", [""])[0],
                form.get("time1", [""])[0],
                form.get("time2", [""])[0],
            )
        elif u.path == "/run":
            proc = _running["proc"]
            if proc and proc.poll() is None:
                msg = "已经在跑，别重复触发"
            else:
                with open(LOG, "a", encoding="utf-8") as f:
                    f.write("\n=== 手动触发 %s ===\n" % __import__("time").strftime("%F %T"))
                env = dict(os.environ, PYTHONIOENCODING="utf-8")
                _running["proc"] = subprocess.Popen(
                    [sys.executable, "main.py", "-m", "engine"],
                    cwd=ROOT, env=env,
                    stdout=open(LOG, "a", encoding="utf-8", errors="ignore"),
                    stderr=subprocess.STDOUT,
                )
                msg = "已触发，看下面日志"
        else:
            self._send(404, "not found")
            return
        e = load_engine()["engine"][0]
        page = (PAGE.replace("__TOKEN__", token())
                    .replace("__SEATS__", html.escape(",".join(e.get("seatNum", []))))
                    .replace("__T1__", html.escape(e["time"][0]))
                    .replace("__T2__", html.escape(e["time"][1]))
                    .replace("__ROOM__", str(e.get("roomid")))
                    .replace("__STATE__", "运行中")
                    .replace("__MSG__", html.escape(msg))
                    .replace("__S__", "")
                    .replace("__LOG__", html.escape(tail())))
        self._send(200, page)

    def log_message(self, fmt, *args):
        pass


if __name__ == "__main__":
    print("访问地址： http://<主机IP>:%d/?k=%s" % (PORT, token()))
    print("token 文件： %s" % TOKEN_FILE)
    ThreadingHTTPServer(("0.0.0.0", PORT), H).serve_forever()
