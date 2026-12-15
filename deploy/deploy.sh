#!/usr/bin/env bash
# 超星座位预约：Linux（Ubuntu 20.04+ / Debian 11+）一键部署
# 用法：  sudo bash deploy/deploy.sh
# 作用：  建 venv、装依赖、注册每天 05:58(北京时间) 的 systemd 定时任务、起手机控制台(8000)
set -euo pipefail

cd "$(dirname "$0")/.."
ROOT="$(pwd)"
echo "项目目录：$ROOT"

if [ "$(id -u)" -ne 0 ]; then
  echo "请用 sudo 运行：sudo bash deploy/deploy.sh"
  exit 1
fi

# 1) 时区（定时任务按北京时间触发）
timedatectl set-timezone Asia/Shanghai || true

# 2) 依赖
apt-get update -y
apt-get install -y python3 python3-venv python3-pip
python3 -m venv .venv
.venv/bin/pip install --upgrade pip
.venv/bin/pip install -r requirements.txt

# 3) 首次生成 web token（控制台访问口令）
if [ ! -f .web_token ]; then
  .venv/bin/python -c "import secrets,pathlib;pathlib.Path('.web_token').write_text(secrets.token_urlsafe(12))"
fi
chmod 600 .web_token config.json

# 4) systemd 定时抢座（周一~周五 05:58）
cat > /etc/systemd/system/chaoxing.service <<EOF
[Unit]
Description=Chaoxing seat reserve (engine mode)

[Service]
Type=oneshot
WorkingDirectory=$ROOT
Environment=PYTHONIOENCODING=utf-8
ExecStart=$ROOT/.venv/bin/python $ROOT/main.py -m engine
StandardOutput=append:$ROOT/engine.log
StandardError=append:$ROOT/engine.log
TimeoutStartSec=7200
EOF

cat > /etc/systemd/system/chaoxing.timer <<EOF
[Unit]
Description=Run chaoxing reserve every weekday 05:58 CST

[Timer]
OnCalendar=Mon-Fri 05:58:00
Persistent=true
Unit=chaoxing.service

[Install]
WantedBy=timers.target
EOF

# 5) 常驻手机控制台
cat > /etc/systemd/system/chaoxing-web.service <<EOF
[Unit]
Description=Chaoxing web console
After=network.target

[Service]
Type=simple
WorkingDirectory=$ROOT
Environment=PYTHONIOENCODING=utf-8
Environment=PORT=8000
ExecStart=$ROOT/.venv/bin/python $ROOT/webconsole.py
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
systemctl enable --now chaoxing.timer
systemctl enable --now chaoxing-web.service

echo
echo "部署完成。"
echo "下一定时： $(systemctl list-timers chaoxing.timer --no-pager | grep chaoxing || true)"
echo "控制台：   http://<服务器IP>:8000/?k=$(cat .web_token)"
echo "看日志：   tail -n 80 $ROOT/engine.log"
echo "手动跑一次：sudo systemctl start chaoxing.service"
