import base64
import json
import logging
import os
import re
import time

from utils import verify_param
from utils.reserve import reserve


def time_to_ms(hhmm):
    """把 '08:00' 转成接口要的毫秒数（28800000）"""
    hour, minute = hhmm.split(":")
    return (int(hour) * 3600 + int(minute) * 60) * 1000


def ms_to_time(ms):
    total_minute = ms // 60000
    return "%02d:%02d" % (total_minute // 60, total_minute % 60)


class seat_engine(reserve):
    """超星 seatengine（新版座位引擎）预约客户端"""

    def __init__(
        self, dept_id_enc, engine_seat_id, sleep_time=0.2, max_attempt=20, use_ocr=True
    ):
        super(seat_engine, self).__init__(sleep_time=sleep_time, max_attempt=max_attempt)
        self.dept_id_enc = dept_id_enc
        self.engine_seat_id = engine_seat_id
        self.use_ocr = use_ocr
        self._ocr = None
        self.username = ""
        self.password = ""
        self._relogged = False  # 整轮运行只允许重登一次
        self.last_reason = ""  # 上一轮失败的原因，给上层判断"是否不在放号时段"
        self.time_expired = False  # 服务端明确返回"时段已过/已截止"，再刷 112 个座位也没意义
        self.last_data = {}  # 最近一次 submit 的 data（成功时含 seatReserve）
        self.last_reserve_id = None
        self.base = "https://office.chaoxing.com"
        self.select_url = self.base + (
            "/front/third/apps/seatengine/select?id={}&day={}&backLevel={}"
            "&seatId={}&fidEnc={}&wfwEngineEnc="
        )

    # ---------- 查询 ----------
    def login(self, username, password):
        """登录成功后把 Host 头切回 office，父类登录走的是 passport2"""
        ok, msg = super(seat_engine, self).login(username, password)
        self.requests.headers.update({"Host": "office.chaoxing.com"})
        if ok:
            self.username, self.password = username, password
        return ok, msg

    def _relogin(self):
        """签名盐取不到时先怀疑登录态失效：整轮运行只重登一次，且绝不允许抛异常"""
        if not self.username or self._relogged:
            return False
        self._relogged = True
        logging.info("取不到签名盐，重新登录一次")
        try:
            ok, _ = self.login(self.username, self.password)
        except Exception as exc:  # noqa: BLE001
            logging.warning("重新登录出错：%s" % exc)
            return False
        return ok

    def rooms(self, day):
        params = {
            "time": "",
            "cpage": 1,
            "pageSize": 100,
            "firstLevelName": "",
            "secondLevelName": "",
            "thirdLevelName": "",
            "day": day,
            "deptIdEnc": self.dept_id_enc,
            "seatId": self.engine_seat_id,
        }
        r = self.requests.get(
            self.base + "/data/apps/seatengine/room/list", params=params
        )
        return r.json().get("data", {}).get("seatRoomList", []) or []

    def used_seats(self, room_id, day, start_ms, end_ms):
        params = {
            "seatId": self.engine_seat_id,
            "roomId": room_id,
            "startTime": start_ms,
            "endTime": end_ms,
            "day": day,
        }
        r = self.requests.post(
            self.base + "/data/apps/seatengine/getusedseatnums", data=params
        )
        return r.json()

    def _submit_enc(self, room_id, day, back_level=1):
        """选座页里的签名盐值，形如 md5_uid。官方选座/预约入口固定 backLevel=1
        （index 页跳转 select 时写死 backLevel=1）；2 是其它历史入口，实测新预约用 1。"""
        url = self.select_url.format(
            room_id, day, back_level, self.engine_seat_id, self.dept_id_enc
        )
        html = self.requests.get(url).content.decode("utf-8", "ignore")
        m = re.search(r'id="submit_enc"\s+value="(.*?)"', html)
        if not m:
            logging.error("选座页里没找到 submit_enc，可能登录失效或区域不可预约")
            return ""
        return m.group(1)

    # ---------- 验证码 ----------
    def captcha_image(self, room_id):
        r = self.requests.get(
            self.base + "/data/apps/seatengine/captcha",
            params={"roomId": room_id, "seatId": self.engine_seat_id},
        )
        data = r.json().get("data") or {}
        url = data.get("captchaUrl", "")
        if not url.startswith("data:image"):
            return None
        return base64.b64decode(url.split(",", 1)[1])

    def ask_captcha(self, room_id):
        """把验证码图存到本地并打开，等用户手输"""
        img = self.captcha_image(room_id)
        if not img:
            logging.warning("没取到验证码图片，按空验证码提交")
            return ""
        path = os.path.join(os.environ.get("TEMP", "."), "seat_captcha.jpg")
        with open(path, "wb") as f:
            f.write(img)
        logging.info("验证码已保存：%s" % path)
        try:
            os.startfile(path)  # 自动弹窗打开
        except Exception:
            pass
        return input("请输入验证码（看图输入，回车跳过）: ").strip()

    def ocr(self, img):
        """用 ddddocr 自动识别验证码"""
        if self._ocr is None:
            import ddddocr

            self._ocr = ddddocr.DdddOcr(show_ad=False)
        return self._ocr.classification(img).strip()

    def solve_captcha(self, room_id):
        """优先自动识别，失败或识别不出时退回手动输入"""
        img = self.captcha_image(room_id)
        if not img:
            logging.warning("没取到验证码图片，按空验证码提交")
            return ""
        if self.use_ocr:
            text = ""
            # 验证码固定 4 位，长度不对说明识别漏字，直接换一张重识
            for _ in range(5):
                try:
                    text = self.ocr(img)
                except ImportError:
                    logging.warning("没装 ddddocr，转手动输入：pip install ddddocr")
                    break
                except Exception as e:
                    logging.warning("识别出错(%s)" % e)
                    break
                if len(text) == 4:
                    logging.info("验证码自动识别为 %s" % text)
                    return text
                logging.info("识别结果 %r 位数不对，换一张再试" % text)
                img = self.captcha_image(room_id)
                if not img:
                    break
            if text:
                logging.info("验证码按 %s 提交" % text)
                return text
        path = os.path.join(os.environ.get("TEMP", "."), "seat_captcha.jpg")
        with open(path, "wb") as f:
            f.write(img)
        try:
            os.startfile(path)
        except Exception:
            pass
        return input("请输入验证码（看图输入，回车跳过）: ").strip()

    # ---------- 提交 ----------
    @staticmethod
    def _hhmm(value):
        """submit 接口要的是 "HH:mm" 字符串（前端 time.split('-')[0]），
        不是 getusedseatnums 用的毫秒数。内部时间运算仍用毫秒，只在提交前转换。"""
        if isinstance(value, str):
            return value
        total_minute = int(value) // 60000
        return "%02d:%02d" % (total_minute // 60, total_minute % 60)

    # 服务端明确表示时间窗已关闭：继续换座位/换轮次都不会成功
    TIME_CLOSED_HINTS = ("时间段已过", "预约截止", "超过该使用日期", "不在预约时间", "未到预约时间")

    def _is_time_closed(self, msg):
        return bool(msg) and any(h in msg for h in self.TIME_CLOSED_HINTS)

    def submit(self, room_id, day, seat_num, start_ms, end_ms, back_level=1):
        enc_value = self._submit_enc(room_id, day, back_level)
        if not enc_value:
            return False, "取签名盐失败"
        captcha = self.solve_captcha(room_id)
        payload = {
            "roomId": int(room_id),
            "day": day,
            "startTime": self._hhmm(start_ms),
            "endTime": self._hhmm(end_ms),
            "seatNum": seat_num,
            "captcha": captcha,
            "wyToken": "",
            "wfwEngineEnc": "",
        }
        params = dict(payload)
        params["enc"] = verify_param(payload, enc_value)
        r = self.requests.post(self.base + "/data/apps/seatengine/submit", data=params)
        result = r.json()
        self.last_data = result.get("data") or {}
        seat_reserve = self.last_data.get("seatReserve") if isinstance(self.last_data, dict) else None
        if seat_reserve and seat_reserve.get("id"):
            self.last_reserve_id = seat_reserve.get("id")
        logging.info(
            "submit -> success=%s msg=%s" % (result.get("success"), result.get("msg"))
        )
        return bool(result.get("success")), result.get("msg", "")

    def reserve_seat(self, room_id, seat_nums, day, times):
        """反复重试直到抢到；每次都用新的验证码和新的签名盐"""
        start_ms, end_ms = time_to_ms(times[0]), time_to_ms(times[1])
        for attempt in range(1, self.max_attempt + 1):
            for seat in seat_nums:
                logging.info(
                    "第 %d 次尝试 %s %s~%s" % (attempt, seat, times[0], times[1])
                )
                ok, msg = self.submit(room_id, day, seat, start_ms, end_ms)
                if ok:
                    logging.info("预约成功：%s %s" % (seat, times))
                    return True
                logging.info("失败原因：%s" % msg)
                if "验证码" in msg or "验证" in msg:
                    continue
                time.sleep(self.sleep_time)
        return False

    # ---------- 先约 4 小时，再续约到全天 ----------
    # 学校规则（河南牧业经济学院 4层东）：
    #   首约单次最多 4 小时；14:00 是时段分界，跨 14:00 的区间一律被拒；
    #   14:00 以前靠"续约"(backLevel=1) 往后接，14:00 以后另起一单(backLevel=2) 约同一座位。
    SLOT_BOUNDARY = "14:00"
    CLOSE_TIME = "21:30"

    def _try_block(self, room_id, seat, day, start_ms, end_ms, renew_first=False):
        """约下一段。用户已实测确认：未签到也能对同一座位连续下时间段不重叠的新单，
        官方选座/提交入口统一 backLevel=1，因此链式续段也走同一提交，不再用 2。"""
        rng = self._range_text(start_ms, end_ms)
        last = ""
        ok, msg = self.submit(room_id, day, seat, start_ms, end_ms, 1)
        if ok:
            logging.info("续段成功：%s %s" % (seat, rng))
            return True, "新预约"
        logging.info("续段失败(%s)原因：%s" % (rng, msg))
        return False, msg

    def extend_day(self, room_id, seat, day, times, block_hours=4):
        """首约成功后，用"重新点预约、同一个座位"把后面几段依次约上，一直到 21:30。

        每次从上一段的结束时刻往后接 4 小时；如果这一整段跨 14:00 被拒，
        就切成 [起点~14:00] 再试一次，仍然按新预约提交。
        """
        step = int(block_hours * 3600 * 1000)
        close_ms = time_to_ms(self.CLOSE_TIME)
        boundary_ms = time_to_ms(self.SLOT_BOUNDARY)
        cur = time_to_ms(times[0]) + step  # 首约已经占了 4 小时
        fails = 0
        secured = cur
        while cur < close_ms and fails < 3:
            end_ms = min(cur + step, close_ms)
            ok, _ = self._try_block(room_id, seat, day, cur, end_ms)
            if not ok and cur < boundary_ms < end_ms:
                # 跨 14:00 的整段被拒时，先约到 14:00，再从 14:00 往后接
                ok, _ = self._try_block(room_id, seat, day, cur, boundary_ms)
                if ok:
                    cur = boundary_ms
                    secured = cur
                    end_ms = min(cur + step, close_ms)
                    ok, _ = self._try_block(room_id, seat, day, cur, end_ms)
            if not ok:
                fails += 1
                logging.info("这一段约不上，跳过 %s" % self._range_text(cur, end_ms))
                cur = end_ms
                continue
            fails = 0
            cur = end_ms
            secured = cur
            logging.info("已锁定到 %s" % ms_to_time(secured))
            time.sleep(self.sleep_time)
        logging.info("最终锁定：%s %s~%s" % (seat, times[0], ms_to_time(secured)))
        return secured


    def build_blocks(self, times, block_hours=4):
        """把 08:00~21:30 切成每块 ≤4 小时、且不跨 14:00 分界的若干块"""
        start_ms = time_to_ms(times[0])
        end_ms = time_to_ms(times[1])
        step = int(block_hours * 3600 * 1000)
        boundary_ms = time_to_ms(self.SLOT_BOUNDARY)
        points = [start_ms, end_ms]
        if start_ms < boundary_ms < end_ms:
            points.append(boundary_ms)
        points.sort()
        blocks = []
        for a, b in zip(points, points[1:]):
            cur = a
            while cur < b:
                nxt = min(cur + step, b)
                blocks.append((cur, nxt))
                cur = nxt
        return blocks

    def _range_text(self, start_ms, end_ms):
        return "%s~%s" % (ms_to_time(start_ms), ms_to_time(end_ms))

    def reserve_day(self, room_id, seat_nums, day, times, block_hours=4):
        """先抢第一块（4 小时），再用同一个座位把后面几段依次约上，接到 21:30"""
        blocks = self.build_blocks(times, block_hours)
        if not blocks:
            logging.error("时间段配置有误：%s" % (times,))
            return False

        # 1) 首约：多座位按顺序试第一块
        booked = None
        self.last_reason = ""
        salt_fails = 0
        attempt = 0
        while attempt < self.max_attempt and not booked:
            attempt += 1
            hit_salt = False
            for seat in seat_nums:
                logging.info(
                    "首约第 %d 次 %s %s" % (attempt, seat, self._range_text(*blocks[0]))
                )
                ok, msg = self.submit(room_id, day, seat, blocks[0][0], blocks[0][1], 1)
                self.last_reason = msg or self.last_reason
                if ok:
                    booked = seat
                    logging.info("首约成功：%s %s" % (seat, self._range_text(*blocks[0])))
                    break
                logging.info("首约失败原因：%s" % msg)
                if self._is_time_closed(msg):
                    self.time_expired = True
                    logging.warning("服务端判定时间窗不可约（%s），不再换座位重试" % msg)
                    return False
                if "取签名盐失败" in msg:
                    # 可能只是登录态过期：先重登一次；连坏 3 次才认定不在放号时段
                    hit_salt = True
                    salt_fails += 1
                    break
                time.sleep(self.sleep_time)
            if booked:
                break
            if hit_salt:
                if salt_fails >= 2 or not self._relogin():
                    return False
                time.sleep(1)
        if not booked:
            return False

        # 2) 往后接：同一个座位依次"重新预约"下一段 4 小时，一直接到 21:30
        #    （跟 App 里退出选座页、再点一次预约、选同一个座位是同一个动作）
        self.extend_day(room_id, booked, day, times, block_hours)
        return True
