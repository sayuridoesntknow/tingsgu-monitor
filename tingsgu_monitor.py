#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
听股 · 云端监测

在 GitHub Actions 上跑：交易时段每 30 秒抓一次东财行情，按安卓版那套规则
判断要不要提醒，需要时推到 iPhone（Bark / ntfy / 自定义 webhook）。

为什么放云端：iOS 不让 App 后台轮询，手机端想"自己发现条件"是做不到的。
但监控这件事本来就不必发生在手机上——放云端跑，手机只负责收推送。

只用标准库，不需要 pip install。

    python tingsgu_monitor.py --once --dry-run     # 抓一次，只打印
    python tingsgu_monitor.py --once               # 抓一次，真推
    python tingsgu_monitor.py                      # 跑完整个交易时段
"""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

try:
    from zoneinfo import ZoneInfo
    CN_TZ = ZoneInfo("Asia/Shanghai")
except Exception:                                   # Windows 上没有 tzdata 时兜底
    CN_TZ = timezone(timedelta(hours=8))

HOSTS = ["push2.eastmoney.com", "82.push2.eastmoney.com"]
FIELDS = "f1,f2,f3,f4,f6,f12,f13,f14,f18"
# 用真实浏览器 UA。之前写的 "compatible; tingsgu-monitor" 一看就是机器人，
# 东财的 WAF 会直接回 502
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36")

# 交易时段的分钟数，和安卓版 Say.kt / iOS 版 Script.swift 完全一致
OPEN_AUCTION = 9 * 60 + 15      # 555
OPEN = 9 * 60 + 30              # 570
NOON = 11 * 60 + 30             # 690
AFTERNOON = 13 * 60             # 780
CLOSE = 15 * 60                 # 900

PREFIX = {
    "pre_open": "昨日收盘",
    "auction": "集合竞价",
    "trading": "",
    "noon": "午间收盘",
    "closed": "收盘价",
    "off_day": "收盘价",
}


# ---------------------------------------------------------------- 工具

def log(*args):
    print(*args, flush=True)


def now_cn() -> datetime:
    return datetime.now(CN_TZ)


def phase_of(dt: datetime) -> str:
    if dt.weekday() >= 5:
        return "off_day"
    hm = dt.hour * 60 + dt.minute
    if hm < OPEN_AUCTION:
        return "pre_open"
    if hm < OPEN:
        return "auction"
    if hm <= NOON:
        return "trading"
    if hm < AFTERNOON:
        return "noon"
    if hm < CLOSE:
        return "trading"
    return "closed"


def is_trading(dt: datetime) -> bool:
    return phase_of(dt) in ("trading", "auction")


def num(v) -> float:
    """接口字段可能是数字、字符串，也可能是 "-" """
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, str):
        try:
            return float(v)
        except ValueError:
            return 0.0
    return 0.0


def fmt_price(v: float, decimals: int) -> str:
    return f"{v:.{decimals}f}"


def fmt_pct(v: float) -> str:
    return f"{v:+.2f}%"


def sym(secid: str) -> str:
    market, _, code = secid.partition(".")
    return ("sh" if market == "1" else "sz") + code


# ---------------------------------------------------------------- 行情

@dataclass
class Quote:
    secid: str
    code: str
    name: str
    price: float
    pct: float
    amount: float
    pre_close: float
    decimals: int

    @property
    def valid(self) -> bool:
        return self.price > 0 or self.pre_close > 0


def guess_decimals(code: str) -> int:
    """新浪/腾讯不提供小数位，按代码段推（和安卓版 Sources.kt 一致）：

    11x/12x 可转债、5xxxxx 沪市基金、15x/16x/18x 深市基金 → 3 位；其余 2 位。
    """
    if code.startswith(("11", "12")):
        return 3
    if code.startswith(("5", "15", "16", "18")):
        return 3
    return 2


def pct_of(price: float, pre_close: float) -> float:
    """涨跌幅用现价和昨收自己算，不依赖各家字段——口径最稳（安卓版同款做法）。"""
    if pre_close > 0 and price > 0:
        return (price - pre_close) / pre_close * 100
    return 0.0


def fetch_eastmoney(secids: list[str]) -> dict[str, Quote]:
    """东财批量接口。两个域名各试两次，都挂就抛出去让调用方换源。"""
    query = "fltt=2&invt=2&fields=" + FIELDS + "&secids=" + ",".join(secids)
    last: Exception | None = None
    for host in HOSTS:
        for attempt in range(2):
            url = f"https://{host}/api/qt/ulist.np/get?{query}"
            try:
                req = urllib.request.Request(url, headers={
                    "User-Agent": UA,
                    "Referer": "https://quote.eastmoney.com/",
                    "Accept": "*/*",
                })
                with urllib.request.urlopen(req, timeout=8) as resp:
                    payload = json.loads(resp.read().decode("utf-8", "ignore"))
            except Exception as exc:                # 网络、解析都可能出问题
                last = exc
                log(f"  [warn] {host} 第{attempt + 1}次失败：{type(exc).__name__}: {exc}")
                time.sleep(0.8)
                continue

            data = (payload or {}).get("data") or {}
            diff = data.get("diff")
            rows = []
            if isinstance(diff, list):
                rows = diff
            elif isinstance(diff, dict):
                rows = list(diff.values())

            out: dict[str, Quote] = {}
            for row in rows:
                if not isinstance(row, dict):
                    continue
                code = str(row.get("f12") or "")
                if not code:
                    continue
                price = num(row.get("f2"))
                pre = num(row.get("f18"))
                if price <= 0 and pre <= 0:
                    continue
                market = int(num(row.get("f13")))
                secid = f"{market}.{code}"
                out[secid] = Quote(
                    secid=secid,
                    code=code,
                    name=str(row.get("f14") or ""),
                    price=price,
                    pct=num(row.get("f3")),
                    amount=num(row.get("f6")),
                    pre_close=pre,
                    decimals=3 if int(num(row.get("f1"))) == 3 else 2,
                )
            if out:
                return out
            last = RuntimeError("东财返回空数据")
    raise last or RuntimeError("东财取数失败")


def fetch_sina(secids: list[str]) -> dict[str, Quote]:
    """新浪备用源。必须带 finance.sina.com.cn 的 Referer，否则直接 403。

    返回 `var hq_str_sh601231="环旭电子,17.300,17.460,17.160,...";`
    字段：0 名称 / 1 今开 / 2 昨收 / 3 现价 / 4 最高 / 5 最低 / 8 成交量(股) / 9 成交额(元)
    """
    url = "https://hq.sinajs.cn/list=" + ",".join(sym(s) for s in secids)
    req = urllib.request.Request(url, headers={
        "User-Agent": UA,
        "Referer": "https://finance.sina.com.cn",
    })
    with urllib.request.urlopen(req, timeout=8) as resp:
        raw = resp.read().decode("gbk", "ignore")

    out: dict[str, Quote] = {}
    for line in raw.split(";"):
        i = line.find('="')
        if i < 0:
            continue
        body = line[i + 2:].strip().rstrip('"')
        if not body:
            continue
        f = body.split(",")
        if len(f) < 10:
            continue
        tag = line[:i]
        code = tag[tag.rfind("hq_str_") + 7:] if "hq_str_" in tag else ""
        if code[:2] in ("sh", "sz"):
            code = code[2:]
        if not code:
            continue
        market = 1 if "hq_str_sh" in tag else 0
        pre = num(f[2])
        price = num(f[3])
        if price <= 0 and pre <= 0:
            continue
        out[f"{market}.{code}"] = Quote(
            secid=f"{market}.{code}",
            code=code,
            name=f[0],
            price=price,
            pct=pct_of(price, pre),
            amount=num(f[9]),
            pre_close=pre,
            decimals=guess_decimals(code),
        )
    if not out:
        raise RuntimeError("新浪返回空数据")
    return out


def fetch_tencent(secids: list[str]) -> dict[str, Quote]:
    """腾讯备用源。换一家供应商，东财整片拦机房 IP 时还能取到。

    返回 `v_sh601231="1~环旭电子~601231~17.16~17.46~...";`，按 `~` 切：
    3=现价 4=昨收 32=涨跌幅 37=成交额（万元）。
    """
    url = "https://qt.gtimg.cn/q=" + ",".join(sym(s) for s in secids)
    req = urllib.request.Request(url, headers={
        "User-Agent": UA,
        "Referer": "https://gu.qq.com/",
    })
    with urllib.request.urlopen(req, timeout=8) as resp:
        raw = resp.read().decode("gbk", "ignore")

    out: dict[str, Quote] = {}
    for line in raw.split(";"):
        line = line.strip()
        if not line.startswith("v_"):
            continue
        head, _, body = line.partition("=")
        tag = head[2:].strip()                      # sh601231
        parts = body.strip().strip('"').split("~")
        if len(parts) < 10:
            continue

        # 时间戳后面固定是 +1 涨跌额 / +2 涨跌幅 / +3 最高 / +4 最低 /
        # +5 价量额 / +6 成交量 / +7 成交额(万)。只用来取成交额，
        # 涨跌幅一律自己算，免得字段错位（第一版就栽在这）。
        t = next((i for i, v in enumerate(parts)
                  if len(v) == 14 and v.isdigit()), -1)
        if t < 0 or len(parts) < t + 8:
            continue

        code = parts[2] or tag[2:]
        market = 1 if tag.startswith("sh") else 0
        price = num(parts[3])
        pre = num(parts[4])
        if price <= 0 and pre <= 0:
            continue
        out[f"{market}.{code}"] = Quote(
            secid=f"{market}.{code}",
            code=code,
            name=parts[1],
            price=price,
            pct=pct_of(price, pre),
            amount=num(parts[t + 7]) * 10_000,       # 万元 → 元
            pre_close=pre,
            decimals=guess_decimals(code),
        )
    if not out:
        raise RuntimeError("腾讯返回空数据")
    return out


def fetch(secids: list[str]) -> dict[str, Quote]:
    """东财 → 新浪 → 腾讯，和安卓版同一个顺序。三家全挂才返回空字典。"""
    if not secids:
        return {}
    for name, fn in (("东财", fetch_eastmoney),
                     ("新浪", fetch_sina),
                     ("腾讯", fetch_tencent)):
        try:
            quotes = fn(secids)
            if quotes:
                return quotes
            log(f"  [warn] {name}返回空数据")
        except Exception as exc:
            log(f"  [warn] {name}失败：{type(exc).__name__}: {exc}")
    log("  [warn] 三个数据源全部失败")
    return {}


# ---------------------------------------------------------------- 推送

class Pusher:
    """一个通知通道。BARK_KEY / NTFY_TOPIC / WEBHOOK_URL 配了哪个用哪个。"""

    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.bark_key = os.environ.get("BARK_KEY", "").strip()
        self.ntfy_topic = os.environ.get("NTFY_TOPIC", "").strip()
        self.webhook = os.environ.get("WEBHOOK_URL", "").strip()

    @property
    def configured(self) -> bool:
        return bool(self.bark_key or self.ntfy_topic or self.webhook)

    def send(self, title: str, body: str, url: str = "") -> bool:
        ok = False
        if self.bark_key:
            ok = self._bark(title, body, url) or ok
        if self.ntfy_topic:
            ok = self._ntfy(title, body, url) or ok
        if self.webhook:
            ok = self._webhook(title, body, url) or ok
        if not self.configured:
            log("  [push] 没有配置任何通道，只打印不推送")
            log(f"  [push] {title} | {body.replace(chr(10), ' / ')}")
        return ok

    def _bark(self, title: str, body: str, url: str) -> bool:
        payload = {
            "device_key": self.bark_key,
            "title": title,
            "body": body,
            "group": self.cfg.get("group", "听股"),
            "level": self.cfg.get("level", "timeSensitive"),
            "sound": self.cfg.get("sound", "alarm"),
            "isArchive": 1,
        }
        if url:
            payload["url"] = url
        return self._post_json("https://api.day.app/push", payload)

    def _ntfy(self, title: str, body: str, url: str) -> bool:
        endpoint = self.cfg.get("ntfy_server", "https://ntfy.sh").rstrip("/")
        data = body.encode("utf-8")
        req = urllib.request.Request(
            f"{endpoint}/{urllib.parse.quote(self.ntfy_topic)}",
            data=data,
            method="POST",
            headers={
                "Title": urllib.parse.quote(title),
                "Priority": "high",
                "Tags": "chart_with_upwards_trend",
                "User-Agent": UA,
            },
        )
        if url:
            req.add_header("Click", url)
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return resp.status < 400
        except Exception as exc:
            log(f"  [push] ntfy 失败：{exc}")
            return False

    def _webhook(self, title: str, body: str, url: str) -> bool:
        return self._post_json(self.webhook, {"title": title, "body": body, "url": url})

    @staticmethod
    def _post_json(url: str, payload: dict) -> bool:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(url, data=data, method="POST", headers={
            "Content-Type": "application/json; charset=utf-8",
            "User-Agent": UA,
        })
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                text = resp.read().decode("utf-8", "ignore")[:200]
                if resp.status >= 400:
                    log(f"  [push] HTTP {resp.status} {text}")
                    return False
                # Bark 成功返回 {"code":200,...}，失败也返回 200，只能看 code
                if '"code"' in text and '"code":200' not in text.replace(" ", ""):
                    log(f"  [push] 通道返回异常：{text}")
                    return False
                return True
        except Exception as exc:
            log(f"  [push] 失败：{exc}")
            return False


# ---------------------------------------------------------------- 监测

@dataclass
class Stock:
    code: str
    market: int = 1
    name: str = ""
    alias: str = ""
    enabled: bool = True
    decimals: int = 2
    pct_alert: float = 0.0        # 涨跌幅达到这个数提醒一次（当天只一次）
    price_high: float = 0.0       # 上破提醒
    price_low: float = 0.0        # 跌破提醒
    high_note: str = ""
    low_note: str = ""
    delta_up: float = 0.0         # 较上次推送涨这么多就提醒
    delta_down: float = 0.0       # 较上次推送跌这么多就提醒

    @property
    def secid(self) -> str:
        return f"{self.market}.{self.code}"

    @property
    def label(self) -> str:
        return self.alias or self.name or self.code


# 配置里写 camelCase 也认，省得对着文档改字段名
KEY_ALIASES = {
    # 本项目的 camelCase
    "pctAlert": "pct_alert",
    "priceHigh": "price_high",
    "priceLow": "price_low",
    "highNote": "high_note",
    "lowNote": "low_note",
    "deltaUp": "delta_up",
    "deltaDown": "delta_down",
    # PC 版 state.json 用 PascalCase，字段名也不一样
    "Code": "code", "Market": "market", "Name": "name", "Alias": "alias",
    "Enabled": "enabled", "Decimals": "decimals",
    "PriceHigh": "price_high", "PriceLow": "price_low",
    "HighNote": "high_note", "LowNote": "low_note",
    "ChangePct": "pct_alert",     # PC 的「涨跌幅」＝ 当天只报一次的异动
    "RiseAmt": "delta_up",        # PC 的「涨额」
    "FallAmt": "delta_down",      # PC 的「跌额」
}

# Stock 认识的字段；其余（Secid / HasRule / AlertOn / bigOrder…）直接丢掉，
# 免得 PC 的只读计算属性把构造器撑爆
STOCK_FIELDS = {
    "code", "market", "name", "alias", "enabled", "decimals",
    "pct_alert", "price_high", "price_low", "high_note", "low_note",
    "delta_up", "delta_down",
}


def normalize(raw: dict) -> dict:
    out = {}
    for k, v in raw.items():
        k2 = KEY_ALIASES.get(k, k)
        if k2 in STOCK_FIELDS:
            out[k2] = v
    return out


class Monitor:

    def __init__(self, cfg: dict, pusher: Pusher, dry_run: bool = False,
                 sensitive: bool = False):
        self.cfg = cfg
        self.pusher = pusher
        self.dry_run = dry_run
        # 配置来自 Secret 时，公开仓库的 Actions 日志会被人看到，正文不再打印
        self.sensitive = sensitive and os.environ.get("VERBOSE", "").lower() not in ("1", "true", "yes")

        parsed = [Stock(**normalize(s)) for s in cfg.get("stocks", [])]
        # 和两端一致：Enabled=false 的股票完全静默，不参与轮播也不提醒
        self.stocks = [s for s in parsed if s.code and s.enabled]
        self.times = cfg.get("times", [])                  # [{"at":"09:25","text":"..."}] 或 ["09:25"]
        self.flush_sec = int(cfg.get("flushSec", 60))
        raw_poll = int(cfg.get("pollSec", 30))
        self.poll_sec = max(15, raw_poll)
        if raw_poll < 15:
            log(f"pollSec={raw_poll} 太快（PC 的 PollSec 是界面刷新频率），云端按 15 秒跑")
        self.delta_price = float(cfg.get("deltaPrice", 0.0))
        self.delta_pct = float(cfg.get("deltaPct", 0.0))

        self.last_push_price: dict[str, float] = {}
        self.last_push_pct: dict[str, float] = {}
        self.prev_price: dict[str, float] = {}
        self.fired: dict[str, set[str]] = {}
        self.pending: list[tuple[str, str, str]] = []   # (标题, 正文, 链接)
        self.last_flush = 0.0
        self.push_count = 0                              # 本次会话发出去的通知条数
        self.fired_times: set[str] = set()
        self.amount_hist: list[float] = []
        self.stale_count = 0
        self.day = ""
        # 每个 job 的第一轮用来立基准，合成一条总览，之后才按只拆开
        self.baselined = False
        # 一轮里多只同时达标：split 每只一条（默认，能各自跳转），merge 合成一条
        self.split = str(cfg.get("pushMode", "split")).lower() != "merge"

    # -------------------------------------------------- 单次采集

    def tick(self) -> bool:
        now = now_cn()
        day = now.strftime("%Y-%m-%d")
        if day != self.day:
            # 换日：清掉"当天只报一次"的记录
            self.day = day
            self.fired.clear()
            self.fired_times.clear()
            self.last_push_price.clear()
            self.last_push_pct.clear()

        quotes = fetch([s.secid for s in self.stocks])
        if not quotes:
            log(f"{now:%H:%M:%S} 没取到行情")
            return False

        phase = phase_of(now)
        self._check_scheduled(now, quotes, phase)
        # 盘前和休市不判穿越/异动：那时的"现价"还是上一个交易日的，判了就是假信号
        if phase not in ("pre_open", "off_day"):
            self._check_rules(now, quotes, phase)
        # 安卓版的主循环：竞价和盘中每轮都过一遍，达门槛的念，没动的跳过
        if phase in ("auction", "trading"):
            self._check_round(now, quotes, phase)
        self._flush(now)
        self._check_holiday(now, phase, quotes)
        return True

    # -------------------------------------------------- 定时全量

    def _check_scheduled(self, now: datetime, quotes: dict[str, Quote], phase: str) -> None:
        hhmm = now.strftime("%H:%M")
        for item in self.times:
            if isinstance(item, str):
                at, text = item, ""
            else:
                at, text = str(item.get("at", "")), str(item.get("text") or "").strip()
            if at != hhmm or at in self.fired_times:
                continue
            self.fired_times.add(at)
            if text:
                self._emit(text)
                continue
            lines = self._all_lines(quotes, phase)
            if lines:
                head = PREFIX.get(phase, "")
                title = f"听股 {hhmm}" + (f" · {head}" if head else "")
                self._emit("\n".join(lines), title=title, urgent=True)

    def _all_lines(self, quotes: dict[str, Quote], phase: str) -> list[str]:
        """把每只有效股票拼成一行「名字 价格  涨跌幅」。"""
        lines = []
        for stock in self.stocks:
            q = quotes.get(stock.secid)
            if not q or not q.valid:
                continue
            price = self._display_price(q, phase)
            if price <= 0:
                continue
            lines.append(f"{stock.label} {fmt_price(price, q.decimals)}  {fmt_pct(q.pct)}")
        return lines

    def snapshot(self, now: datetime) -> bool:
        """验证用：不看任何规则，直接推一条全量快照。

        --once 的价值是「确认取数、解析、格式、推送链路都通」，而不是「等规则恰好触发」。
        规则没到点是常态，拿它验证等于什么都没验。
        """
        quotes = fetch([s.secid for s in self.stocks])
        if not quotes:
            log(f"{now:%H:%M:%S} 没取到行情")
            return False

        phase = phase_of(now)
        lines = self._all_lines(quotes, phase)
        if not lines:
            log("取到了行情，但没有一条可用（停牌 / 代码错 / 字段缺失）")
            for i, (k, v) in enumerate(quotes.items(), 1):
                tag = f"#{i}" if self.sensitive else k
                log(f"    {tag}: valid={getattr(v, 'valid', '?')} "
                    f"price={getattr(v, 'price', '?')} pct={getattr(v, 'pct', '?')}")
            return False

        head = PREFIX.get(phase, "")
        title = f"听股 验证 {now:%H:%M}" + (f" · {head}" if head else "")
        log(f"时段={phase}，有效 {len(lines)}/{len(self.stocks)} 只")
        self.pending.clear()
        self._flush(now, force=True, extra=(title, "\n".join(lines), ""))
        return True

    # -------------------------------------------------- 条件规则

    def _check_rules(self, now: datetime, quotes: dict[str, Quote], phase: str) -> None:
        for stock in self.stocks:
            q = quotes.get(stock.secid)
            if not q or not q.valid:
                continue
            price = self._display_price(q, phase)
            if price <= 0:
                continue
            fired = self.fired.setdefault(stock.secid, set())
            prev = self.prev_price.get(stock.secid)

            # 1) 穿越买卖点：只在真的穿过去那一下报
            if prev and prev > 0 and q.price > 0:
                if stock.price_high > 0 and prev < stock.price_high <= q.price:
                    if "high" not in fired:
                        fired.add("high")
                        note = stock.high_note or "压力位"
                        self._emit(
                            f"{stock.label}，上破{note}{fmt_price(stock.price_high, q.decimals)}，"
                            f"现价{fmt_price(q.price, q.decimals)}",
                            title="听股 · 上破",
                            urgent=True,
                            url=self._stock_url(q),
                        )
                if stock.price_low > 0 and prev > stock.price_low >= q.price:
                    if "low" not in fired:
                        fired.add("low")
                        note = stock.low_note or "支撑位"
                        self._emit(
                            f"{stock.label}，跌破{note}{fmt_price(stock.price_low, q.decimals)}，"
                            f"现价{fmt_price(q.price, q.decimals)}",
                            title="听股 · 跌破",
                            urgent=True,
                            url=self._stock_url(q),
                        )

            # 2) 涨跌幅达到阈值，当天只报一次
            if stock.pct_alert > 0 and abs(q.pct) >= stock.pct_alert and "pct" not in fired:
                fired.add("pct")
                self._emit(
                    f"{stock.label}，涨跌幅{fmt_pct(q.pct)}，现价{fmt_price(price, q.decimals)}",
                    title="听股 · 异动",
                    urgent=True,
                    url=self._stock_url(q),
                )

            # 3) 较上次推送涨/跌够多
            last = self.last_push_price.get(stock.secid)
            if last and last > 0:
                diff = price - last
                if stock.delta_up > 0 and diff >= stock.delta_up:
                    self._emit(
                        f"{stock.label}，较上次播报涨{diff:.2f}元，现价{fmt_price(price, q.decimals)}",
                        title="听股 · 拉升",
                        url=self._stock_url(q),
                    )
                elif stock.delta_down > 0 and -diff >= stock.delta_down:
                    self._emit(
                        f"{stock.label}，较上次播报跌{-diff:.2f}元，现价{fmt_price(price, q.decimals)}",
                        title="听股 · 回落",
                        url=self._stock_url(q),
                    )

            self.prev_price[stock.secid] = q.price

    def _check_round(self, now: datetime, quotes: dict[str, Quote], phase: str) -> None:
        """安卓版的主循环：每轮遍历全部自选股，达门槛的念一句，没动的跳过。

        门槛比的是「上一次真的播出去的数值」，所以涨跌幅从 2% 走到 4% 会再报一次、
        走到 6% 再报一次，一天可以报很多次。这和「当天只报一次」的个股异动
        （pct_alert，对应安卓的 changePct）是两回事，后者默认关闭。
        """
        hit: list[tuple[Stock, Quote, float]] = []
        for stock in self.stocks:
            q = quotes.get(stock.secid)
            if not q or not q.valid:
                continue
            price = self._display_price(q, phase)
            if price <= 0:
                continue
            if not self._passed_gate(stock.secid, price, q.pct):
                continue
            hit.append((stock, q, price))
            # 基准立刻更新，和安卓「念完就记下来」一致
            self.last_push_price[stock.secid] = price
            self.last_push_pct[stock.secid] = q.pct

        if not hit:
            return

        # 每个 job 开跑后的第一轮：全部没有基准，会一次性全中。
        # 这一轮合成一条总览，别在开盘瞬间连响十几声。
        if not self.baselined:
            self.baselined = True
            body = "\n".join(f"{s.label} {fmt_price(p, q.decimals)}  {fmt_pct(q.pct)}"
                             for s, q, p in hit)
            self.pending.append((f"听股 一览 {now:%H:%M}", body, ""))
            return

        if self.split:
            # 每只单独一条，各自带跳转链接，点哪只开哪只
            for stock, q, price in hit:
                self._emit(
                    f"{stock.label} {fmt_price(price, q.decimals)}  {fmt_pct(q.pct)}",
                    urgent=True,
                    url=self._stock_url(q),
                )
        else:
            body = "\n".join(f"{s.label} {fmt_price(p, q.decimals)}  {fmt_pct(q.pct)}"
                             for s, q, p in hit)
            self.pending.append(("听股", body, ""))

    def _passed_gate(self, code: str, price: float, pct: float) -> bool:
        """和安卓版的播报门槛同一套：变化够大才认作"新基准" """
        if self.delta_price <= 0 and self.delta_pct <= 0:
            return True
        last_price = self.last_push_price.get(code)
        last_pct = self.last_push_pct.get(code)
        if last_price is None or last_pct is None:
            return True
        hit_price = self.delta_price > 0 and abs(price - last_price) >= self.delta_price
        hit_pct = self.delta_pct > 0 and abs(pct - last_pct) >= self.delta_pct
        return hit_price or hit_pct

    # -------------------------------------------------- 汇总发送

    def _emit(self, text: str, title: str = "听股", urgent: bool = False, url: str = "") -> None:
        item = (title, text, url)
        if urgent:
            # 穿越/异动不攒着，攒到下一轮可能就过时了
            self._flush(now_cn(), force=True, extra=item)
        else:
            self.pending.append(item)

    def _flush(self, now: datetime, force: bool = False, extra=None) -> None:
        items = list(self.pending)
        if extra:
            items.insert(0, extra)
        if not items:
            return
        if not force and (now.timestamp() - self.last_flush) < self.flush_sec:
            return

        self.pending.clear()
        self.last_flush = now.timestamp()

        # 同标题的合成一条，避免一个 tick 里三只股票发三条通知
        groups: dict[str, list[str]] = {}
        urls: dict[str, str] = {}
        for title, text, url in items:
            groups.setdefault(title, []).append(text)
            if url and title not in urls:
                urls[title] = url

        stamp = now.strftime("%H:%M")
        for title, texts in groups.items():
            body = "\n".join(texts)
            full_title = f"{title} {stamp}" if title == "听股" else title
            log(f"{stamp} 推送 → {full_title}")
            if self.sensitive:
                log(f"    正文 {len(body.split(chr(10)))} 条已隐去（配置来自 Secret；要临时放开设 VERBOSE=1）")
            else:
                for line in body.split("\n"):
                    log(f"    {line}")
            if not self.dry_run:
                self.pusher.send(full_title, body, urls.get(title, ""))
            self.push_count += 1

    # -------------------------------------------------- 休市判定

    def _check_holiday(self, now: datetime, phase: str, quotes: dict[str, Quote]) -> None:
        """法定节假日没有行情，成交额会一直不动。连续 10 次不动就认定休市，别空转。"""
        if phase != "trading":
            self.amount_hist.clear()
            self.stale_count = 0
            return
        hm = now.hour * 60 + now.minute
        if hm < OPEN + 5:
            return

        total = sum(q.amount for q in quotes.values())
        if self.amount_hist and abs(total - self.amount_hist[-1]) < 1:
            self.stale_count += 1
        else:
            self.stale_count = 0
        self.amount_hist.append(total)
        if len(self.amount_hist) > 12:
            self.amount_hist.pop(0)

        if self.stale_count >= 10:
            log("成交额 5 分钟没变化，判定今天休市，收工")
            raise SystemExit(0)

    # -------------------------------------------------- 小工具

    @staticmethod
    def _display_price(q: Quote, phase: str) -> float:
        if phase == "pre_open" and q.pre_close > 0:
            return q.pre_close
        return q.price if q.price > 0 else q.pre_close

    @staticmethod
    def _stock_url(q: Quote) -> str:
        prefix = "sh" if q.secid.startswith("1.") else "sz"
        return f"https://quote.eastmoney.com/{prefix}{q.code}.html"


# ---------------------------------------------------------------- 入口

def normalize_config(raw) -> dict:
    """把三种来源统一成同一套结构，省得手工转格式：

    - 本项目原生：{"stocks": [...], "deltaPct": 2, ...}
    - PC 版 state.json：{"Items": [...], "Settings": {"DeltaPct": 2}, "Alerts": [...]}
    - 安卓导出：直接是 items 数组，或 {"items": [...]}
    """
    if isinstance(raw, list):
        return {"stocks": raw}
    if not isinstance(raw, dict):
        raise SystemExit("配置必须是 JSON 对象或数组")

    # ---- PC 版 state.json ----
    if "Items" in raw and "stocks" not in raw:
        st = raw.get("Settings") or {}
        cfg: dict = {"stocks": raw.get("Items") or []}
        for src, dst in (("DeltaPct", "deltaPct"), ("DeltaPrice", "deltaPrice"),
                         ("IntervalSec", "flushSec"), ("PollSec", "pollSec")):
            if src in st:
                cfg[dst] = st[src]
        # PC 的「时间点提醒」（「五分钟后开盘啦」这类）直接当定时全量用
        if st.get("AlertsEnabled", True):
            times = []
            for a in raw.get("Alerts") or []:
                if not a.get("Enabled", True):
                    continue
                times.append({
                    "at": f"{int(a.get('Hour', 0)):02d}:{int(a.get('Minute', 0)):02d}",
                    "text": str(a.get("Text") or ""),
                })
            if times:
                cfg["times"] = times
        return cfg

    # ---- 安卓 SharedPreferences 里的 items ----
    if "items" in raw and "stocks" not in raw:
        cfg = dict(raw)
        cfg["stocks"] = cfg.pop("items")
        return cfg

    return raw


def load_config() -> tuple[dict, str]:
    """优先读 CONFIG_JSON（GitHub Secret），否则退回仓库里的 config.json。

    用 Secret 存配置，公开仓库里就看不到你关注哪几只股票。
    """
    raw = os.environ.get("CONFIG_JSON", "").strip()
    if raw:
        try:
            return normalize_config(json.loads(raw)), "CONFIG_JSON（Secret）"
        except json.JSONDecodeError as exc:
            raise SystemExit(f"CONFIG_JSON 不是合法 JSON：{exc}")
    here = os.path.dirname(os.path.abspath(__file__))
    path = os.environ.get("CONFIG") or os.path.join(here, "config.json")
    with open(path, "r", encoding="utf-8") as fh:
        return normalize_config(json.load(fh)), os.path.basename(path)


def run_once(cfg: dict, pusher: Pusher, dry: bool, sensitive: bool = False) -> int:
    monitor = Monitor(cfg, pusher, dry_run=dry, sensitive=sensitive)
    log(f"一次性检查：{len(monitor.stocks)} 只股票，时段 {phase_of(now_cn())}")
    ok = monitor.snapshot(now_cn())
    if not ok:
        log("取不到行情。手动测试时返回非零，好在 Actions 里一眼看出是红的。")
        return 1
    return 0


def run_session(cfg: dict, pusher: Pusher, dry: bool, sensitive: bool = False) -> None:
    monitor = Monitor(cfg, pusher, dry_run=dry, sensitive=sensitive)

    # 一次 job 最多跑 6 小时，撑不住一整天。上午场 11:35 收，下午场 15:10 收。
    start = now_cn()
    default_end = "11:35" if start.hour < 12 else "15:10"
    end_at = str(cfg.get("end") or default_end)
    eh, em = (int(x) for x in end_at.split(":"))

    left = eh * 60 + em - (start.hour * 60 + start.minute)
    if left <= 0:
        log(f"现在 {start:%H:%M}，已经过了收工时间 {end_at}，这次不跑")
        return

    log(f"{start:%H:%M} 开始盯盘：{len(monitor.stocks)} 只，每 {monitor.poll_sec}s 一次，"
        f"{end_at} 收工（还有 {left} 分钟）")

    while True:
        now = now_cn()
        if now.hour * 60 + now.minute >= eh * 60 + em:
            log("到点了，收工")
            break
        try:
            monitor.tick()
        except SystemExit:
            raise
        except Exception as exc:                    # 单次出错不能把整个时段带崩
            log(f"  [warn] 这一轮出错：{type(exc).__name__}: {exc}")
        time.sleep(monitor.poll_sec)

    monitor._flush(now_cn(), force=True)
    log(f"{now_cn():%H:%M} 收工：本次共推送 {monitor.push_count} 条")


def main() -> None:
    args = sys.argv[1:]
    dry = "--dry-run" in args or os.environ.get("DRY_RUN", "").lower() in ("1", "true", "yes")
    once = "--once" in args or os.environ.get("MODE", "") == "once"

    cfg, source = load_config()
    log(f"配置来源：{source}")

    stocks = cfg.get("stocks") or []
    if not stocks:
        hint = ""
        if source == "config.json":
            hint = ("\n  → 说明 CONFIG_JSON 这个 Secret 没生效。常见原因："
                    "\n    1) 还没建；2) 建到了 Variables 标签页而不是 Secrets；"
                    "\n    3) 名字拼错（必须全大写 CONFIG_JSON）；4) 建完没重新 Run workflow。")
        else:
            hint = ("\n  → Secret 读到了，但里面 stocks 是空数组，或者 JSON 结构不对"
                    "（注意最外层要有花括号）。")
        raise SystemExit(f"配置里一只股票都没有（来源：{source}）{hint}")

    sensitive = source.startswith("CONFIG_JSON")
    if sensitive and os.environ.get("GITHUB_ACTIONS"):
        # 让 GitHub 把昵称在日志里自动替换成 ***，万一别处漏打印也不至于暴露
        for s in stocks:
            alias = str(s.get("alias") or "").strip()
            if alias:
                print(f"::add-mask::{alias}", flush=True)

    pusher = Pusher(cfg.get("push", {}))
    if not pusher.configured and not dry:
        log("[warn] BARK_KEY / NTFY_TOPIC / WEBHOOK_URL 都没配，这次只打印")

    if once:
        sys.exit(run_once(cfg, pusher, dry, sensitive))
    else:
        run_session(cfg, pusher, dry, sensitive)


if __name__ == "__main__":
    main()
