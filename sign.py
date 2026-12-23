"""按实际预约座位匹配固定二维码，并在每段开始时间自动签到。

二维码链接按座位号维护在 .seatbot-sign.json；没有链接的座位只预约、不签到。
脚本只打开超星官方页面并点击明确的“签到”，绝不点击“预约/开始使用”。
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlparse, urlunparse

from utils.seatengine import seat_engine
from utils.reserve import now_cst

ROOT = Path(__file__).resolve().parent
SIGN_CONFIG = ROOT / ".seatbot-sign.json"
PENDING = {0, 9}
SIGNED = {1, 3, 5}


def log(message: str) -> None:
    print(f"[sign] {message}", flush=True)


def load_json(path: Path) -> dict:
    with path.open(encoding="utf-8") as f:
        return json.load(f)


def seat_key(value) -> str:
    text = str(value).strip()
    return str(int(text)) if text.isdigit() else text


def qr_map() -> dict[str, str]:
    raw = load_json(SIGN_CONFIG).get("seat_urls", {})
    return {seat_key(key): value for key, value in raw.items() if value}


def login():
    config_path = ROOT / "config.json"
    if not config_path.exists():
        config_path = ROOT / "config.example.json"
    config = load_json(config_path)["engine"][0]
    username = os.environ.get("USERNAMES", "").split(",")[0].strip() or config["username"]
    password = os.environ.get("PASSWORDS", "").split(",")[0].strip() or config["password"]
    s = seat_engine(
        dept_id_enc=config["deptIdEnc"],
        engine_seat_id=config["seatId"],
        max_attempt=1,
        use_ocr=False,
    )
    s.get_login_status()
    ok, message = s.login(username, password)
    if not ok:
        raise RuntimeError(f"学习通登录失败：{message}")
    log("学习通登录成功")
    return s


def current_reserves(s: seat_engine) -> list[dict]:
    html = s.requests.get(
        f"{s.base}/front/third/apps/seatengine/index",
        params={"seatId": s.engine_seat_id, "fidEnc": s.dept_id_enc},
        timeout=30,
    ).text
    match = re.search(r"seatIdEnc:\s*'([^']+)'", html)
    if not match:
        raise RuntimeError("官方预约首页没有返回 seatIdEnc，登录态可能失效")
    response = s.requests.post(
        f"{s.base}/data/apps/seatengine/index",
        data={
            "r": time.time() * 100 % 100,
            "seatId": s.engine_seat_id,
            "seatIdEnc": match.group(1),
        },
        timeout=30,
    )
    data = response.json()
    if not data.get("success"):
        raise RuntimeError(f"读取预约列表失败：{data.get('msg', response.text[:200])}")
    reserves = data.get("data", {}).get("curReserves") or []
    return [r for r in reserves if isinstance(r, dict)]


def reserve_start(reserve: dict, now: datetime) -> datetime:
    value = reserve["startTime"]
    if isinstance(value, (int, float)) or str(value).isdigit():
        return datetime.fromtimestamp(int(value) / 1000, now.tzinfo)
    hour, minute = str(value).strip().split(":")[:2]
    return now.replace(hour=int(hour), minute=int(minute), second=0, microsecond=0)


def due_reserves(reserves: list[dict], now: datetime) -> list[dict]:
    due = []
    for reserve in reserves:
        try:
            if int(reserve.get("status", -1)) not in PENDING:
                continue
            start = reserve_start(reserve, now)
            # 允许 45 秒时钟/队列误差；晚于开始 25 分钟不再自动重试。
            if timedelta(seconds=-45) <= now - start <= timedelta(minutes=25):
                due.append(reserve)
        except (KeyError, TypeError, ValueError):
            log("跳过一条字段不完整的预约记录")
    return due


def official_sign_url(qr_url: str, reserve: dict, engine_seat_id: str) -> str:
    parsed = urlparse(qr_url)
    if parsed.scheme != "https" or parsed.hostname != "office.chaoxing.com":
        raise RuntimeError("二维码不是超星官方 HTTPS 链接，已停止")
    if parsed.path != "/front/apps/seatengine/code":
        raise RuntimeError("二维码不是座位预约官方路径，已停止")
    query = parse_qs(parsed.query)
    expected = {
        "id": str(reserve.get("roomId")),
        "seatNum": str(int(reserve.get("seatNum"))),
        "seatId": str(engine_seat_id),
    }
    for key, value in expected.items():
        if query.get(key, [""])[0] != value:
            raise RuntimeError(f"二维码与当前预约不匹配：{key}")
    query.update({
        "num": [str(reserve["seatNum"])],
        "reserveId": [str(reserve["id"])],
        "room": [str(reserve["roomId"])],
    })
    return urlunparse(parsed._replace(query=urlencode(query, doseq=True)))


def cookie_jar_for_playwright(s: seat_engine) -> list[dict]:
    cookies = []
    for cookie in s.requests.cookies:
        item = {
            "name": cookie.name,
            "value": cookie.value,
            "path": cookie.path or "/",
            "secure": True,
        }
        if cookie.domain:
            item["domain"] = cookie.domain
        else:
            item["url"] = s.base
        cookies.append(item)
    return cookies


def open_official_page(
    s: seat_engine,
    url: str,
    click_sign: bool,
    allow_empty: bool = False,
) -> str:
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch(
            channel="chrome",
            headless=True,
            args=["--no-sandbox", "--disable-dev-shm-usage"],
        )
        try:
            context = browser.new_context(ignore_https_errors=False)
            context.add_cookies(cookie_jar_for_playwright(s))
            page = context.new_page()
            dialogs = []

            def handle_dialog(dialog) -> None:
                dialogs.append(dialog.message)
                if "签到" in dialog.message and "取消" not in dialog.message:
                    dialog.accept()
                else:
                    dialog.dismiss()

            page.on("dialog", handle_dialog)
            page.goto(url, wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(4000)
            body = page.locator("body").inner_text(timeout=15000)
            log(f"官方页面标题：{page.title()}")
            if not allow_empty and "目前无人使用" in body:
                raise RuntimeError("官方页面未识别到有效待签到订单；未点击预约或开始使用")
            if dialogs:
                log("页面提示：" + " | ".join(dialogs)[:300])
            if click_sign:
                # 只允许明确的签到文字，绝不点击预约、开始使用、退座。
                pattern = re.compile(r"^\s*(签\s*到|确认签到)\s*$")
                candidates = page.get_by_text(pattern)
                for index in range(min(candidates.count(), 10)):
                    candidate = candidates.nth(index)
                    if candidate.is_visible():
                        candidate.click(timeout=10000)
                        log("已点击官方页面“签到”")
                        page.wait_for_timeout(4000)
                        break
                body = page.locator("body").inner_text(timeout=15000)
            return body[-800:]
        finally:
            browser.close()


def verify_signed(s: seat_engine, reserve_id: int) -> bool:
    for _ in range(3):
        time.sleep(2)
        target = next(
            (r for r in current_reserves(s) if str(r.get("id")) == str(reserve_id)),
            None,
        )
        if target and int(target.get("status", -1)) in SIGNED:
            log(f"预约 {reserve_id} 已复核：status={target.get('status')}，签到状态已生效")
            return True
    return False


def run() -> int:
    # 总开关停止时，预约和签到都停止；不增加任何手机设置项。
    settings = load_json(ROOT / ".seatbot-settings.json")
    if not settings.get("enabled", True):
        log("程序总开关已停止，本次不签到")
        return 0
    urls = qr_map()
    s = login()

    if os.environ.get("SIGN_SMOKE", "0").strip().lower() in ("1", "true", "yes"):
        # 只打开无预约 id 的官方二维码页，验证云端浏览器，不触发预约或签到。
        open_official_page(s, next(iter(urls.values())), click_sign=False, allow_empty=True)
        log("BROWSER_SMOKE_OK：云端浏览器可打开官方二维码页，未签到")
        return 0

    now = now_cst()
    reserves = current_reserves(s)
    due = due_reserves(reserves, now)
    log(f"当前待签到订单 {len(due)} 个；已配置 {len(urls)} 个座位二维码")
    failures = 0
    for reserve in due:
        seat = seat_key(reserve.get("seatNum"))
        if seat not in urls:
            log(f"座位 {seat} 尚未配置二维码，本次只预约、不签到")
            continue
        reserve_id = int(reserve["id"])
        try:
            url = official_sign_url(urls[seat], reserve, s.engine_seat_id)
            log(f"开始处理座位 {seat}、预约 {reserve_id}、开始时间 {reserve_start(reserve, now).strftime('%H:%M')}")
            # 官方页面可能自动提交；先只打开，若复核未生效再点击明确的签到按钮。
            open_official_page(s, url, click_sign=False)
            if verify_signed(s, reserve_id):
                continue
            body = open_official_page(s, url, click_sign=True)
            if not verify_signed(s, reserve_id):
                log("页面末尾提示（仅供排查）：" + re.sub(r"\s+", " ", body)[-300:])
                raise RuntimeError("页面操作后订单仍未变为已签到")
        except Exception as exc:
            failures += 1
            log(f"SIGN_FAILED：座位 {seat}、预约 {reserve_id}：{exc}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(run())
