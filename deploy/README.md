# 部署到云端 / 手机操作

两种让"电脑关机也能抢"的方式，任选其一。

## 方式 A：云服务器（推荐，手机可操作）

1. 买一台 Ubuntu 22.04 的轻量服务器（1核1G 够用，2核2G 更稳），地区选国内（上海/杭州/广州）
2. 把整个项目目录传到服务器，例如：
   ```
   scp -r ChaoXingReserveSeat-rebuild root@<服务器IP>:/opt/chaoxing
   ```
3. 登录服务器执行：
   ```
   cd /opt/chaoxing
   sudo bash deploy/deploy.sh
   ```
4. 脚本会做：装依赖 → 建 venv → 设时区 Asia/Shanghai → 注册 `chaoxing.timer`（周一~周五 05:58 触发）→ 起 `chaoxing-web.service`（常驻控制台）
5. 手机浏览器打开 `http://<服务器IP>:8000/?k=<token>`（脚本结束时会打印 token，也存在 `.web_token`）

控制台能做的事：改座位号、改时段、立刻抢一次、看实时日志。

常用命令：
```
sudo systemctl start chaoxing.service        # 手动触发一次
systemctl list-timers chaoxing.timer         # 看下次触发时间
tail -n 80 engine.log                        # 看日志
sudo systemctl restart chaoxing-web.service  # 重启控制台
```

### 安全必做
- 服务器安全组只放行 22 和 8000，且 8000 最好改成别的端口（改 `deploy.sh` 里的 `PORT`）
- `config.json`（含账号密码）权限 600，别提交到 Git
- 控制台用 URL 里的 `k` 做口令，泄露了就删 `.web_token` 重启服务换新口令
- 建议给服务器设密钥登录、关掉密码登录

## 方式 B：GitHub Actions（零成本，但不能手机操作）

1. 建一个 **private** 仓库，把项目推上去
2. 仓库 Settings → Secrets and variables → Actions，加两个 secret：
   - `USERNAMES`：学习通账号
   - `PASSWORDS`：学习通密码
3. 定时已在 `.github/workflows/reserve.yml` 里（UTC `58 21 * * 0,1,2,3,4` = 北京时间周一~周五 05:58）
4. 手机只能打开 GitHub 的 Actions 页面看运行记录/结果，不能改座位、不能手动触发（虽然 Actions 页面有 Re-run 按钮）

**代价要知道**：
- GitHub 的定时触发普遍延迟 5~20 分钟，抢 06:00 的号大概率赶不上第一波
- runner 在美国，访问 office.chaoxing.com 延迟 200ms+，抢座速度吃亏
- 免费额度 2000 分钟/月，工作日每天跑最多 61 分钟 → 约 1300 分钟/月，够用但别再加长 ENDTIME

### 方式 B+：让触发变准（解决 B 的延迟问题）

GitHub 自带 cron 排队不可控，但 `workflow_dispatch` 是即时启动的。用外部免费定时器打这个接口：

1. 生成一个 fine-grained PAT：GitHub → Settings → Developer settings → Personal access tokens →
   Fine-grained tokens，只勾这个仓库的 **Actions: Read and write**
2. 打开 cron-job.org（免费，最小间隔 1 分钟，支持自定义 method/headers/body）新建任务：
   - URL：`https://api.github.com/repos/<你的用户名>/<仓库名>/actions/workflows/reserve.yml/dispatches`
   - Method：`POST`
   - Header：`Authorization: Bearer <PAT>`、`Accept: application/vnd.github+json`、
     `Content-Type: application/json`
   - Body：`{"ref":"main"}`
   - 时间：每周一到周五 05:58（cron-job.org 时区可选 Asia/Shanghai）
3. 这样 05:58 触发 → 几十秒内 runner 起来，比原生 cron 准得多

注意：PAT 会存在 cron-job.org 上，只能勾这一个仓库的 Actions 权限，别给全仓库权限。

### 方式 B++：手机上"手动抢一次"

装 GitHub 手机 App（免费）→ 进仓库 → Actions → 选这个 workflow → 右上角 **Run workflow**。
这就是"手机点一下立刻抢"，不需要任何服务器。


## 方式 C：家里旧电脑/树莓派常开（成本最低）

外网访问不做端口映射的话，手机只能在同一 Wi-Fi 下用控制台；要外网就用
`tailscale` 或 `frp` 之类打洞，比 VPS 省事程度差一些。
