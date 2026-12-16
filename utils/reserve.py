from utils import AES_Encrypt, generate_captcha_key, verify_param, CAPTCHA_ID
import json
import requests
import re
import time
import logging
import datetime
from urllib.parse import quote

CAPTCHA_VERSION = "1.1.18"
# Python 3.8 没有 zoneinfo，用固定偏移；中国无夏令时，+08:00 恒定正确
TZ_CST = datetime.timezone(datetime.timedelta(hours=8))


def now_cst():
    return datetime.datetime.now(TZ_CST)


def mask(s):
    return s[:3] + "***" + s[-2:] if len(s) > 5 else "***"


def unwrap_jsonp(text):
    text = text.strip()
    m = re.match(r"^[^(]*\((.*)\)\s*$", text, re.S)
    return json.loads(m.group(1) if m else text)


def get_date(day_offset: int = 0):
    today = now_cst().date()
    offset_day = today + datetime.timedelta(days=day_offset)
    return offset_day.strftime("%Y-%m-%d")


class reserve:
    def __init__(
        self,
        sleep_time=0.2,
        max_attempt=50,
        enable_slider=False,
        reserve_next_day=False,
    ):
        self.login_page = (
            "https://passport2.chaoxing.com/mlogin?loginType=1&newversion=true&fid="
        )
        self.url = (
            "https://office.chaoxing.com/front/third/apps/seat/code?id={}&seatNum={}"
        )
        self.submit_url = "https://office.chaoxing.com/data/apps/seat/submit"
        self.seat_url = "https://office.chaoxing.com/data/apps/seat/getusedtimes"
        self.login_url = "https://passport2.chaoxing.com/fanyalogin"
        self.token = ""
        self.success_times = 0
        self.fail_dict = []
        self.submit_msg = []
        self.requests = requests.session()
        self.current_roomid = None
        self.current_seat = None
        self.headers = {
            "Referer": "https://office.chaoxing.com/",
            "Host": "captcha.chaoxing.com",
            "Pragma": "no-cache",
            "Sec-Ch-Ua": '"Google Chrome";v="125", "Chromium";v="125", "Not.A/Brand";v="24"',
            "Sec-Ch-Ua-Mobile": "?0",
            "Sec-Ch-Ua-Platform": '"Linux"',
            "Sec-Fetch-Dest": "document",
            "Sec-Fetch-Mode": "navigate",
            "Sec-Fetch-Site": "none",
            "Sec-Fetch-User": "?1",
            "Upgrade-Insecure-Requests": "1",
            "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36",
        }
        self.login_headers = {
            "Accept": "application/json, text/javascript, */*; q=0.01",
            "accept-encoding": "gzip, deflate, br, zstd",
            "cache-control": "no-cache",
            "Connection": "keep-alive",
            "Accept-Language": "zh-CN,zh;q=0.9,en-US;q=0.8,en;q=0.7",
            "User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 10_3_1 like Mac OS X) AppleWebKit/603.1.3 (KHTML, like Gecko) Version/10.0 Mobile/14E304 Safari/602.1 wechatdevtools/1.05.2109131 MicroMessenger/8.0.5 Language/zh_CN webview/16364215743155638",
            "X-Requested-With": "XMLHttpRequest",
            "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
            "Host": "passport2.chaoxing.com",
        }

        self.sleep_time = sleep_time
        self.max_attempt = max_attempt
        self.enable_slider = enable_slider
        self.reserve_next_day = reserve_next_day

    # login and page token
    def _get_page_token(self, url, require_value=False):
        response = self.requests.get(url=url)
        html = response.content.decode("utf-8")
        # matches = re.findall(r"token = \'(.*?)\'", html)
        matches = re.findall(r'id="submit_enc"\s+value="(.*?)"', html)
        value_matches = None
        if require_value:
            value_matches = re.findall(r'value="(.*?)"', html)
            if not matches:
                logging.error(f"Failed to get token from {url}")
                return "", ""
            if not value_matches:
                logging.error(f"Failed to get submit value from {url}")
                return matches[0], ""
        return matches[0] if matches else "", value_matches[0] if value_matches else ""

    def _seat_page_url(self):
        if self.current_roomid and self.current_seat:
            return (
                "http://office.chaoxing.com/front/third/apps/seat/code"
                f"?id={self.current_roomid}&seatNum={self.current_seat}"
            )
        return "http://office.chaoxing.com/"

    def get_login_status(self):
        self.requests.headers = self.login_headers
        self.requests.get(url=self.login_page)

    def login(self, username, password):
        raw_username = username
        parm = {
            "fid": -1,
            "uname": AES_Encrypt(username),
            "password": AES_Encrypt(password),
            "refer": quote(self._seat_page_url(), safe=""),
            "t": True,
        }
        jsons = self.requests.post(url=self.login_url, params=parm)
        try:
            obj = jsons.json()
        except Exception:
            # 服务器偶尔返回 HTML/空内容（风控页或网关报错），不能让它把整个任务打崩
            logging.error(
                "登录接口返回非 JSON 内容（HTTP %s），稍后重试" % jsons.status_code
            )
            return (False, "登录接口返回异常内容")
        if obj.get("status"):
            logging.info(f"User {mask(raw_username)} login successfully")
            return (True, "")
        else:
            msg = obj.get("msg2") or obj.get("msg") or "登录失败"
            logging.info(f"User {mask(raw_username)} login failed. msg={msg}")
            return (False, msg)

    # extra: get roomid
    def roomid(self, encode):
        url = f"https://office.chaoxing.com/data/apps/seat/room/list?cpage=1&pageSize=100&firstLevelName=&secondLevelName=&thirdLevelName=&deptIdEnc={encode}"
        json_data = self.requests.get(url=url).content.decode("utf-8")
        ori_data = json.loads(json_data)
        for i in ori_data["data"]["seatRoomList"]:
            info = f'{i["firstLevelName"]}-{i["secondLevelName"]}-{i["thirdLevelName"]} id为：{i["id"]}'
            print(info)

    # solve captcha

    def resolve_captcha(self):
        logging.info(f"Start to resolve captcha token")
        captcha_token, bg, tp = self.get_slide_captcha_data()
        logging.info(f"Successfully get prepared captcha_token {captcha_token}")
        logging.info(f"Captcha Image URL-small {tp}, URL-big {bg}")
        x = self.x_distance(bg, tp)
        logging.info(f"Successfully calculate the captcha distance {x}")

        params = {
            "captchaId": CAPTCHA_ID,
            "type": "slide",
            "token": captcha_token,
            "textClickArr": json.dumps([{"x": x}]),
            "coordinate": json.dumps([]),
            "runEnv": "10",
            "version": CAPTCHA_VERSION,
            "_": int(time.time() * 1000),
        }
        response = self.requests.get(
            "https://captcha.chaoxing.com/captcha/check/verification/result",
            params=params,
            headers=self.headers,
        )
        data = unwrap_jsonp(response.text)
        logging.info(f"Successfully resolve the captcha token {data}")
        try:
            validate_val = json.loads(data["extraData"])["validate"]
            return validate_val
        except KeyError as e:
            logging.info("Can't load validate value. Maybe server return mistake.")
            return ""

    def get_slide_captcha_data(self):
        url = "https://captcha.chaoxing.com/captcha/get/verification/image"
        timestamp = int(time.time() * 1000)
        capture_key, token = generate_captcha_key(timestamp)
        params = {
            "captchaId": CAPTCHA_ID,
            "type": "slide",
            "version": CAPTCHA_VERSION,
            "captchaKey": capture_key,
            "token": token,
            "referer": self._seat_page_url(),
            "_": timestamp,
            "d": "a",
            "b": "a",
        }
        response = self.requests.get(url=url, params=params, headers=self.headers)

        data = unwrap_jsonp(response.text)
        captcha_token = data["token"]
        bg = data["imageVerificationVo"]["shadeImage"]
        tp = data["imageVerificationVo"]["cutoutImage"]
        return captcha_token, bg, tp

    def x_distance(self, bg, tp):
        import numpy as np
        import cv2

        def cut_slide(slide):
            slider_array = np.frombuffer(slide, np.uint8)
            slider_image = cv2.imdecode(slider_array, cv2.IMREAD_UNCHANGED)
            slider_part = slider_image[:, :, :3]
            mask = slider_image[:, :, 3]
            mask[mask != 0] = 255
            x, y, w, h = cv2.boundingRect(mask)
            cropped_image = slider_part[y : y + h, x : x + w]
            return cropped_image

        c_captcha_headers = {
            "Referer": "https://office.chaoxing.com/",
            "Host": "captcha-b.chaoxing.com",
            "Pragma": "no-cache",
            "Sec-Ch-Ua": '"Google Chrome";v="125", "Chromium";v="125", "Not.A/Brand";v="24"',
            "Sec-Ch-Ua-Mobile": "?0",
            "Sec-Ch-Ua-Platform": '"Linux"',
            "Sec-Fetch-Dest": "document",
            "Sec-Fetch-Mode": "navigate",
            "Sec-Fetch-Site": "none",
            "Sec-Fetch-User": "?1",
            "Upgrade-Insecure-Requests": "1",
            "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36",
        }
        bgc, tpc = self.requests.get(bg, headers=c_captcha_headers), self.requests.get(
            tp, headers=c_captcha_headers
        )
        bg, tp = bgc.content, tpc.content
        bg_img = cv2.imdecode(np.frombuffer(bg, np.uint8), cv2.IMREAD_COLOR)
        tp_img = cut_slide(tp)
        bg_edge = cv2.Canny(bg_img, 100, 200)
        tp_edge = cv2.Canny(tp_img, 100, 200)
        bg_pic = cv2.cvtColor(bg_edge, cv2.COLOR_GRAY2RGB)
        tp_pic = cv2.cvtColor(tp_edge, cv2.COLOR_GRAY2RGB)
        res = cv2.matchTemplate(bg_pic, tp_pic, cv2.TM_CCOEFF_NORMED)
        _, _, _, max_loc = cv2.minMaxLoc(res)
        tl = max_loc
        return tl[0]

    def submit(self, times, roomid, seatid, action):
        self.current_roomid = roomid
        for seat in seatid:
            self.current_seat = seat
            for _ in range(self.max_attempt):
                token, value = self._get_page_token(
                    self.url.format(roomid, seat), require_value=True
                )
                logging.info(f"Get token: {'ok' if token else 'empty'}")
                captcha = self.resolve_captcha() if self.enable_slider else ""
                suc = self.get_submit(
                    self.submit_url,
                    times=times,
                    token=token,
                    roomid=roomid,
                    seatid=seat,
                    captcha=captcha,
                    value=value,
                )
                if suc:
                    return True
                time.sleep(self.sleep_time)
        return False

    def get_submit(self, url, times, token, roomid, seatid, captcha="", value=""):
        delta_day = 1 if self.reserve_next_day else 0
        parm = {
            "roomId": roomid,
            "startTime": times[0],
            "endTime": times[1],
            "day": get_date(delta_day),
            "seatNum": seatid,
            "captcha": captcha,
            "token": token,
            "type": "1",
            "verifyData": "1",
        }
        parm["enc"] = verify_param(parm, value)
        html = self.requests.post(url=url, params=parm).content.decode("utf-8")
        obj = json.loads(html)
        self.submit_msg.append(times[0] + "~" + times[1] + ":  " + str(obj))
        logging.info(f"submit -> success={obj.get('success')} msg={obj.get('msg')}")
        return obj["success"]
