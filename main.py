import json
import time
import argparse
import os
import re
import logging
from datetime import datetime, timedelta

logging.basicConfig(
    level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s"
)


from utils import reserve, get_user_credentials
from utils.seatengine import seat_engine
from utils.reserve import now_cst, get_date, mask


def get_current_time():
    return now_cst().strftime("%H:%M:%S")


def get_current_dayofweek():
    return now_cst().strftime("%A")


# ---------- 手机手动触发（GitHub Actions workflow_dispatch）用的环境变量 ----------
def _env(name, default=""):
    value = os.environ.get(name)
    return (value if value is not None else default).strip()


def _is_dispatch():
    """只有手机上点「Run workflow」手动触发时，才读这些覆盖参数"""
    return _env("EVENT_NAME") == "workflow_dispatch"


def _flag(name, default=False):
    value = _env(name).lower()
    if not value:
        return default
    return value in ("1", "true", "yes", "on", "y")


def _hhmm(text, fallback):
    """把手机上手输的 8:00 / 08:00:00 统一成 HH:MM，非法就用默认值"""
    match = re.match(r"^(\d{1,2})[:：](\d{2})(?:[:：]\d{2})?$", text or "")
    if not match:
        return fallback
    hour, minute = int(match.group(1)), int(match.group(2))
    if hour > 23 or minute > 59:
        return fallback
    return "%02d:%02d" % (hour, minute)


def _target_date(text, next_day=False):
    """手机面板可用 YYYY-MM-DD 指定日期；留空沿用今天/明天开关。"""
    value = (text or "").strip()
    if value:
        try:
            return datetime.strptime(value, "%Y-%m-%d").strftime("%Y-%m-%d"), True
        except ValueError:
            logging.warning("预约日期 %r 格式不正确，应为 YYYY-MM-DD；本次按默认日期处理", value)
    return get_date(1 if next_day else 0), False


def _seat_list(text):
    """把 '85, 086 087' 解析成 ['085','086','087']，统一 3 位补零"""
    parts = [p for p in re.split(r"[,，、;；\s]+", text or "") if p]
    nums = []
    for part in parts:
        if part.isdigit():
            num = part.zfill(3) if len(part) <= 3 else part
            if num not in nums:
                nums.append(num)
        else:
            logging.warning("座位号 %r 不是纯数字，忽略" % part)
    return nums


def _all_seats():
    """4 层东全房间：先 080~100（老习惯），剩下 001~112 依次补在后面"""
    everyone = ["%03d" % i for i in range(1, ROOM_SEAT_MAX + 1)]
    rest = [s for s in everyone if s not in PREFERRED_SEATS]
    return list(PREFERRED_SEATS) + rest


def _seat_slice(seats, offset, size):
    """把座位表切成一轮 size 个、按 offset 滚动，几轮下来覆盖整张表"""
    if len(seats) <= size:
        return list(seats)
    total = len(seats)
    start = offset % total
    return [seats[(start + i) % total] for i in range(size)]


SLEEPTIME = 0.2  # 每次抢座的间隔
ENDTIME = "07:01:00"  # 旧逻辑用；engine 模式已改成按时长计（见 MAX_RUN_SECONDS）

# ---------- 座位范围（4 层东 12936 一区，共 112 个座位） ----------
ROOM_SEAT_MAX = 112  # 房间容量 112，座位号 001~112
PREFERRED_SEATS = ["%03d" % i for i in range(80, 101)]  # 先按老习惯试 080~100
SEAT_PASS_SIZE = 30  # 每轮最多试 30 个座位，几轮滚动着把 112 个都试到（一轮全扫会把接口打爆）
MAX_SEAT_ATTEMPT = 1  # engine 模式：每轮每个座位只提交 1 次，靠换座位+多轮提高命中率

ENABLE_SLIDER = True  # 是否有滑块验证
MAX_ATTEMPT = 5  # 每个座位最大尝试次数
RESERVE_NEXT_DAY = False  # 预约明天而不是今天的
ENABLE_OCR = True  # seatengine 模式：True 自动识别验证码，False 手动输入
STARTTIME = "06:00:00"  # engine 模式：等到这个时刻才开始抢，留空则立即开始
MAX_ROUND = 60  # engine 模式：最多抢多少轮，防止无限重试
MAX_RUN_SECONDS = 900  # engine 模式：单次运行最多抢 15 分钟（不依赖钟点，晚启动照样抢）
FAST_ROUNDS = 15  # 前 15 轮按 SLEEPTIME 连发抢号
SLOW_SLEEP = 3  # 之后的轮次间隔 3 秒，避免高频打接口


def login_and_reserve(users, usernames, passwords, action, success_list=None):
    logging.info(
        f"Global settings: \nSLEEPTIME: {SLEEPTIME}\nENDTIME: {ENDTIME}\nENABLE_SLIDER: {ENABLE_SLIDER}\nRESERVE_NEXT_DAY: {RESERVE_NEXT_DAY}"
    )
    if action and len(usernames.split(",")) != len(users):
        raise Exception("user number should match the number of config")
    if success_list is None:
        success_list = [False] * len(users)
    current_dayofweek = get_current_dayofweek()
    for index, user in enumerate(users):
        username, password, times, roomid, seatid, daysofweek = user.values()
        if action:
            username, password = (
                usernames.split(",")[index],
                passwords.split(",")[index],
            )
        if current_dayofweek not in daysofweek:
            logging.info("Today not set to reserve")
            continue
        if not success_list[index]:
            logging.info(
                f"----------- {mask(username)} -- {times} -- {seatid} try -----------"
            )
            s = reserve(
                sleep_time=SLEEPTIME,
                max_attempt=MAX_ATTEMPT,
                enable_slider=ENABLE_SLIDER,
                reserve_next_day=RESERVE_NEXT_DAY,
            )
            s.get_login_status()
            ok, msg = s.login(username, password)
            if not ok:
                logging.error(f"LOGIN FAILED: {msg}")
                continue
            s.requests.headers.update({"Host": "office.chaoxing.com"})
            suc = s.submit(times, roomid, seatid, action)
            success_list[index] = suc
    return success_list


def main(users, action=False):
    current_time = get_current_time()
    logging.info(f"start time {current_time}, action {'on' if action else 'off'}")
    attempt_times = 0
    usernames, passwords = None, None
    if action:
        usernames, passwords = get_user_credentials(action)
    success_list = None
    current_dayofweek = get_current_dayofweek()
    today_reservation_num = sum(
        1 for d in users if current_dayofweek in d.get("daysofweek")
    )
    while current_time < ENDTIME:
        attempt_times += 1
        success_list = login_and_reserve(
            users, usernames, passwords, action, success_list
        )
        print(
            f"attempt time {attempt_times}, time now {current_time}, success list {success_list}"
        )
        current_time = get_current_time()
        if sum(success_list) == today_reservation_num:
            print(f"reserved successfully!")
            return


def debug(users, action=False):
    logging.info(
        f"Global settings: \nSLEEPTIME: {SLEEPTIME}\nENDTIME: {ENDTIME}\nENABLE_SLIDER: {ENABLE_SLIDER}\nRESERVE_NEXT_DAY: {RESERVE_NEXT_DAY}"
    )
    logging.info(f" Debug Mode start! , action {'on' if action else 'off'}")
    if action:
        usernames, passwords = get_user_credentials(action)
    current_dayofweek = get_current_dayofweek()
    for index, user in enumerate(users):
        username, password, times, roomid, seatid, daysofweek = user.values()
        if type(seatid) == str:
            seatid = [seatid]
        if action:
            username, password = (
                usernames.split(",")[index],
                passwords.split(",")[index],
            )
        if current_dayofweek not in daysofweek:
            logging.info("Today not set to reserve")
            continue
        logging.info(
            f"----------- {mask(username)} -- {times} -- {seatid} try -----------"
        )
        s = reserve(
            sleep_time=SLEEPTIME,
            max_attempt=MAX_ATTEMPT,
            enable_slider=ENABLE_SLIDER,
            reserve_next_day=RESERVE_NEXT_DAY,
        )
        s.get_login_status()
        ok, msg = s.login(username, password)
        if not ok:
            logging.error(f"LOGIN FAILED: {msg}")
            return
        s.requests.headers.update({"Host": "office.chaoxing.com"})
        suc = s.submit(times, roomid, seatid, action)
        if suc:
            return


def _seatbot_settings():
    """手机「预约设置」保存的配置；不包含账号密码。"""
    defaults = {"enabled": True, "seat_num": "ALL", "time_start": "08:00", "time_end": "21:30", "start_at": "06:00"}
    path = os.path.join(os.path.dirname(__file__), ".seatbot-settings.json")
    try:
        with open(path, "r", encoding="utf-8") as f:
            saved = json.load(f)
        if isinstance(saved, dict):
            defaults.update({k: saved[k] for k in defaults if k in saved})
    except (OSError, ValueError):
        pass
    return defaults


def engine(users, action=False):
    """按手机保存的设置预约当天座位；enabled=false 时无限期暂停。"""
    dispatch = _is_dispatch()
    settings = _seatbot_settings()
    if settings.get("enabled") is False:
        logging.info("手机总开关已关闭，自动预约无限期暂停；在手机设置中填 true 可恢复")
        return
    day = get_date(0)
    if dispatch:
        raw_start = _env("START_AT") or str(settings.get("start_at") or "06:00")
        start_at = _hhmm(raw_start, "06:00")
        if start_at:
            start_at = start_at + ":00"
        end_at = "23:59:59"  # 手动触发不受 06:00~07:01 这个抢号窗口限制
        force = _flag("FORCE", False)
    else:
        # 本地兜底任务可以额外指定更晚的开抢时刻（run_engine.bat 里的 START_AT=06:15），
        # 避免和云端 06:00:00 同时登录同一账号
        start_at = _hhmm(str(settings.get("start_at") or "06:00"), "06:00") + ":00"
        local_start = _env("START_AT")
        if local_start:
            parsed = _hhmm(local_start, "")
            if parsed:
                start_at = parsed + ":00"
        end_at = ENDTIME
        force = False
    logging.info(
        "engine 模式启动，ENABLE_OCR: %s，单次最长抢 %d 分钟，最多 %d 轮%s"
        % (
            ENABLE_OCR,
            MAX_RUN_SECONDS // 60,
            MAX_ROUND,
            "（手机手动触发）" if dispatch else "",
        )
    )
    pending = []
    usernames, passwords = (None, None)
    if action:
        # GitHub Actions 场景：账号密码从 repository secrets 注入，不落仓库
        usernames, passwords = get_user_credentials(action)
    for idx, user in enumerate(users):
        username, password = user["username"], user["password"]
        if action and usernames:
            parts_u = usernames.split(",")
            parts_p = passwords.split(",")
            if idx >= len(parts_u) or idx >= len(parts_p):
                logging.error("secrets 里账号数量不够，跳过第 %d 个" % (idx + 1))
                continue
            username = parts_u[idx].strip()
            password = parts_p[idx].strip()
            user["username"] = username  # 只为了日志能脱敏显示真实账号
        if settings is not None:
            # 手机保存的座位号 / 时段同时作用于自动任务；环境变量仍可临时覆盖
            seat_text = _env("SEAT_NUM") or str(settings.get("seat_num") or "ALL")
            if seat_text:
                nums = _seat_list(seat_text)
                if nums:
                    user["seatNum"] = nums
                else:
                    logging.warning("座位号 %r 解析不出来，改用默认" % seat_text)
            t_start = _env("TIME_START") or str(settings.get("time_start") or "08:00")
            t_end = _env("TIME_END") or str(settings.get("time_end") or "21:30")
            if t_start or t_end:
                current = list(user["time"])
                low = _hhmm(t_start, current[0]) if t_start else current[0]
                high = _hhmm(t_end, current[-1]) if t_end else current[-1]
                user["time"] = [low, high]
            logging.info(
                "本次参数：日期 %s，座位 %s，时段 %s~%s"
                % (day, "/".join(user["seatNum"]), user["time"][0], user["time"][1])
            )
        weekday_used = datetime.strptime(day, "%Y-%m-%d").strftime("%A")
        if weekday_used not in user["daysofweek"] and not force:
            logging.info("%s 预约日 %s 不在预约日里，跳过（周末运行请将 force 填 true）" % (mask(user["username"]), day))
            continue
        seat_nums = user["seatNum"]
        if isinstance(seat_nums, str):
            seat_nums = [seat_nums]
        if seat_nums and str(seat_nums[0]).strip().upper() in ("ALL", "全部", "全"):
            # 选座范围放开到 4 层东整个房间（112 个座位），实测有效后再缩小
            seat_nums = _all_seats()
            logging.info("座位范围：4 层东全房间 %d 个（先试 %s）" % (len(seat_nums), "/".join(PREFERRED_SEATS[:3])))
        s = seat_engine(
            dept_id_enc=user["deptIdEnc"],
            engine_seat_id=user["seatId"],
            sleep_time=SLEEPTIME,
            max_attempt=MAX_SEAT_ATTEMPT,
            use_ocr=ENABLE_OCR,
        )
        s.get_login_status()
        ok, msg = s.login(username, password)
        if not ok:
            logging.error("LOGIN FAILED: %s" % msg)
            continue
        pending.append((s, user, seat_nums, day))

    # 到点开抢。这里不看"现在几点结束"，只看"从开抢算起抢了多久"：
    # GitHub 的定时任务可能延迟很久才启动（今天就晚了 11 个多小时），
    # 晚到也必须照样抢，绝不能登录完就收工。
    if start_at and get_current_time() < start_at:
        logging.info("等待到 %s 开始抢座（当前 %s）" % (start_at, get_current_time()))
        while get_current_time() < start_at:
            time.sleep(1)
    elif start_at:
        logging.warning(
            "本次启动已晚于 %s（当前 %s），不再等待，直接开始抢座"
            % (start_at, get_current_time())
        )
    attempt_times = 0
    salt_rounds = 0
    deadline = time.monotonic() + MAX_RUN_SECONDS
    while pending and attempt_times < MAX_ROUND and time.monotonic() < deadline:
        attempt_times += 1
        logging.info(
            "第 %d/%d 轮抢座，当前 %s" % (attempt_times, MAX_ROUND, get_current_time())
        )
        still = []
        for s, user, seat_nums, day in pending:
            # 每轮只试一段座位，并按上一轮的终点往后滚，避免一次把 112 个全提交
            order = _seat_slice(seat_nums, (attempt_times - 1) * SEAT_PASS_SIZE, SEAT_PASS_SIZE)
            if len(order) < len(seat_nums):
                logging.info(
                    "本轮座位：%s ~ %s（共 %d 个）"
                    % (order[0], order[-1], len(order))
                )
            if s.reserve_day(
                room_id=user["roomid"], seat_nums=order, day=day, times=user["time"]
            ):
                logging.info("%s 预约成功" % mask(user["username"]))
            elif getattr(s, "time_expired", False):
                logging.error(
                    "%s 服务端判定预约时段已过或未到开放时间，本轮停止（请在放号后、时段开始前运行）"
                    % mask(user["username"])
                )
            else:
                still.append((s, user, seat_nums, day))
        pending = still
        if not pending:
            break
        reasons = [getattr(item[0], "last_reason", "") for item in pending]
        if all("取签名盐失败" in r for r in reasons):
            salt_rounds += 1
            logging.warning(
                "取不到签名盐（第 %d 次），连续 3 次就说明当前不在可预约时段"
                % salt_rounds
            )
            if salt_rounds >= 3:
                logging.info("当前不在可预约时段（20:45~次日 06:00），停止尝试")
                break
        else:
            salt_rounds = 0
        # 前 15 轮连发抢号；之后减速，别把接口打成高频访问
        if attempt_times <= FAST_ROUNDS:
            nap = SLEEPTIME
        elif attempt_times <= 30:
            nap = SLOW_SLEEP
        else:
            nap = SLOW_SLEEP * 5
        time.sleep(nap)
    if pending and attempt_times >= MAX_ROUND:
        logging.info("已跑满 %d 轮仍未抢到，停止" % MAX_ROUND)
    elif pending and time.monotonic() >= deadline:
        logging.info("已抢满 %d 分钟仍未抢到，停止" % (MAX_RUN_SECONDS // 60))
    logging.info("engine 模式结束，未成功 %d 个" % len(pending))


def get_roomid(args1, args2):
    username = input("请输入用户名：")
    password = input("请输入密码：")
    s = reserve(
        sleep_time=SLEEPTIME,
        max_attempt=MAX_ATTEMPT,
        enable_slider=ENABLE_SLIDER,
        reserve_next_day=RESERVE_NEXT_DAY,
    )
    s.get_login_status()
    ok, msg = s.login(username=username, password=password)
    if not ok:
        logging.error(f"LOGIN FAILED: {msg}")
        return
    s.requests.headers.update({"Host": "office.chaoxing.com"})
    encode = input("请输入deptldEnc：")
    s.roomid(encode)


if __name__ == "__main__":
    config_path = os.path.join(os.path.dirname(__file__), "config.json")
    parser = argparse.ArgumentParser(prog="Chao Xing seat auto reserve")
    parser.add_argument("-u", "--user", default=config_path, help="user config file")
    parser.add_argument(
        "-m",
        "--method",
        default="reserve",
        choices=["reserve", "debug", "room", "engine"],
        help="for debug",
    )
    parser.add_argument(
        "-a",
        "--action",
        action="store_true",
        help="use --action to enable in github action",
    )
    args = parser.parse_args()
    func_dict = {"reserve": main, "debug": debug, "room": get_roomid, "engine": engine}
    if not os.path.exists(args.user):
        # 仓库里只有 config.example.json（不含账号密码），本地才用 config.json
        example = os.path.join(os.path.dirname(__file__), "config.example.json")
        if os.path.exists(example):
            logging.info("没有 config.json，改用 config.example.json")
            args.user = example
    with open(args.user, "r", encoding="utf-8") as data:
        config_data = json.load(data)
    config_key = "engine" if args.method == "engine" else "reserve"
    func_dict[args.method](config_data[config_key], args.action)
