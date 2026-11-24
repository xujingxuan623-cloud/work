"""QQ 经典农场（电脑版 QQ 小程序）自动收菜、偷菜与管理自家牧场。

用法：
    python farm_bot.py                 正常循环运行
    python farm_bot.py --once          只跑一轮
    python farm_bot.py --test          截一张图，测试每个模板的识别分数
    python farm_bot.py --list-windows  列出所有窗口标题

紧急停止：把鼠标甩到屏幕左上角，或在命令行按 Ctrl+C。
"""
import argparse
import configparser
import datetime as dt
import json
import random
import re
import sys
import threading
import time
from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal

import cv2
import numpy as np

from farmlib import (BASE_DIR, DEBUG_DIR, GameWindow, Hit, Matcher, annotate, drag,
                     human_click, imwrite, list_windows)
import pyautogui  # 放在 farmlib 之后，farmlib 里先设置了 DPI 感知

# 模板角色说明（文件放在 templates/ 下，同一角色可放多张：role.png、role_2.png ...）
ROLES = {
    "harvest_all":  "自家农场的「一键收获」按钮",
    "ripe":         "成熟作物上的「可摘」气泡（自家和好友家通用）",
    "friends":      "自家右下角「好友」按钮",
    "visit":        "好友列表里的「拜访」按钮",
    "panel_close":  "好友列表右上角的关闭 ✕",
    "friend_steal": "好友家底部好友栏里，头像右上角「戴墨镜的小手」= 可以偷",
    "steal_all":    "好友家的「一键偷取」按钮",
    "steal_ripe":   "好友家可偷作物上的图标（不截则用 ripe）",
    "go_home":      "好友家右下角「回家」按钮",
    "empty_tile":   "空地块的中间部分（没有种子堆、没有苗）；紫色地、黄色地各一张",
    "empty_plot":   "空地上偶尔出现的白色小手提示（补充用）",
    "reconnect":    "「网络连接超时」弹窗里的绿色「重新连接」按钮",
    "relogin":      "「账号已在其他地方登录」弹窗里的绿色「重新登录」按钮",
    "task_icon":    "自家左下角「等级提升至…」条上的书本图标（任务入口）",
    "milktea_close": "奶茶店「累计收益」窗口右上角的 ✕（画面停在奶茶店时用来退回农场）",
    "milktea_back": "奶茶店左上角的返回箭头（同上）",
    "plant_confirm": "大作物（占 2x2 地）点了种子后摆放位置用的绿色 ✓",
    "plant_cancel": "大作物摆放时的红色 ✗",
    "farm_all":     "「一键务农」按钮（自家、好友家通用）",
    "friend_help":  "好友家底部好友栏里，头像右上角「小农夫」= 需要帮忙",
    "ranch_enter":  "自家农场右上角「进入牧场」入口",
    "ranch_exit":   "牧场右上角「返回农场」按钮",
    "ranch_produce": "自家牧场围栏下方的「一键生产」按钮",
    "ranch_harvest": "自家牧场围栏下方的「一键收获」按钮",
    "ranch_feed":   "牧草机上方的绿色牧草气泡",
    "ranch_grass_menu": "「添加牧草」弹窗的标题",
    "ranch_grass_add": "「添加牧草」弹窗里的「添加」按钮",
    "ranch_grass_close": "「添加牧草」弹窗右上角关闭按钮",
    "ranch_shop": "自家牧场底栏的「商店」按钮",
    "ranch_cubs": "牧场商店的「幼崽」标签",
    "ranch_shop_close": "牧场商店右上角关闭按钮",
    "ranch_order": "幼崽购买弹窗的「购买」标题",
    "ranch_order_close": "幼崽购买弹窗右上角关闭按钮",
    "ranch_order_confirm": "幼崽购买弹窗的绿色「确定」按钮",
    "ranch_order_coin": "幼崽购买总价前的黄色牧场金币图标",
    "ranch_autoplace": "购买面板上「自动放入窝/棚」的文字",
    "ranch_autoplace_checked": "「自动放入窝/棚」左侧已勾选的复选框",
    "ranch_card_open": "商城中已解锁幼崽卡片的左上角边框",
    "close":        "各种弹窗的关闭 / 确定按钮（可截多张：close.png、close_2.png ...）",
}

# 底部好友栏里，头像中心相对「可偷」小图标中心的偏移（像素，按 452x843 窗口量的）
AVATAR_OFFSET = (-42, 22)
# 空地中心相对白色小手中心的偏移
PLOT_OFFSET = (-27, -4)
# 种子栏：种子图标中心相对数量气泡中心的偏移
SEED_OFFSET = (0, 24)
# 好友家左上角显示好友名字的区域（窗口宽高比例），切换好友时这里会变
NAME_REGION = (0.04, 0.12, 0.35, 0.18)
# 任务书本图标右上角红色数字角标的位置（相对书本模板左上角：x0, y0, x1, y1）
TASK_BADGE_REL = (32, -10, 48, 6)
# 自家右下角「好友求助」气泡右侧小图标的位置（窗口宽高比例）：墨镜小手 = 有好友可偷，小农夫 = 有好友要帮忙
FRIEND_HINT_REGION = (0.80, 0.80, 1.0, 0.88)
# 牧场切换按钮固定在右上角；牧草气泡会随场景移动。
RANCH_MATCH = {
    "ranch_enter": (0.88, (0.66, 0.17, 0.85, 0.27)),
    "ranch_exit": (0.87, (0.66, 0.17, 0.85, 0.27)),
    "ranch_feed": (0.90, (0.05, 0.17, 0.95, 0.68)),
    "ranch_grass_menu": (0.93, (0.36, 0.22, 0.65, 0.30)),
    "ranch_grass_add": (0.93, (0.32, 0.68, 0.70, 0.77)),
    "ranch_grass_close": (0.93, (0.80, 0.20, 0.97, 0.30)),
    "ranch_produce": (0.90, (0.33, 0.59, 0.67, 0.82)),
    "ranch_harvest": (0.90, (0.33, 0.59, 0.67, 0.82)),
}
RANCH_GRASS_REMAINING = (0.34, 0.365, 0.89, 0.400)
RANCH_GRASS_SELECTED = (0.42, 0.532, 0.62, 0.569)
RANCH_ANIMALS = {"chicken": "鸡", "duck": "鸭", "goose": "鹅", "rabbit": "兔子"}   # 住「窝」的
RANCH_SHED_ANIMALS = {"sheep": "羊"}                                                 # 住「棚」的
RANCH_DEFAULT_ANIMAL = "highest"
RANCH_ANIMAL_OPTIONS = {RANCH_DEFAULT_ANIMAL: "单价最高", **RANCH_ANIMALS}
RANCH_SHED_OPTIONS = {RANCH_DEFAULT_ANIMAL: "单价最高", **RANCH_SHED_ANIMALS}
RANCH_KIND_ANIMALS = {"窝": RANCH_ANIMALS, "棚": RANCH_SHED_ANIMALS}
RANCH_SHOP_LIST = (0.05, 0.268, 0.95, 0.974)
RANCH_ORDER_INFO = (140 / 452, 284 / 843, 288 / 452, 333 / 843)
RANCH_ORDER_TOTAL = (0.28, 0.600, 0.75, 0.642)
RANCH_MATCH.update({
    "ranch_shop": (0.88, (0.17, 0.92, 0.33, 0.97)),
    "ranch_cubs": (0.90, (0.17, 0.20, 0.38, 0.255)),
    "ranch_shop_close": (0.92, (0.88, 0.08, 1, 0.15)),
    "ranch_order": (0.94, (0.40, 0.266, 0.60, 0.314)),
    "ranch_order_close": (0.94, (0.81, 0.24, 0.95, 0.315)),
    "ranch_order_confirm": (0.94, (0.31, 0.636, 0.69, 0.709)),
    "ranch_order_coin": (0.93, (0.45, 0.605, 0.69, 0.638)),
    "ranch_autoplace": (0.93, (0.40, 0.705, 0.67, 0.745)),
    "ranch_autoplace_checked": (0.94, (0.33, 0.705, 0.42, 0.745)),
    "ranch_card_open": (0.90, RANCH_SHOP_LIST),
})
for index, (animal, name) in enumerate(RANCH_ANIMALS.items()):
    role = f"ranch_card_{animal}"
    x = (26 + index * 101) / 452
    ROLES[role] = f"牧场商店里已解锁的{name}幼崽卡片"
    RANCH_MATCH[role] = (0.93, (x, 0.27, x + 0.217, 0.39))
# 棚类幼崽卡片：羊在商店第二行第三列
ROLES["ranch_card_sheep"] = "牧场商店里已解锁的羊幼崽卡片（棚）"
RANCH_MATCH["ranch_card_sheep"] = (0.93, (228 / 452, 0.385, 228 / 452 + 0.217, 0.51))


_log_sink = print


def set_log_sink(fn):
    """界面用：把日志输出重定向到别处。"""
    global _log_sink
    _log_sink = fn


def log(msg):
    _log_sink(f"[{dt.datetime.now():%H:%M:%S}] {msg}")


class Stopped(Exception):
    """收到停止信号。"""


STATE_PATH = BASE_DIR / "state.json"   # 跨重启要记住的东西（比如今天的任务奖励领过没有）


def load_state():
    try:
        return json.loads(STATE_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_state(**kv):
    st = load_state()
    st.update(kv)
    try:
        STATE_PATH.write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")
    except OSError:
        pass


def load_config(path=BASE_DIR / "config.ini"):
    cfg = configparser.ConfigParser(inline_comment_prefixes=(";",))
    cfg.read(path, encoding="utf-8-sig")
    return cfg


def parse_pair(s):
    a, b = (float(v) for v in s.split(","))
    return a, b


def in_quiet_hours(spec):
    if not spec.strip():
        return False
    start, end = (int(v) for v in spec.split("-"))
    h = dt.datetime.now().hour
    return start <= h < end if start <= end else (h >= start or h < end)


class FarmBot:
    def __init__(self, cfg, stop_event=None):
        self.cfg = cfg
        self.stop_event = stop_event or threading.Event()
        self.next_round_at = None
        self.rounds = 0          # 统计：完成轮数
        self.friends_stolen = 0  # 统计：偷过的好友家数
        self.planted = 0         # 统计：播种次数
        self.errors = 0
        self.harvests = 0        # 统计：收菜次数
        self.farmed = 0          # 统计：自家一键务农次数
        self.friends_helped = 0  # 统计：帮好友务农家数
        self.reconnects = 0      # 统计：掉线重连次数
        self.lost_rounds = 0     # 连续几轮回不到农场画面
        self.relogins = 0        # 统计：被挤下线后重新登录次数
        self.tasks_claimed = 0   # 统计：领取任务奖励次数
        self.kicked_at = None    # 发现被挤下线的时间
        self.last_task_check = None
        self.ranch_pending = False  # 已尝试进入牧场，尚未确认回到自家农场
        self.ranch_order_pending = {"窝": False, "棚": False}  # 尚未核实上一次购买是否已经放养（窝 / 棚分开记）
        self.tasks_done_day = load_state().get("tasks_done_day")   # 哪天领过每日任务奖励了
        run = cfg["run"]
        self.relogin = run.getboolean("relogin", True)
        self.relogin_wait = run.getfloat("relogin_wait_min", 0)
        self.plant_pause_until = None
        # 好友：平时右下角有提示才去；定时巡逻时每隔 friend_patrol_min 分钟挨个看一遍所有好友
        self.patrol = run.getboolean("friend_patrol", True)
        self.patrol_min = run.getfloat("friend_patrol_min", 60)
        self.patrol_max = run.getint("friend_patrol_max", 100)        # 一次巡逻最多看几位
        self.patrol_pages = run.getint("friend_patrol_pages", 40)     # 好友栏最多往后拖几次
        self.last_patrol = None
        run = cfg["run"]
        self.action_delay = run.getfloat("action_delay", 0.8)
        self.load_delay = run.getfloat("page_load_delay", 2.5)
        self.max_friends = run.getint("max_friends_per_round", 30)
        self.max_pages = run.getint("max_scroll_pages", 8)
        self.debug = run.getboolean("debug", False)

        m = cfg["match"]
        scales = tuple(float(s) for s in m.get("scales", "1.0").split(","))
        thresholds = {k: float(v) for k, v in m.items()
                      if k not in ("default_threshold", "scales")}
        regions = {}
        if cfg.has_section("regions"):
            regions = {k: tuple(float(x) for x in v.split(",")) for k, v in cfg["regions"].items()}
        for role, (threshold, region) in RANCH_MATCH.items():
            thresholds.setdefault(role, threshold)
            regions.setdefault(role, region)
        self.matcher = Matcher(m.getfloat("default_threshold", 0.8), scales, thresholds, regions)

        self.win = GameWindow(cfg["window"].get("title", "QQ经典农场"),
                              cfg["window"].getboolean("activate", True))
        size = cfg["window"].get("client_size", "452x843").strip().lower()
        self.client_size = tuple(int(v) for v in size.split("x")) if size else None
        sc = cfg["friend_bar"]
        self.bar_from = parse_pair(sc.get("scroll_from", "0.85, 0.88"))
        self.bar_to = parse_pair(sc.get("scroll_to", "0.15, 0.88"))
        self.bar_region = tuple(float(x) for x in sc.get("region", "0, 0.83, 1, 0.93").split(","))
        pl = cfg["plant"] if cfg.has_section("plant") else {}
        self.seed_choice = pl.get("seed_choice", "most").strip()
        self.blank_spot = parse_pair(pl.get("blank_spot", "0.13, 0.71"))

    # ---------- 基础动作 ----------
    def check_stop(self):
        if self.stop_event.is_set():
            raise Stopped()

    def sleep(self, base):
        if self.stop_event.wait(base * random.uniform(0.9, 1.15)):
            raise Stopped()

    def grab(self):
        self.check_stop()
        return self.win.grab()

    def find_all(self, screen, role):
        hits = self.matcher.find_all(screen, role)
        if self.debug and hits:
            DEBUG_DIR.mkdir(exist_ok=True)
            imwrite(DEBUG_DIR / f"{dt.datetime.now():%H%M%S_%f}_{role}.png", annotate(screen, hits))
        return hits

    def find(self, screen, role):
        hits = self.find_all(screen, role)
        return hits[0] if hits else None

    def click(self, hit, wait=None, *, jitter=0.25):
        self.check_stop()
        human_click(self.win, hit, jitter=jitter)
        self.sleep(self.action_delay if wait is None else wait)

    def click_role(self, role, wait=None):
        hit = self.find(self.grab(), role)
        if hit:
            self.click(hit, wait)
        return hit is not None

    def wait_for(self, role, timeout=4.0):
        """等某个模板出现在画面上，返回命中或 None。"""
        end = time.time() + timeout
        while True:
            hit = self.find(self.grab(), role)
            if hit or time.time() > end:
                return hit
            self.sleep(0.15)

    def wait_gone(self, role, timeout=3.0):
        """等某个模板从画面上消失（比如点了「一键收获」后按钮消失 = 点成功了）。"""
        end = time.time() + timeout
        while time.time() < end:
            self.sleep(0.15)
            if not self.find(self.grab(), role):
                return True
        return False

    @staticmethod
    def crop_frac(screen, region):
        H, W = screen.shape[:2]
        x0, y0, x1, y1 = region
        return screen[int(y0 * H):int(y1 * H), int(x0 * W):int(x1 * W)]

    def wait_change(self, region, before, timeout=4.0, settle=0.4):
        """等画面某块区域发生变化（比如切换好友后左上角名字变了），变了再稍等 settle 秒让画面稳定。"""
        end = time.time() + timeout
        while time.time() < end:
            self.sleep(0.15)
            cur = self.crop_frac(self.grab(), region)
            if cur.shape == before.shape and np.abs(cur.astype(int) - before).mean() > 6:
                self.sleep(settle)
                return True
        return False

    def click_and_gone(self, role, timeout=3.0):
        """找到就点，并等它消失；返回是否点了。"""
        hit = self.find(self.grab(), role)
        if not hit:
            return False
        self.click(hit, wait=0.1)
        self.wait_gone(role, timeout)
        return True

    def click_until(self, role, expect, tries=3, timeout=3.0):
        """点击 role，直到 expect 出现（点击可能因为画面还在加载被吞掉，所以重试）。"""
        for _ in range(tries):
            hit = self.find(self.grab(), role)
            if hit:
                self.click(hit, wait=0.1)
            if self.wait_for(expect, timeout):
                return True
        return False

    def close_popups(self, rounds=3):
        if not self.matcher.has("close"):
            return
        for _ in range(rounds):
            if not self.click_role("close"):
                return

    def go_home(self):
        if self.click_role("go_home", wait=0.1):
            self.wait_for("friends", timeout=self.load_delay + 3)   # 等自家画面出来就继续
            self.sleep(0.3)
            self.close_popups()

    def click_each(self, role, limit=30):
        """连续点击某类图标直到画面上没有（每次点完重新截图，防止位置变化）。
        同一位置点过一次还在（比如偷不了），就不再点它。"""
        n, clicked = 0, []
        for _ in range(limit):
            hits = [h for h in self.find_all(self.grab(), role)
                    if all(abs(h.x - x) > 8 or abs(h.y - y) > 8 for x, y in clicked)]
            if not hits:
                break
            hit = hits[0]
            clicked.append((hit.x, hit.y))
            self.click(hit, wait=0.25)
            n += 1
        return n

    # ---------- 收自己的菜 ----------
    def harvest_home(self):
        log("检查成熟作物")
        harvested = False
        if self.click_and_gone("harvest_all"):
            log("  点击了一键收获")
            harvested = True
            self.close_popups()
        n = self.click_each("ripe")
        if n:
            log(f"  逐个收获 {n} 次")
            harvested = True
            self.close_popups()
        if harvested:
            self.harvests += 1
            self.sleep(1.0)        # 等收获动画 / 奖励弹窗
            self.ensure_home()     # 有弹窗挡着就处理掉

    # ---------- 种菜 ----------
    def read_seed_bar(self, screen, plot):
        """点空地后弹出的种子栏：返回 [(数量, x, y)]；没弹出种子栏返回 None。
        用 OCR 找「一键种植」当锚点，它上方一排纯数字就是各种子的数量。"""
        import ocr
        H = screen.shape[0]
        y0, y1 = max(0, plot.y - 60), min(H, plot.y + 220)
        words = ocr.read_words(screen[y0:y1])
        anchor = next((w for w in words if "种植" in w[0]), None)
        if anchor is None:
            return None
        ay = int(anchor[2] + y0)
        # 第二遍：只截锚点上方那一条（数量气泡所在行），放大后再识别，单个数字也能认出
        sy0, sy1 = max(0, ay - 105), max(0, ay - 40)
        strip = cv2.resize(screen[sy0:sy1], None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)
        seeds = []
        for text, cx, cy, _ in ocr.read_words(strip):
            n = ocr.to_int(text)
            if n:   # 数量 0 的种子不会显示，读出 0 多半是把图标误认成数字
                seeds.append((n, int(cx / 2), int(cy / 2) + sy0))
        if seeds:   # 只保留和多数气泡在同一行的
            row_y = sorted(s[2] for s in seeds)[len(seeds) // 2]
            seeds = [s for s in seeds if abs(s[2] - row_y) <= 6]
        return sorted(seeds, key=lambda s: s[1])

    def dismiss(self):
        """点一下空白草地，关掉种子栏 / 施肥栏之类的浮层。"""
        _, _, w, h = self.win.client_rect()
        fx, fy = self.blank_spot
        self.click(Hit("blank", 1, int(fx * w) - 4, int(fy * h) - 4, 8, 8), wait=0.8)

    def find_empty_plot(self, skip=()):
        """返回一块空地的点击位置（Hit），没有空地返回 None。skip 里的位置（点过没反应的）不再返回。
        主要靠 empty_tile（空地块中间没有种子堆/幼苗）；白色小手 empty_plot 只是偶尔出现的提示，作为补充。"""
        def fresh(cx, cy):
            return all(abs(cx - sx) > 15 or abs(cy - sy) > 15 for sx, sy in skip)

        for _ in range(5):   # 小手是动画，多看几帧
            screen = self.grab()
            tiles = [t for t in self.find_all(screen, "empty_tile") if fresh(*t.center)]
            if tiles:
                t = max(tiles, key=lambda h: h.score)
                cx, cy = t.center
                return Hit("plot", t.score, cx - 4, cy - 4, 8, 8)
            hand = self.find(screen, "empty_plot")
            if hand:
                cx, cy = hand.center[0] + PLOT_OFFSET[0], hand.center[1] + PLOT_OFFSET[1]
                if fresh(cx, cy):
                    return Hit("plot", hand.score, cx - 4, cy - 4, 8, 8)
            self.sleep(0.2)
        return None

    def save_shot(self, tag, screen=None, keep=40):
        """存一张排查用截图到 debug/<tag>_时间.png，只保留最近 keep 张。"""
        try:
            DEBUG_DIR.mkdir(exist_ok=True)
            imwrite(DEBUG_DIR / f"{tag}_{dt.datetime.now():%m%d_%H%M%S}.png",
                    self.grab() if screen is None else screen)
            old = sorted(DEBUG_DIR.glob(f"{tag}_*.png"))[:-keep]
            for f in old:
                f.unlink()
        except Exception:
            pass

    def plant_home(self):
        """有空地就种：点空地 → 种子栏选数量最多（或第一个）的种子。
        「一键种植」勾选时一次种满所有空地；没勾选或种子不够就再来一次。
        点完种子后核对：种子栏还开着 / 种子数量没变 = 这种种子种不上，换下一种。"""
        if not (self.matcher.has("empty_tile") or self.matcher.has("empty_plot")):
            return
        if self.plant_pause_until and dt.datetime.now() < self.plant_pause_until:
            return
        self.cancel_placement()   # 上次残留的摆放状态先取消，不然点空地没反应
        bad = []        # 本轮种不上的种子（按在种子栏里的 x 位置记）
        last = None     # 上一次点的种子 (数量, x, 当时所有数量)
        dead_plots = []  # 点了没弹出种子栏的空地位置，换别的空地试
        kinds = 0       # 本轮种了几种种子
        # 种子零散时每种只够种几块，要反复「点空地 → 选种子」，所以次数给足
        for _ in range(30):
            plot = self.find_empty_plot(skip=dead_plots)
            if not plot:
                if last:
                    log(f"  空地都种上了（本轮用了 {kinds} 种种子）")
                elif dead_plots:
                    log("  剩下的空地点了都没反应，跳过种菜（截图在 debug/plant_*.png）")
                return
            self.click(plot, wait=0.7)
            screen = self.grab()
            seeds = self.read_seed_bar(screen, plot)
            self.save_shot("plant", screen)
            if seeds is None:
                self.dismiss()
                self.cancel_placement()
                dead_plots.append(plot.center)
                if len(dead_plots) >= 3:
                    log("  连点 3 块空地都没出现种子栏，跳过种菜（截图在 debug/plant_*.png）")
                    return
                log("  点了空地但没出现种子栏，换一块空地再试")
                continue
            counts = sorted(s[0] for s in seeds)
            if last is not None:
                if counts == last[2]:
                    bad.append(last[1])
                    log(f"  数量 {last[0]} 的种子没种上（可能这块地种不了），换一种")
                else:
                    log("  种上了一部分，还有空地，继续")
            if not seeds:
                log("  有空地，但没有种子了，不种")
                self.dismiss()
                return
            cands = [s for s in seeds if all(abs(s[1] - bx) > 12 for bx in bad)]
            if not cands:
                log("  现有种子都种不上，1 小时后再试（截图在 debug/plant_*.png）")
                self.plant_pause_until = dt.datetime.now() + dt.timedelta(hours=1)
                self.dismiss()
                return
            if self.seed_choice == "first":
                n, sx, sy = min(cands, key=lambda s: s[1])
            else:
                n, sx, sy = max(cands, key=lambda s: s[0])
            log(f"  种子数量：{'、'.join(str(s[0]) for s in seeds)}，种数量 {n} 的那种")
            self.click(Hit("seed", 1, sx + SEED_OFFSET[0] - 6, sy + SEED_OFFSET[1] - 6, 12, 12),
                       wait=1.2)
            self.planted += 1
            kinds += 1
            last = (n, sx, counts)
            after = self.grab()
            # 大作物（占 2x2）点了种子后要摆放位置：点 ✓ 才真正种下，放不下就取消换一种
            placed = self.confirm_placement(after)
            # 种子栏如果还开着，说明没种上：直接按“数量没变”处理
            if placed is False or (placed is None and self.read_seed_bar(after, plot) is not None):
                self.save_shot("plant_fail", after)
                self.planted -= 1
                kinds -= 1
                bad.append(sx)
                why = "大作物放不下" if placed is False else "种子栏没关"
                log(f"  点了数量 {n} 的种子但{why}，没种上，换一种")
                cands = [s for s in seeds if all(abs(s[1] - bx) > 12 for bx in bad)]
                if not cands:
                    log("  现有种子都种不上，1 小时后再试（截图在 debug/plant_fail_*.png）")
                    self.plant_pause_until = dt.datetime.now() + dt.timedelta(hours=1)
                    self.dismiss()
                    return
                self.dismiss()
                last = None
        log("  种菜重复次数过多，停止本轮种菜")

    def confirm_placement(self, screen):
        """大作物点了种子后不会直接种，而是出现绿色 ✓ 和红色 ✗ 让你摆放位置。
        返回 None = 没有这一步；True = 点 ✓ 种下了；False = ✓ 点了没用（位置不够），已取消。"""
        ok = self.find(screen, "plant_confirm")
        if not ok:
            return None
        log("  这种是大作物，要确认摆放位置，点 ✓")
        self.click(ok, wait=0.3)
        if self.wait_gone("plant_confirm", timeout=2.5):
            self.sleep(0.6)
            return True
        self.cancel_placement()
        return False

    def cancel_placement(self):
        """还处在摆放状态（有红色 ✗）就点 ✗ 退出。"""
        x = self.find(self.grab(), "plant_cancel")
        if x:
            self.click(x, wait=0.8)
            return True
        return False

    # ---------- 保证在自家农场（掉线 / 弹窗恢复） ----------
    # 画面认不出时，用 OCR 找这些按钮点（越靠前越优先）
    RECOVER_WORDS = ["重新连接", "重连", "重新进入", "重新加载", "重新登录", "重试", "重启",
                     "进入游戏", "开始游戏", "返回游戏", "继续游戏", "回到农场", "返回农场",
                     "我知道了", "知道了", "收下", "领取", "确定", "确认", "关闭"]
    # 画面上有这些字时，不点「确定/确认」（避免误买东西）
    DANGER_WORDS = ["支付", "购买", "充值", "付款", "花费", "消耗", "钻石", "点券"]

    # 升级、解锁新内容、恭喜获得之类的弹窗，底下写着「点击空白处关闭」，没有按钮，点一下就关
    TAP_CLOSE_WORDS = ("空白处", "任意处", "任意位置", "点击屏幕", "点击继续")

    def tap_to_close(self, screen, words=None):
        """画面上有「点击空白处关闭」这类提示就点一下提示文字的位置（在遮罩上，不会点到下面的按钮）。"""
        if self.find(screen, "relogin") or self.find(screen, "reconnect"):
            return False   # 掉线框盖在上面时先交给 ensure_home 重新登录 / 重连，回来再关这个弹窗
        if words is None:
            import ocr
            words = ocr.read_words(screen)
        for text, cx, cy, score in words:
            if score > 0.6 and any(k in text for k in self.TAP_CLOSE_WORDS):
                log(f"  弹出了「{text}」的界面，点一下关掉")
                self.save_shot("popup", screen, keep=20)
                self.click(Hit("text", score, int(cx) - 5, int(cy) - 5, 10, 10), wait=1.5, jitter=0)
                return True
        return False

    def dismiss_tap_popups(self, tries=3):
        """把「点击空白处关闭」类的弹窗都点掉（升级后可能连着弹好几个），返回点了几次。"""
        n = 0
        for _ in range(tries):
            if not self.tap_to_close(self.grab()):
                break
            n += 1
        return n

    def click_text_button(self, screen):
        import ocr
        words = ocr.read_words(screen)
        if self.tap_to_close(screen, words):
            return True
        texts = " ".join(w[0] for w in words)
        danger = any(d in texts for d in self.DANGER_WORDS)
        for key in self.RECOVER_WORDS:
            if danger and key in ("确定", "确认", "领取"):
                continue
            for text, cx, cy, score in words:
                if key in text and len(text) <= len(key) + 4 and score > 0.6:
                    log(f"  点击画面上的「{text}」")
                    self.click(Hit("text", score, int(cx) - 5, int(cy) - 5, 10, 10), wait=3.0)
                    return True
        return False

    @staticmethod
    def is_dimmed(screen):
        """弹窗出现时整个画面会盖一层暗色遮罩：天空和左下草地都变暗。
        （正常画面天空亮度约 235、开着面板约 200，弹窗遮罩下只有约 70）"""
        v = cv2.cvtColor(screen, cv2.COLOR_BGR2HSV)[:, :, 2]
        H, W = v.shape
        sky = v[int(.18 * H):int(.24 * H), int(.33 * W):int(.66 * W)].mean()
        grass = v[int(.735 * H):int(.78 * H), int(.04 * W):int(.27 * W)].mean()
        return sky < 120 and grass < 110

    def ensure_home(self, tries=10):
        """确认现在在自家农场；不在就想办法回来（重新连接、回家按钮、关面板、点确定之类的按钮）。
        注意：弹窗下面的「好友」按钮仍然能认出来，所以先处理掉线 / 弹窗，再判断是否在家。"""
        saved = False
        if self.client_size:
            try:
                _, _, cw, ch = self.win.client_rect()
                if self.win.fix_client_size(*self.client_size):
                    log(f"  农场窗口大小变成了 {cw}x{ch}，已调回 {self.client_size[0]}x{self.client_size[1]}")
                    self.sleep(3)   # 游戏要重新排版，马上点会点不进去
            except Exception:
                pass
        for _ in range(tries):
            screen = self.grab()
            hit = self.find(screen, "relogin")
            if hit:
                if self.kicked_at is None:
                    self.kicked_at = dt.datetime.now()
                    self.save_shot("unknown", screen, keep=20)
                    log("  账号被挤下线了（在其他地方登录）")
                if not self.relogin:
                    log("  自动重新登录已关闭，本轮跳过")
                    self.lost_rounds += 1
                    return False
                due = self.kicked_at + dt.timedelta(minutes=self.relogin_wait)
                if dt.datetime.now() < due:
                    log(f"  按设置等到 {due:%H:%M} 再重新登录，本轮跳过")
                    self.lost_rounds += 1
                    return False
                log("  点击重新登录")
                self.relogins += 1
                self.kicked_at = None
                saved = True
                self.click(hit, wait=0.1)
                self.wait_gone("relogin", timeout=self.load_delay * 3)
                continue
            hit = self.find(screen, "reconnect")
            if hit:
                log("  检测到「网络连接超时」，点击重新连接")
                self.save_shot("unknown", screen, keep=20)
                self.reconnects += 1
                saved = True
                self.click(hit, wait=self.load_delay * 3)
                continue
            # 牧场可能也有「好友」按钮，先处理牧场，再用农场模板和通用弹窗恢复。
            ranch_panel = self.ranch_control(screen, "ranch_grass_menu")
            ranch_exit = self.ranch_control(screen, "ranch_exit")
            ranch_shop = self.ranch_control(screen, "ranch_cubs") or self.ranch_control(screen, "ranch_order")
            if ranch_panel or ranch_exit or ranch_shop or self.ranch_pending:
                # 牧场里升级会弹「等级提升 · 解锁新内容」，没有按钮，要先点一下关掉，不然每轮都判定回不去。
                # 这个弹窗顶部有亮光，画面不一定算「变暗」，所以不看明暗，直接找「点击空白处关闭」
                if self.tap_to_close(screen):
                    saved = True
                    continue
                if ranch_exit and not self.is_dimmed(screen) and self.find(screen, "go_home"):
                    self.click_role("go_home", wait=self.load_delay)
                    continue
                if self.leave_ranch(screen):
                    self.ranch_pending = False
                    self.lost_rounds = 0
                    return True
                self.save_shot("ranch_unknown", keep=20)
                self.lost_rounds += 1
                log("  无法确认已从牧场回到农场，本轮跳过。截图在 debug/ranch_unknown_*.png")
                return False
            # 画面变暗 = 多半有弹窗；能找到按钮就点掉（找不到再按正常画面处理，防止游戏夜景之类误判）
            if self.is_dimmed(screen):
                if not saved:
                    log("  画面变暗，可能有弹窗，截图存到 debug/unknown_*.png")
                    self.save_shot("unknown", screen, keep=20)
                    saved = True
                if self.click_text_button(screen):
                    continue
            if self.find(screen, "friends"):
                if saved:
                    log("  已恢复到自家农场")
                self.lost_rounds = 0
                return True
            if self.find(screen, "go_home"):
                self.go_home()
                continue
            hit = (self.find(screen, "panel_close") or self.find(screen, "close")
                   or self.find(screen, "milktea_close") or self.find(screen, "milktea_back"))
            if hit:
                self.click(hit, wait=1.0)
                continue
            if not saved:
                log("  画面认不出（可能掉线 / 更新 / 弹窗），截图存到 debug/unknown_*.png，尝试恢复")
                self.save_shot("unknown", screen, keep=20)
                saved = True
            if not self.click_text_button(screen):
                self.sleep(4)   # 可能在加载，等一会儿
        self.lost_rounds += 1
        log(f"  无法回到农场画面（已连续 {self.lost_rounds} 轮），本轮跳过。"
            "如果一直这样，请看一下 QQ 农场窗口，截图在 debug/unknown_*.png")
        return False

    # ---------- 偷菜 ----------
    def steal_in_farm(self):
        got = 0
        if self.click_and_gone("steal_all", timeout=2.5):
            got += 1
            self.close_popups()
        role = "steal_ripe" if self.matcher.has("steal_ripe") else "ripe"
        got += self.click_each(role)
        self.close_popups()
        return got

    def in_friend_farm(self, screen=None):
        return self.find(self.grab() if screen is None else screen, "go_home") is not None

    def enter_any_friend(self):
        """从自家 → 好友列表 → 拜访第一个好友，进入好友家（之后用底部好友栏切换）。"""
        if self.in_friend_farm():
            return True
        if not self.click_until("friends", "visit"):
            log("  好友列表没有打开")
            return False
        if not self.click_until("visit", "go_home", timeout=self.load_delay + 2):
            log("  拜访好友失败")
            self.click_role("panel_close")
            return False
        self.sleep(0.6)   # 「回家」按钮先出来，地里的作物 / 按钮稍晚一点
        self.close_popups()
        return True

    def avatar_hit(self, screen, mark):
        """由「可偷」小图标推算出好友头像的位置（点头像切换好友）。"""
        cx, cy = mark.center
        ax, ay = cx + AVATAR_OFFSET[0], cy + AVATAR_OFFSET[1]
        H, W = screen.shape[:2]
        x0, y0 = max(0, ax - 15), max(0, ay - 15)
        x1, y1 = min(W, ax + 15), min(H, ay + 15)
        return Hit("friend", mark.score, x0, y0, x1 - x0, y1 - y0)

    @staticmethod
    def same_face(a, b):
        if a.shape != b.shape:
            return False
        return cv2.matchTemplate(a, b, cv2.TM_CCOEFF_NORMED)[0, 0] > 0.9

    def bar_crop(self, screen):
        H, W = screen.shape[:2]
        x0, y0, x1, y1 = self.bar_region
        return screen[int(y0 * H):int(y1 * H), int(x0 * W):int(x1 * W)]

    def work_in_friend_farm(self, steal, help_):
        """在当前好友家偷菜 / 帮忙务农，返回描述文字。"""
        parts = []
        if steal:
            got = self.steal_in_farm()
            if got:
                self.friends_stolen += 1
            parts.append(f"偷取点击 {got} 次")
        if help_:
            if self.click_and_gone("farm_all", timeout=2.5):
                self.close_popups()
                self.friends_helped += 1
                parts.append("帮忙务农")
            else:
                parts.append("不需要帮忙")
        return "，".join(parts)

    def visit_friends(self, steal=True, help_=False):
        """进好友家，用底部好友栏挨个找「可偷」（墨镜小手）/「需要帮忙」（小农夫）的好友。"""
        roles = [r for r, on in (("friend_steal", steal), ("friend_help", help_))
                 if on and self.matcher.has(r)]
        if not roles:
            log("没有好友标记模板，跳过好友")
            return
        what = "、".join(n for n, on in (("偷菜", steal), ("帮好友务农", help_)) if on)
        log(f"开始去好友家（{what}）")
        if not self.enter_any_friend():
            log("  没能进入好友家，跳过")
            return
        # 第一个拜访的好友也顺手处理一下
        log(f"  列表第一位好友：{self.work_in_friend_farm(steal, help_)}")
        visited, scrolls, tried = 0, 0, []
        while visited < self.max_friends:
            screen = self.grab()
            if not self.in_friend_farm(screen):
                log("  已不在好友家，结束")
                break
            cands = []
            marks = [m for r in roles for m in self.find_all(screen, r)]
            for mark in marks:
                hit = self.avatar_hit(screen, mark)
                face = cv2.cvtColor(screen[hit.y:hit.y + hit.h, hit.x:hit.x + hit.w], cv2.COLOR_BGR2GRAY)
                if (not any(self.same_face(face, f) for f in tried)
                        and all(abs(hit.x - c[0].x) > 20 for c in cands)):   # 一个人同时有两种标记只算一次
                    cands.append((hit, face))
            if not cands:
                # 当前可见的好友栏里没有可偷的了，往左拖一段；拖不动说明到头了
                if scrolls >= self.max_pages:
                    break
                before = self.bar_crop(screen)
                self.check_stop()
                drag(self.win, self.bar_from, self.bar_to)
                self.sleep(0.5)
                after = self.bar_crop(self.grab())
                if before.shape == after.shape and np.abs(after.astype(int) - before).mean() < 3:
                    break
                scrolls += 1
                continue
            hit, face = min(cands, key=lambda c: c[0].x)   # 从左到右依次处理
            tried.append(face)   # 偷不了 / 帮不了时标记还在，不会反复点同一个人
            name_before = self.crop_frac(screen, NAME_REGION)
            self.click(hit, wait=0.1)
            # 左上角好友名字变了就说明切换过去了，不用固定等几秒
            self.wait_change(NAME_REGION, name_before, timeout=self.load_delay + 1.5, settle=0.5)
            self.close_popups()
            visited += 1
            log(f"  第 {visited} 位好友：{self.work_in_friend_farm(steal, help_)}")
        log(f"好友家处理完，共去了 {visited} 位好友家")
        self.go_home()

    def friend_hints(self, screen):
        """看自家右下角「好友求助」气泡里的小图标：墨镜小手 = 有好友可偷，小农夫 = 有好友要帮忙。"""
        hints = set()
        for role, name in (("friend_steal", "steal"), ("friend_help", "help")):
            if self.matcher.has(role) and self.matcher.find(screen, role, threshold=0.8,
                                                            region=FRIEND_HINT_REGION):
                hints.add(name)
        return hints

    def maybe_visit_friends(self, steal, help_):
        """平时只在右下角有提示（墨镜小手 = 可偷，小农夫 = 求助）时去好友家，只进头像上有标记的；
        开了定时巡逻时，每隔 friend_patrol_min 分钟把好友栏里的人挨个都进去看一遍。"""
        now = dt.datetime.now()
        if self.patrol and (self.last_patrol is None
                            or now - self.last_patrol >= dt.timedelta(minutes=self.patrol_min)):
            log("定时巡逻：挨个去每位好友家看看" if self.last_patrol else "刚开始挂机，先挨个去每位好友家看一遍")
            self.visit_everyone(steal, help_)
            self.last_patrol = dt.datetime.now()
            return
        hints = self.friend_hints(self.grab())
        if steal and "steal" in hints:
            log("右下角提示有好友可偷")
        elif help_ and "help" in hints:
            log("右下角提示有好友求助")
        else:
            nxt = f"，下次定时巡逻 {self.last_patrol + dt.timedelta(minutes=self.patrol_min):%H:%M}" \
                if self.patrol else ""
            log(f"右下角没有可偷 / 求助提示，这轮不去好友家{nxt}")
            return
        self.visit_friends(steal, help_)

    # ---------- 定时巡逻：好友栏里的人挨个看 ----------
    def bar_cards(self, screen):
        """切出底部好友栏里每张好友卡片，返回 [(x0, x1)]。
        卡片底色 BGR≈(179,238,255)，卡片之间的空隙≈(205,238,255)，靠蓝色通道区分。"""
        H, W = screen.shape[:2]
        band = screen[int(0.86 * H):int(0.935 * H)].astype(int)
        gap = (np.abs(band[..., 0] - 205) < 10) & (band[..., 1] > 225) & (band[..., 2] > 245)
        isgap = gap.mean(axis=0) > 0.9
        cards, x = [], 0
        while x < W:
            if isgap[x]:
                x += 1
                continue
            st = x
            while x < W and not isgap[x]:
                x += 1
            w = x - st
            if w >= 40:
                n = max(1, round(w / 105))   # 空隙被挡住时两张卡会连成一块，按宽度平均切开
                cards += [(st + w * i // n, st + w * (i + 1) // n) for i in range(n)]
        return cards

    @staticmethod
    def card_name(screen, card):
        """卡片下方的名字区域（灰度）。名字 OCR 读不出时用它比对认人（只在不是当前好友的卡之间比）。"""
        H = screen.shape[0]
        cx = (card[0] + card[1]) // 2
        return cv2.cvtColor(screen[int(0.925 * H):int(0.942 * H), cx - 38:cx + 38], cv2.COLOR_BGR2GRAY)

    @staticmethod
    def same_name(a, b):
        """OCR 读同一个名字时特殊符号可能每次不一样（´ ` ' 之类），去掉符号后模糊比较。"""
        import difflib
        norm = lambda t: re.sub(r"[^0-9A-Za-z一-鿿]", "", t).lower()
        a, b = norm(a), norm(b)
        if not a or not b:
            return False
        return a == b or (min(len(a), len(b)) >= 3 and difflib.SequenceMatcher(None, a, b).ratio() >= 0.75)

    def current_friend_name(self, screen):
        """OCR 读左上角当前好友的名字（名字在上，下面一行是数字和「万」，跳过那行）。"""
        import ocr
        words = [w for w in ocr.read_words(self.crop_frac(screen, NAME_REGION))
                 if w[3] >= 0.3 and re.search(r"[A-Za-z一-鿿]", w[0])
                 and not re.search(r"\d+(\.\d+)?万|/", w[0])]
        return min(words, key=lambda w: w[2])[0].strip() if words else None

    def card_names(self, screen, cards):
        """用 OCR 读出每张卡片下方的名字，返回和 cards 一一对应的列表（读不出是 None）。
        主要按名字认人：当前好友那张卡的名字样子会变，只用图片比对的话同一个人前后对不上。"""
        import ocr
        H = screen.shape[0]
        names = [None] * len(cards)
        for text, cx, _, score in ocr.read_words(screen[int(0.918 * H):int(0.948 * H)]):
            text = text.strip()
            if score < 0.3 or not text:
                continue
            for i, (x0, x1) in enumerate(cards):
                if x0 <= cx < x1:
                    names[i] = text
        return names

    @staticmethod
    def card_is_current(screen, card):
        """当前所在好友的卡片有绿色边框。"""
        H = screen.shape[0]
        sub = screen[int(0.845 * H):int(0.95 * H), card[0]:card[1]].astype(int)
        green = (sub[..., 1] > 170) & (sub[..., 2] < 160) & (sub[..., 0] < 110)
        return green.sum() > 80

    def wait_bar_still(self, timeout=2.0):
        """等底部好友栏不再滚动，返回停稳后的截图。"""
        end = time.time() + timeout
        screen = self.grab()
        while time.time() < end:
            self.sleep(0.15)
            nxt = self.grab()
            if np.abs(self.bar_crop(nxt).astype(int) - self.bar_crop(screen)).mean() < 1.5:
                return nxt
            screen = nxt
        return screen

    def visit_everyone(self, steal, help_):
        """进好友家后，把底部好友栏里的人从左到右挨个点进去，不管头像上有没有标记；看完一屏往左拖，拖不动就结束。"""
        if not self.enter_any_friend():
            log("  没能进入好友家，跳过巡逻")
            return
        seen, seen_img, visited, scrolls = set(), [], 0, 0
        first = self.current_friend_name(self.grab())
        if first:
            seen.add(first)   # 第一位的卡片可能只露半张，不记下来巡逻时会再进一次
        log(f"  列表第一位好友「{first or '名字没读出'}」：{self.work_in_friend_farm(steal, help_)}")
        while visited < self.patrol_max:
            screen = self.wait_bar_still()   # 切换好友后好友栏会自动滚动，停稳了再选
            if not self.in_friend_farm(screen):
                log("  已不在好友家，结束")
                break
            cards = self.bar_cards(screen)
            todo = None
            for card, name in zip(cards, self.card_names(screen, cards)):
                if card[1] - card[0] < 90:   # 被边缘挡住一半的卡，拖过来再看
                    continue
                img = self.card_name(screen, card)
                if self.card_is_current(screen, card):
                    if name:
                        seen.add(name)
                    continue
                # 名字读出来就按名字认；读不出（特殊符号）再用图片比对
                known = (any(self.same_name(name, n) for n in seen) if name
                         else any(self.same_face(img, i) for i in seen_img))
                if todo is None and not known:
                    todo = (card, name, img)
            if todo is None:
                if scrolls >= self.patrol_pages:
                    break
                before = self.bar_crop(screen)
                self.check_stop()
                drag(self.win, self.bar_from, self.bar_to)
                self.sleep(0.5)
                after = self.bar_crop(self.grab())
                if before.shape == after.shape and np.abs(after.astype(int) - before).mean() < 3:
                    break
                scrolls += 1
                continue
            card, name, img = todo
            seen.add(name) if name else seen_img.append(img)   # 进不去也不再点第二次
            name = name or "名字没读出"
            H = screen.shape[0]
            cx, cy = (card[0] + card[1]) // 2, int(0.88 * H)
            name_before = self.crop_frac(screen, NAME_REGION)
            self.click(Hit("friend", 1, cx - 12, cy - 12, 24, 24), wait=0.1)
            self.wait_change(NAME_REGION, name_before, timeout=self.load_delay + 1.5, settle=0.5)
            self.close_popups()
            visited += 1
            log(f"  巡逻第 {visited} 位「{name}」：{self.work_in_friend_farm(steal, help_)}")
        log(f"巡逻结束，共看了 {visited + 1} 位好友")
        self.go_home()

    # ---------- 自家务农 ----------
    def farm_home(self):
        """自家地里有草 / 虫 / 缺水时，底部按钮会变成「一键务农」，点它。"""
        n = 0
        for _ in range(3):
            if not self.click_and_gone("farm_all", timeout=2.5):
                break
            n += 1
            self.close_popups()
        if n:
            log("  点击了一键务农")
            self.farmed += 1
            self.sleep(0.5)
            self.ensure_home()

    # ---------- 每日任务 ----------
    def has_task_badge(self, screen, icon):
        """书本右上角有红色数字角标 = 有任务奖励可以领。"""
        x0, y0, x1, y1 = TASK_BADGE_REL
        crop = screen[max(0, icon.y + y0):icon.y + y1, max(0, icon.x + x0):icon.x + x1]
        if crop.size == 0:
            return False
        h = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)
        red = ((h[:, :, 0] < 10) | (h[:, :, 0] > 170)) & (h[:, :, 1] > 120) & (h[:, :, 2] > 60)
        return red.mean() > 0.25

    def claim_tasks(self, force=False):
        """打开任务面板，OCR 找「领取」按钮挨个点（不点「前往」「已完成」），领完关面板。
        平时只在书本上有红色角标时才打开；另外每 2 小时兜底检查一次。
        每天领到一次就够了，领过之后当天不再打开，第二天再来。"""
        today = dt.date.today().isoformat()
        if self.tasks_done_day == today and not force:
            return
        screen = self.grab()
        icon = self.find(screen, "task_icon")
        if not icon:
            return
        now = dt.datetime.now()
        overdue = self.last_task_check is None or now - self.last_task_check > dt.timedelta(hours=2)
        if not (force or overdue or self.has_task_badge(screen, icon)):
            return
        self.last_task_check = now
        import ocr
        self.click(icon, wait=0.1)
        if not self.wait_for("panel_close", timeout=3):
            log("  任务面板没打开")
            self.ensure_home()
            return
        self.sleep(0.5)
        got, clicked = 0, []
        for _ in range(10):
            words = ocr.read_words(self.grab())
            btns = [(t, cx, cy) for t, cx, cy, sc in words
                    if "领取" in t and "已" not in t and len(t) <= 6 and sc > 0.6
                    and all(abs(cx - x) > 10 or abs(cy - y) > 10 for x, y in clicked)]
            if not btns:
                break
            t, cx, cy = min(btns, key=lambda b: b[2])   # 从上往下领
            clicked.append((cx, cy))
            log(f"  领取任务奖励：点击「{t}」")
            self.click(Hit("task", 1, int(cx) - 5, int(cy) - 5, 10, 10), wait=1.0)
            got += 1
            s = self.grab()
            if self.is_dimmed(s):        # 领奖励后可能弹出奖励展示，点掉
                self.click_text_button(s)
        if got:
            self.tasks_claimed += got
            self.tasks_done_day = today
            save_state(tasks_done_day=today)
            log(f"  共领取 {got} 个任务奖励，今天不再领了，明天再来")
        self.click_role("panel_close", wait=0.5)
        self.ensure_home()

    # ---------- 自家牧场 ----------
    def ranch_control(self, screen, role):
        if self.matcher.has(role):
            return self.find(screen, role)

    def ranch_navigation(self, screen, role):
        hit = self.ranch_control(screen, role)
        if (hit and not self.is_dimmed(screen) and self.find(screen, "friends")
                and not self.find(screen, "go_home")):
            return hit

    def wait_ranch_navigation(self, role):
        deadline = time.monotonic() + self.load_delay + 5
        while True:
            screen = self.grab()
            if self.ranch_navigation(screen, role):
                return screen
            if time.monotonic() >= deadline:
                return None
            self.sleep(0.2)

    def leave_ranch(self, screen):
        """处理牧场面板，等自家农场出现。商店收起动画可能吞掉第一次点击。"""
        deadline = time.monotonic() + self.load_delay + 5
        retry_at = 0.0
        attempts = 0
        while True:
            self.check_stop()
            if self.ranch_navigation(screen, "ranch_enter"):
                return True
            now = time.monotonic()
            if now >= deadline:
                return False
            if now >= retry_at:
                if self.close_ranch_grass(screen) or self.close_ranch_shop_panel(screen):
                    retry_at = time.monotonic() + 0.6
                elif attempts < 3 and (hit := self.ranch_navigation(screen, "ranch_exit")):
                    if attempts:
                        log("  仍在牧场，重试「返回农场」")
                    self.click(hit, wait=0.1, jitter=0)
                    attempts += 1
                    retry_at = time.monotonic() + 1.5
                elif self.tap_to_close(screen):   # 升级之类「点击空白处关闭」的弹窗
                    retry_at = time.monotonic() + 0.6
                else:
                    retry_at = time.monotonic() + 1.5   # 认字要 1 秒左右，别每 0.2 秒认一次
            self.sleep(0.2)
            screen = self.grab()

    def close_ranch_grass(self, screen):
        if not self.ranch_control(screen, "ranch_grass_menu"):
            return False
        hit = self.ranch_control(screen, "ranch_grass_close")
        if not hit:
            return False
        self.click(hit, jitter=0)
        return True

    @staticmethod
    def ranch_words(screen, region):
        import ocr

        crop = FarmBot.crop_frac(screen, region)
        enlarged = cv2.resize(crop, None, fx=3, fy=3, interpolation=cv2.INTER_CUBIC)
        return [text.replace(" ", "") for text, _, _, score in ocr.read_words(enlarged) if score >= 0.85]

    def ranch_grass_amount(self, screen, region, pattern):
        for text in self.ranch_words(screen, region):
            amount = re.fullmatch(pattern, text)
            if amount:
                return tuple(int(value) for value in amount.groups())
        return None

    def feed_ranch(self, screen):
        hit = self.ranch_control(screen, "ranch_feed")
        if not hit:
            log("  未识别到牧草机入口，本轮跳过补草")
            return
        self.click(hit, wait=0.2, jitter=0)
        if not self.wait_for("ranch_grass_menu", timeout=self.load_delay + 1):
            log("  未打开「添加牧草」面板，本轮跳过补草")
            return

        panel = self.grab()
        if not self.ranch_control(panel, "ranch_grass_menu"):
            return
        remaining = self.ranch_grass_amount(panel, RANCH_GRASS_REMAINING, r"牧草剩余(\d+)/(\d+)")
        if remaining and 0 <= remaining[0] <= remaining[1] and remaining[1] > 0:
            stocked, capacity = remaining
            log(f"  牧草机剩余 {stocked}/{capacity}")
            if stocked * 2 <= capacity:
                self.add_ranch_grass(panel, capacity - stocked)
        else:
            log("  牧草余量无法确认，本轮跳过补草")
        self.close_ranch_grass(self.grab())

    def add_ranch_grass(self, panel, space):
        selected = self.ranch_grass_amount(panel, RANCH_GRASS_SELECTED, r"(\d+)/(\d+)")
        if not selected or not 0 < selected[0] <= min(selected[1], space):
            log("  没有可添加的库存牧草，或数量无法确认")
            return
        current = self.grab()
        # OCR 期间面板可能被关掉，也可能选了别的添加量。
        if not np.array_equal(self.crop_frac(panel, RANCH_GRASS_SELECTED),
                              self.crop_frac(current, RANCH_GRASS_SELECTED)):
            log("  添加牧草面板有变化，本轮跳过补草")
            return
        hit = self.ranch_control(current, "ranch_grass_add")
        if hit and self.ranch_control(current, "ranch_grass_menu"):
            self.click(hit, jitter=0)
            log(f"  已点击添加 {selected[0]} 份库存牧草")
            self.wait_gone("ranch_grass_menu", timeout=1.5)

    def harvest_ranch(self, screen):
        if not self.ranch_navigation(screen, "ranch_exit"):
            return False
        produce = self.ranch_control(screen, "ranch_produce")
        hit = self.ranch_control(screen, "ranch_harvest")
        if produce and not hit:
            self.click(produce, jitter=0)
            log("  已点击牧场「一键生产」")
            self.wait_for("ranch_harvest", timeout=self.load_delay + 2)
            screen = self.grab()
            if not self.ranch_navigation(screen, "ranch_exit"):
                return False
            hit = self.ranch_control(screen, "ranch_harvest")
        if hit:
            self.click(hit, jitter=0)
            if self.wait_gone("ranch_harvest", timeout=self.load_delay + 2):
                log("  已执行牧场「一键收获」")
                return True
            log("  「一键收获」仍显示，未确认收获完成")
            return False
        log("  当前没有识别到可收获的产物")
        return False

    def close_ranch_shop_panel(self, screen):
        for marker, close in (("ranch_order", "ranch_order_close"), ("ranch_cubs", "ranch_shop_close")):
            if self.ranch_control(screen, marker):
                hit = self.ranch_control(screen, close)
                if hit:
                    self.click(hit, jitter=0)
                    return True
                return False
        return False

    def ranch_order_capacity(self, screen, name, kind="窝"):
        """购买面板里的「当前窝容量：5/5」或「当前棚容量：3/3」。"""
        words = self.ranch_words(screen, RANCH_ORDER_INFO)
        if name not in words:
            return None
        match = re.fullmatch(rf"当前{kind}容量[:：](\d+)[/／](\d+)", "".join(word for word in words if word != name))
        if match:
            return tuple(int(n) for n in match.groups())
        return None

    @staticmethod
    def ranch_cost_matches(displayed, expected):
        amount = Decimal(displayed.replace(",", "").removesuffix("万"))
        if not displayed.endswith("万"):
            return amount == expected
        # 游戏将较大的总价缩写为「1.6万」；按它保留的小数位核对。
        quantum = Decimal(1).scaleb(amount.as_tuple().exponent)
        expected_wan = Decimal(expected) / 10000
        return amount in (expected_wan.quantize(quantum, rounding=ROUND_DOWN),
                          expected_wan.quantize(quantum, rounding=ROUND_HALF_UP))

    def buy_ranch_cubs(self, name, screen, unit_price=None, kind="窝"):
        if not self.ranch_control(screen, "ranch_order"):
            return
        capacity = self.ranch_order_capacity(screen, name, kind)
        if not capacity:
            log(f"  无法核对{name}和{kind}容量，本轮跳过购买")
            return
        occupied, slots = capacity
        if not 0 <= occupied < slots:
            log(f"  自家{kind}当前容量 {occupied}/{slots}，本轮跳过购买")
            return
        current = self.grab()
        if not self.ranch_control(current, "ranch_order"):
            return
        label = self.ranch_control(current, "ranch_autoplace")
        if label and not self.ranch_control(current, "ranch_autoplace_checked"):
            # 复选框离文字左边约 22 像素；用文字定位来兼容面板宽度变化。
            self.click(Hit("ranch_autoplace", label.score, label.x - 28, label.y + 1, 12, 12), jitter=0)
            current = self.grab()
        order = current
        # 游戏会预选购买数量，仅用面板读数核对总价。
        total_words = self.ranch_words(order, RANCH_ORDER_TOTAL)
        quantity = next((int(match[1]) for word in total_words
                         if (match := re.fullmatch(r"购买数量[:：]([1-9][0-9]*)", word))), None)
        cost = next((word for word in total_words if re.fullmatch(r"[1-9][0-9,]*(?:\.[0-9]+)?万?", word)), None)
        if unit_price is not None and quantity and cost and not self.ranch_cost_matches(cost, unit_price * quantity):
            log("  下单总价和标价不符，本轮跳过购买")
            return
        confirmed_capacity = self.ranch_order_capacity(order, name, kind)
        current = self.grab()
        confirm = self.ranch_control(current, "ranch_order_confirm")
        if (not quantity or not cost or not confirm
                or not self.ranch_control(current, "ranch_order")
                or not self.ranch_control(current, "ranch_order_coin")
                or not self.ranch_control(current, "ranch_autoplace")
                or not self.ranch_control(current, "ranch_autoplace_checked")
                or confirmed_capacity != capacity
                or not np.array_equal(self.crop_frac(order, RANCH_ORDER_INFO), self.crop_frac(current, RANCH_ORDER_INFO))
                or not np.array_equal(self.crop_frac(order, RANCH_ORDER_TOTAL), self.crop_frac(current, RANCH_ORDER_TOTAL))):
            log(f"  无法确认购买数量、牧场金币、{kind}容量或自动放养，本轮跳过购买")
            return
        self.ranch_order_pending[kind] = True
        self.click(confirm, jitter=0)
        price = unit_price * quantity if unit_price is not None else cost
        log(f"  已提交购买 {quantity} 只{name}幼崽，标价 {price} 牧场金币")
        self.wait_gone("ranch_order", timeout=self.load_delay + 1)
        return slots

    def ranch_shop_items(self, screen):
        """读取当前页完整、已解锁的幼崽卡片。"""
        import ocr

        height, width = screen.shape[:2]
        cards = {}
        for corner in self.find_all(screen, "ranch_card_open"):
            col = round((corner.x - width * 0.06) / (width * 0.223))
            if not 0 <= col < 4 or abs(corner.x - width * (0.06 + col * 0.223)) > 4:
                continue
            x, y = corner.x, corner.y
            if y + 90 > int(height * RANCH_SHOP_LIST[3]):
                continue
            bgr = np.median(screen[y + 14:y + 65, x + 5:x + 10], axis=(0, 1))
            if bgr[0] >= 180 and bgr[1] >= 210 and bgr[2] >= 230:
                cards[col, y] = x

        rows = {}
        for (col, y), x in sorted(cards.items()):
            anchor = next((row for row in rows if abs(row - y) <= 2), y)
            rows.setdefault(anchor, {})[col] = (x, y)

        items = []
        for top, row in rows.items():
            left = round(width * (28 / 452))
            crop_top = max(top - 2, int(height * RANCH_SHOP_LIST[1]))
            crop = screen[crop_top:top + 91, left:round(width * (425 / 452))]
            enlarged = cv2.resize(crop, None, fx=3, fy=3, interpolation=cv2.INTER_CUBIC)
            words = ocr.read_words(enlarged)
            for x, y in row.values():
                fields = [(text, cy / 3 + crop_top - y) for text, cx, cy, score in words
                          if x <= cx / 3 + left < x + 94 and score >= 0.85]
                item = self.ranch_card_details(fields)
                if item is None:
                    bands = np.vstack((screen[y + 3:y + 26, x + 3:x + 92],
                                       screen[y + 70:y + 93, x + 3:x + 92]))
                    scaled = cv2.resize(bands, None, fx=4, fy=4, interpolation=cv2.INTER_CUBIC)
                    fields = [(text, cy / 4 if cy < 92 else cy / 4 + 47)
                              for text, _, cy, score in ocr.read_words(scaled) if score >= 0.85]
                    item = self.ranch_card_details(fields)
                if item is None:
                    return None
                if item:
                    items.append((*item, screen[y + 2:y + 89, x + 2:x + 91].copy()))
        return items

    @staticmethod
    def ranch_card_details(fields):
        """卡片：左上「3品」、右上名字、左下「窝 / 棚」、右下单价。返回 (单价, 品级, 名字, 窝或棚)。"""
        name = next((text for text, y in fields if y < 24 and re.fullmatch(r"[\u4e00-\u9fff]+", text)), None)
        grade = next((int(text[:-1]) for text, y in fields if y < 24 and re.fullmatch(r"\d+品", text)), 0)
        price = next((int(text) for text, y in fields if y > 65 and re.fullmatch(r"[1-9]\d*", text)), 0)
        kind = next((text for text, y in fields if y > 65 and text in ("窝", "棚")), None)
        if name and grade and price and kind:
            return price, grade, name, kind
        return None

    def find_ranch_shop_item(self, screen, card):
        if not self.ranch_control(screen, "ranch_cubs") or self.ranch_control(screen, "ranch_order"):
            return None
        left, top, _, _ = RANCH_SHOP_LIST
        crop = self.crop_frac(screen, RANCH_SHOP_LIST)
        _, score, _, (x, y) = cv2.minMaxLoc(cv2.matchTemplate(crop, card, cv2.TM_CCOEFF_NORMED))
        if score >= 0.96:
            height, width = screen.shape[:2]
            h, w = card.shape[:2]
            return Hit("ranch_shop_item", score, x + int(left * width), y + int(top * height), w, h)
        return None

    def scroll_ranch_shop(self, screen, down):
        self.check_stop()
        start, end = (0.50, 0.89), (0.50, 0.40)
        if not down:
            start, end = end, start
        drag(self.win, start, end)
        self.sleep(1.0)
        after = self.grab()
        if not self.ranch_control(after, "ranch_cubs") or self.ranch_control(after, "ranch_order"):
            return None, False
        before_list = self.crop_frac(screen, RANCH_SHOP_LIST)
        after_list = self.crop_frac(after, RANCH_SHOP_LIST)
        if before_list.shape != after_list.shape:
            return None, False
        # 列表到边缘时仍会回弹几像素，先对齐再判断是否翻页。
        margin = max(1, round(before_list.shape[0] * 0.025))
        same = cv2.matchTemplate(after_list, before_list[margin:-margin], cv2.TM_CCOEFF_NORMED).max()
        changed = same < 0.97
        return after, changed

    def highest_ranch_cub(self, screen, kind="窝"):
        """翻遍幼崽列表，找已解锁的「窝」或「棚」类幼崽里单价最高的。"""
        for _ in range(8):
            screen, changed = self.scroll_ranch_shop(screen, down=False)
            if screen is None:
                return None
            if not changed:
                break
        else:
            return None
        best = None
        for _ in range(8):
            items = self.ranch_shop_items(screen)
            if items is None:
                log("  商店有已解锁幼崽的标价无法确认，本轮跳过购买")
                return None
            for item in items:
                if item[3] == kind and (best is None or item[:2] > best[:2]):
                    best = item
            screen, changed = self.scroll_ranch_shop(screen, down=True)
            if screen is None:
                return None
            if not changed:
                break
        else:
            log("  未能浏览完整幼崽列表，本轮跳过购买")
            return None
        if best is None:
            return None
        price, _, name, _, image = best
        for _ in range(8):
            if self.find_ranch_shop_item(screen, image):
                return name, price, image
            screen, changed = self.scroll_ranch_shop(screen, down=False)
            if screen is None or not changed:
                break
        return None

    def restock_ranch(self, screen, animal, kind="窝"):
        """「窝」或「棚」有空位时买幼崽：animal 是 highest（单价最高）或具体动物。"""
        if self.ranch_order_pending[kind]:
            log(f"  上次给{kind}买的幼崽放养结果未确认，已暂停{kind}的自动补栏")
            return
        shop = self.ranch_control(screen, "ranch_shop")
        if not shop and self.wait_for("ranch_shop", timeout=self.load_delay + 1):
            screen = self.grab()
            if self.ranch_navigation(screen, "ranch_exit"):
                shop = self.ranch_control(screen, "ranch_shop")
        if not shop:
            log("  未识别到牧场商店，本轮跳过补栏")
            return
        self.click(shop, jitter=0)
        try:
            if not self.wait_for("ranch_cubs", timeout=self.load_delay + 1):
                log("  未识别到牧场幼崽商店，本轮跳过补栏")
                return
            screen = self.grab()
            cubs = self.ranch_control(screen, "ranch_cubs")
            if not cubs:
                return
            self.click(cubs, jitter=0)
            screen = self.grab()
            unit_price = item_image = None
            if animal == RANCH_DEFAULT_ANIMAL:
                item = self.highest_ranch_cub(screen, kind)
                if item is None:
                    log(f"  未能确认可购买的最高价{kind}类幼崽，本轮跳过购买")
                    return
                name, unit_price, item_image = item
                log(f"  {kind}类当前最高单价：{name}，{unit_price} 牧场金币/只")
                screen = self.grab()
                card = self.find_ranch_shop_item(screen, item_image)
            else:
                name = RANCH_KIND_ANIMALS[kind][animal]
                card = self.ranch_control(screen, f"ranch_card_{animal}")
            if not card or not self.ranch_control(screen, "ranch_cubs"):
                log(f"  商店未找到已解锁的{name}幼崽，本轮跳过补栏")
                return
            self.click(card, jitter=0)
            if self.wait_for("ranch_order", timeout=self.load_delay + 1):
                slots = self.buy_ranch_cubs(name, self.grab(), unit_price, kind)
                if slots:
                    self.verify_ranch_stock(card.role, name, slots, item_image, kind)
        finally:
            # 购买面板覆盖商店。两层都识别到各自的关闭按钮才点击。
            for _ in range(2):
                if not self.close_ranch_shop_panel(self.grab()):
                    break

    def verify_ranch_stock(self, role, name, slots, item_image, kind="窝"):
        screen = self.grab()
        card = self.find_ranch_shop_item(screen, item_image) if item_image is not None else self.ranch_control(screen, role)
        if card and self.ranch_control(screen, "ranch_cubs") and not self.ranch_control(screen, "ranch_order"):
            self.click(card, jitter=0)
            if self.wait_for("ranch_order", timeout=self.load_delay + 1):
                screen = self.grab()
        if self.ranch_control(screen, "ranch_order") and self.ranch_order_capacity(screen, name, kind) == (slots, slots):
            self.ranch_order_pending[kind] = False
            log(f"  已确认放养，自家{kind}容量 {slots}/{slots}")
            return
        self.save_shot("ranch_unknown", screen, keep=20)
        log("  未确认幼崽已放养，请检查牧场，再重新启动挂机")

    def run_ranch_harvest(self):
        """手动一键收获，可以直接从已打开的自家牧场执行。"""
        if not self.matcher.has("ranch_harvest"):
            log("牧场缺少「一键收获」模板")
            return False
        screen = self.grab()
        if self.ranch_navigation(screen, "ranch_exit"):
            return self.harvest_ranch(screen)
        if self.ensure_home():
            return self.work_ranch(True, False)
        return False

    def work_ranch(self, harvest, feed, animal=None, shed_animal=None):
        required = ("ranch_enter", "ranch_exit")
        missing = [role for role in required if not self.matcher.has(role)]
        if missing:
            log(f"牧场缺少切换模板：{', '.join(missing)}，本轮跳过牧场")
            return False
        if harvest and not self.matcher.has("ranch_harvest"):
            log("牧场缺少「一键收获」模板，本轮跳过收取")
            harvest = False
        feed_roles = ("ranch_feed", "ranch_grass_menu", "ranch_grass_add", "ranch_grass_close")
        if feed and not all(self.matcher.has(role) for role in feed_roles):
            log("牧场缺少补草模板，本轮跳过补草")
            feed = False
        shop_roles = ("ranch_shop", "ranch_cubs", "ranch_shop_close", "ranch_order", "ranch_order_close",
                      "ranch_order_confirm", "ranch_order_coin", "ranch_autoplace", "ranch_autoplace_checked")
        for kind, options in (("窝", RANCH_ANIMAL_OPTIONS), ("棚", RANCH_SHED_OPTIONS)):
            pick = animal if kind == "窝" else shed_animal
            if not pick:
                continue
            card_role = "ranch_card_open" if pick == RANCH_DEFAULT_ANIMAL else f"ranch_card_{pick}"
            if pick not in options or not all(self.matcher.has(role) for role in (*shop_roles, card_role)):
                log(f"牧场{kind}补栏缺少可用的幼崽选项或商店模板，本轮跳过购买")
                if kind == "窝":
                    animal = None
                else:
                    shed_animal = None
        if not (harvest or feed or animal or shed_animal):
            return False

        screen = self.grab()
        entry = self.ranch_navigation(screen, "ranch_enter")
        if not entry:
            log("本轮未在自家农场认出可用的牧场入口")
            return False
        log("进入自家牧场")
        self.ranch_pending = True
        self.click(entry, wait=0.1, jitter=0)
        screen = self.wait_ranch_navigation("ranch_exit")
        harvested = False
        if screen is None:
            log("  未确认已进入自家牧场，跳过牧场操作")
        else:
            if harvest:
                harvested = self.harvest_ranch(screen)
                # 收获的经验可能让牧场升级，弹出「等级提升」挡住画面，后面补草、商店都会失败
                self.dismiss_tap_popups()
                screen = self.grab()
            if feed and self.ranch_navigation(screen, "ranch_exit"):
                self.feed_ranch(screen)
                screen = self.grab()
            if animal and self.ranch_navigation(screen, "ranch_exit"):
                self.restock_ranch(screen, animal, "窝")
                screen = self.grab()
            if shed_animal and self.ranch_navigation(screen, "ranch_exit"):
                self.restock_ranch(screen, shed_animal, "棚")

        screen = self.grab()
        if self.leave_ranch(screen):
            self.ranch_pending = False
            log("已从牧场返回自家农场")
        else:
            self.save_shot("ranch_unknown", keep=20)
            self.lost_rounds += 1
            log("  未确认已返回自家农场。截图在 debug/ranch_unknown_*.png")
        return harvested

    # ---------- 一轮 ----------
    def run_round(self, *, include_ranch=False):
        run = self.cfg["run"]
        self.dismiss_tap_popups()   # 上一轮留下的升级 / 解锁弹窗
        if not self.ensure_home():
            return
        if run.getboolean("do_harvest", True):
            self.harvest_home()
            self.dismiss_tap_popups()   # 收菜的经验可能让农场升级
        if run.getboolean("do_farm", True):
            self.farm_home()
        if run.getboolean("do_plant", True):
            self.plant_home()
        steal, help_ = run.getboolean("do_steal", True), run.getboolean("do_help", False)
        if steal or help_:
            self.maybe_visit_friends(steal, help_)
            self.ensure_home()
        if run.getboolean("do_tasks", True):   # 先完成采摘和好友互动，再领农场奖励
            self.claim_tasks()
        ranch_harvest = include_ranch or run.getboolean("do_ranch_harvest", True)
        ranch_feed = include_ranch or run.getboolean("do_ranch_feed", True)
        restock = include_ranch or run.getboolean("do_ranch_restock", True)
        restock_shed = include_ranch or run.getboolean("do_ranch_shed_restock", True)
        if ranch_harvest or ranch_feed or restock or restock_shed:
            animal = shed_animal = None
            if restock:
                animal = run.get("ranch_animal", "").strip().lower() or RANCH_DEFAULT_ANIMAL
            if restock_shed:
                shed_animal = run.get("ranch_shed_animal", "").strip().lower() or RANCH_DEFAULT_ANIMAL
            self.work_ranch(ranch_harvest, ranch_feed, animal, shed_animal)

    def loop(self, once=False, wake_event=None):
        """循环运行，直到 stop_event 被设置（Stopped 异常会抛给调用者）。
        手动单轮和 wake_event 触发的轮次包含自家牧场，定时轮次按牧场开关执行。"""
        run = self.cfg["run"]
        interval = run.getfloat("round_interval_min", 10)
        jitter = run.getfloat("interval_jitter_min", 3)
        manual_round = once
        while True:
            self.next_round_at = None
            if in_quiet_hours(run.get("quiet_hours", "")):
                log("休息时段，暂不操作")
            else:
                try:
                    self.run_round(include_ranch=manual_round)
                    self.rounds += 1
                except (Stopped, pyautogui.FailSafeException):
                    raise
                except Exception as e:
                    self.errors += 1
                    log(f"本轮出错：{e}（下一轮再试）")
            if once:
                return
            manual_round = False
            wait = max(1.0, interval + random.uniform(-jitter, jitter))
            if self.lost_rounds:   # 回不到农场画面时，2 分钟后就再试
                wait = 2.0
            self.next_round_at = dt.datetime.now() + dt.timedelta(minutes=wait)
            log(f"本轮结束，下一轮在 {self.next_round_at:%H:%M:%S}（约 {wait:.1f} 分钟后）")
            end = time.time() + wait * 60
            while time.time() < end:
                if self.stop_event.wait(1):
                    raise Stopped()
                if wake_event is not None and wake_event.is_set():
                    wake_event.clear()
                    manual_round = True
                    log("手动触发，立即开始下一轮")
                    break

    # ---------- 测试识别 ----------
    def test(self):
        screen = self.grab()
        DEBUG_DIR.mkdir(exist_ok=True)
        imwrite(DEBUG_DIR / "test_screen.png", screen)
        hits = []
        print(f"窗口截图 {screen.shape[1]}x{screen.shape[0]}，已存 debug/test_screen.png\n")
        print(f"{'模板':<14}{'最高分':>8}{'阈值':>8}  {'命中数':>6}  说明")
        for role, desc in ROLES.items():
            if not self.matcher.has(role):
                print(f"{role:<14}{'--':>8}{'':>8}  {'':>6}  （未截模板）{desc}")
                continue
            best = self.matcher.best_score(screen, role)
            thr = self.matcher.thresholds.get(role, self.matcher.default_threshold)
            found = self.matcher.find_all(screen, role)
            hits += found
            score = f"{best.score:.3f}" if best else "--"
            print(f"{role:<14}{score:>8}{thr:>8.2f}  {len(found):>6}  {desc}")
        imwrite(DEBUG_DIR / "test_result.png", annotate(screen, hits))
        print("\n标注结果已存 debug/test_result.png（红框 = 达到阈值的命中）")


def main():
    ap = argparse.ArgumentParser(description="QQ 经典农场自动收菜、偷菜与管理自家牧场")
    ap.add_argument("--once", action="store_true", help="只运行一轮")
    ap.add_argument("--test", action="store_true", help="测试模板识别")
    ap.add_argument("--list-windows", action="store_true", help="列出窗口标题")
    ap.add_argument("--config", default=str(BASE_DIR / "config.ini"))
    args = ap.parse_args()

    if args.list_windows:
        for hwnd, title in list_windows():
            print(f"{hwnd:>10}  {title}")
        return

    bot = FarmBot(load_config(args.config))
    if args.test:
        bot.test()
        return
    log("启动。紧急停止：鼠标甩到屏幕左上角 或 Ctrl+C")
    try:
        bot.loop(once=args.once)
    except (KeyboardInterrupt, Stopped):
        log("已手动停止")
    except Exception as e:   # pyautogui.FailSafeException 等
        log(f"停止：{e}")
        sys.exit(1)


if __name__ == "__main__":
    main()
