#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
离线自测：不打网络，喂假数据跑规则，验证"什么时候该推、推几条"。

    python test_monitor.py
"""

import importlib.util
import os
import sys
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("tm", os.path.join(HERE, "tingsgu_monitor.py"))
tm = importlib.util.module_from_spec(spec)
sys.modules["tm"] = tm          # dataclass 要靠 __module__ 回查，不注册会炸
spec.loader.exec_module(tm)

FAILS = []


def check(name, cond, detail=""):
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {detail}")
        FAILS.append(name)


class FakePusher:
    def __init__(self):
        self.sent = []
        self.configured = True

    def send(self, title, body, url=""):
        self.sent.append((title, body, url))
        return True


def quote(code, price, pct, amount=1e8, pre=10.0, market=1):
    return tm.Quote(
        secid=f"{market}.{code}", code=code, name="测试",
        price=price, pct=pct, amount=amount, pre_close=pre, decimals=2,
    )


CFG = {
    "stocks": [{
        "code": "601231", "market": 1, "alias": "环旭", "decimals": 2,
        "pctAlert": 3.0, "priceHigh": 20.0, "priceLow": 9.0,
        "highNote": "压力位", "lowNote": "支撑位",
        "deltaUp": 0.30, "deltaDown": 0.30,
    }],
    "times": [{"at": "09:35", "text": ""}],
    "deltaPrice": 0.1,
    "deltaPct": 0,
    "flushSec": 0,          # 测试里不攒，立刻发
    "pollSec": 1,
    "push": {},
}


def make_monitor(day="2026-12-09 10:00"):
    p = FakePusher()
    m = tm.Monitor(CFG, p, dry_run=False)
    m.day = day[:10]
    return m, p


def test_phase():
    print("交易时段")
    f = tm.phase_of
    check("08:00 未开盘", f(datetime(2026, 12, 9, 8, 0)) == "pre_open")
    check("09:20 集合竞价", f(datetime(2026, 12, 9, 9, 20)) == "auction")
    check("09:30 交易中", f(datetime(2026, 12, 9, 9, 30)) == "trading")
    check("11:30 仍是交易中", f(datetime(2026, 12, 9, 11, 30)) == "trading")
    check("12:00 午休", f(datetime(2026, 12, 9, 12, 0)) == "noon")
    check("13:00 交易中", f(datetime(2026, 12, 9, 13, 0)) == "trading")
    check("15:00 已收盘", f(datetime(2026, 12, 9, 15, 0)) == "closed")
    check("周六休市", f(datetime(2026, 12, 12, 10, 0)) == "off_day")


def test_cross_high():
    print("上破压力位")
    m, p = make_monitor()
    m.prev_price["1.601231"] = 19.8
    m.tick = lambda: None            # 不用 tick，直接跑规则
    quotes = {"1.601231": quote("601231", 20.05, 2.0)}
    m._check_rules(datetime(2026, 12, 9, 10, 0, tzinfo=tm.CN_TZ), quotes, "trading")
    check("推了一条", len(p.sent) == 1, p.sent)
    if p.sent:
        check("标题是上破", "上破" in p.sent[0][0], p.sent[0][0])
        check("正文带点位", "20.00" in p.sent[0][1], p.sent[0][1])


def test_cross_once_per_day():
    print("穿越当天只报一次")
    m, p = make_monitor()
    m.prev_price["1.601231"] = 19.8
    t = datetime(2026, 12, 9, 10, 0, tzinfo=tm.CN_TZ)
    q = {"1.601231": quote("601231", 20.05, 2.0)}
    m._check_rules(t, q, "trading")
    m.prev_price["1.601231"] = 19.9
    m._check_rules(t, q, "trading")
    check("只推一条", len(p.sent) == 1, len(p.sent))


def test_no_cross():
    print("没穿过去不报")
    m, p = make_monitor()
    m.prev_price["1.601231"] = 19.5
    q = {"1.601231": quote("601231", 19.9, 1.0)}
    m._check_rules(datetime(2026, 12, 9, 10, 0, tzinfo=tm.CN_TZ), q, "trading")
    check("没有推送", len(p.sent) == 0, p.sent)


def test_pct_alert():
    print("涨跌幅异动")
    m, p = make_monitor()
    q = {"1.601231": quote("601231", 10.5, 5.0)}
    m._check_rules(datetime(2026, 12, 9, 10, 0, tzinfo=tm.CN_TZ), q, "trading")
    check("推了一条", len(p.sent) == 1, p.sent)
    if p.sent:
        check("标题是异动", "异动" in p.sent[0][0], p.sent[0][0])
        check("带涨跌幅", "+5.00%" in p.sent[0][1], p.sent[0][1])


def test_delta():
    print("较上次推送涨够 0.3 元")
    m, p = make_monitor()
    m.last_push_price["1.601231"] = 10.0
    m.last_push_pct["1.601231"] = 1.0
    t = datetime(2026, 12, 9, 10, 0, tzinfo=tm.CN_TZ)
    q = {"1.601231": quote("601231", 10.35, 1.5)}
    m._check_rules(t, q, "trading")
    m._flush(t, force=True)          # 拉升/回落是攒着发的，得手动冲一下
    check("推了一条", len(p.sent) == 1, p.sent)
    if p.sent:
        check("标题是拉升", "拉升" in p.sent[0][0], p.sent[0][0])


def test_pre_open_price():
    print("未开盘用昨收价")
    m, p = make_monitor()
    q = {"1.601231": quote("601231", 0.0, 0.0, pre=10.0)}
    m.prev_price.clear()
    m._check_rules(datetime(2026, 12, 9, 8, 30, tzinfo=tm.CN_TZ), q, "pre_open")
    check("不报（没规则命中）", len(p.sent) == 0, p.sent)
    check("显示价取昨收", m._display_price(q["1.601231"], "pre_open") == 10.0)


def test_scheduled_summary():
    print("定时全量")
    m, p = make_monitor()
    q = {"1.601231": quote("601231", 17.16, -1.72)}
    m._check_scheduled(datetime(2026, 12, 9, 9, 35, tzinfo=tm.CN_TZ), q, "trading")
    check("推了一条", len(p.sent) == 1, p.sent)
    if p.sent:
        check("标题带时间", "09:35" in p.sent[0][0], p.sent[0][0])
        check("正文有价格", "17.16" in p.sent[0][1], p.sent[0][1])


def test_gate():
    print("门槛：没怎么动就不更新基准")
    m, _ = make_monitor()
    m.last_push_price["1.601231"] = 10.0
    m.last_push_pct["1.601231"] = 1.0
    check("动 0.05 不过门槛", not m._passed_gate("1.601231", 10.05, 1.2))
    check("动 0.15 过门槛", m._passed_gate("1.601231", 10.15, 1.2))


def test_round():
    print("轮播：门槛 2 个百分点，涨跌幅每再动 2 点就再报一次")
    cfg = {
        "stocks": [{"code": "601231", "market": 1, "alias": "环旭", "decimals": 2}],
        "times": [], "deltaPrice": 0, "deltaPct": 2.0,
        "flushSec": 0, "pollSec": 1, "push": {},
    }
    p = FakePusher()
    m = tm.Monitor(cfg, p, dry_run=False)
    m.day = "2026-12-09"

    def round_at(hh, mm, pct):
        q = {"1.601231": quote("601231", 10.0, pct)}
        m._check_round(datetime(2026, 12, 9, hh, mm, tzinfo=tm.CN_TZ), q, "trading")
        m._flush(datetime(2026, 12, 9, hh, mm, tzinfo=tm.CN_TZ), force=True)

    round_at(9, 31, 0.5)     # 首次没有基准，先报一次立基准
    check("首轮报 1 条", len(p.sent) == 1, len(p.sent))
    round_at(9, 32, 1.9)     # 只动了 1.4 点，不够
    check("动 1.4 点不报", len(p.sent) == 1, len(p.sent))
    round_at(9, 33, 2.6)     # 相对 0.5 动了 2.1 点，报
    check("动 2.1 点再报一次", len(p.sent) == 2, len(p.sent))
    round_at(9, 34, 4.4)     # 相对 2.6 动了 1.8 点，不够
    check("动 1.8 点不报", len(p.sent) == 2, len(p.sent))
    round_at(9, 35, 5.0)     # 相对 2.6 动了 2.4 点，报
    check("动 2.4 点报第三次", len(p.sent) == 3, len(p.sent))
    check("一天报了多次（不是只报一次）", len(p.sent) == 3, len(p.sent))


def test_split_push():
    print("多只同时达标：首轮合并，之后每只单独一条")
    cfg = {
        "stocks": [
            {"code": "601231", "market": 1, "alias": "环旭", "decimals": 2},
            {"code": "300059", "market": 0, "alias": "东财", "decimals": 2},
        ],
        "times": [], "deltaPrice": 0, "deltaPct": 2.0,
        "flushSec": 0, "pollSec": 1, "push": {},
    }
    p = FakePusher()
    m = tm.Monitor(cfg, p, dry_run=False)
    m.day = "2026-12-09"

    qs = {
        "1.601231": quote("601231", 10.0, 1.0, market=1),
        "0.300059": quote("300059", 20.0, 1.0, market=0),
    }
    now = datetime(2026, 12, 9, 9, 31, tzinfo=tm.CN_TZ)
    m._check_round(now, qs, "trading")
    m._flush(now, force=True)
    check("首轮合并成 1 条", len(p.sent) == 1, len(p.sent))
    check("首轮标题是一览", "一览" in p.sent[0][0], p.sent[0][0])
    check("首轮正文两行", p.sent[0][1].count("\n") == 1, p.sent[0][1])

    qs2 = {
        "1.601231": quote("601231", 10.0, 3.5, market=1),
        "0.300059": quote("300059", 20.0, 4.0, market=0),
    }
    now2 = datetime(2026, 12, 9, 9, 32, tzinfo=tm.CN_TZ)
    m._check_round(now2, qs2, "trading")
    m._flush(now2, force=True)
    check("两只都动 → 各一条，共 3 条", len(p.sent) == 3, len(p.sent))
    check("第二、三条正文只有一只", all("\n" not in t[1] for t in p.sent[1:]), p.sent[1:])
    check("带跳转链接", all(t[2].startswith("https://quote.eastmoney.com/") for t in p.sent[1:]),
          [t[2] for t in p.sent[1:]])


def test_tencent_parse():
    print("腾讯备用源解析（不写死下标，按时间戳定位）")
    import urllib.request
    sample = (
        'v_sh601231="1~环旭电子~601231~17.16~17.46~17.30~123456~60000~63456~17.15~100~'
        '17.14~200~17.13~300~17.12~400~17.11~500~17.16~100~17.17~200~17.18~300~17.19~400~'
        '17.20~500~~20261209144300~-0.30~-1.72~17.40~17.05~17.16/1/2~123456~21123~0.51";\n'
        'v_sz159920="51~恒生ETF华夏~159920~1.234~1.220~1.228~888888~0~0~1.233~100~1.232~200~'
        '1.231~300~1.230~400~1.229~500~1.234~100~1.235~200~1.236~300~1.237~400~1.238~500~'
        '~~20261209144300~0.014~1.15~1.240~1.220~1.234/1/2~888888~10988~0.80";'
    )

    class FakeResp:
        def __init__(self, d): self.d = d
        def read(self): return self.d
        def __enter__(self): return self
        def __exit__(self, *a): return False

    orig = urllib.request.urlopen
    urllib.request.urlopen = lambda req, timeout=8: FakeResp(sample.encode("gbk"))
    try:
        out = tm.fetch_tencent(["1.601231", "0.159920"])
    finally:
        urllib.request.urlopen = orig

    check("解析出 2 只", len(out) == 2, len(out))
    a = out["1.601231"]
    check("沪市价格", a.price == 17.16, a.price)
    check("涨跌幅自己算 = -1.72%", tm.fmt_pct(a.pct) == "-1.72%", tm.fmt_pct(a.pct))
    check("沪市昨收", a.pre_close == 17.46, a.pre_close)
    check("沪市两位小数", a.decimals == 2, a.decimals)
    b = out["0.159920"]
    check("ETF 三位小数", b.decimals == 3, b.decimals)
    check("ETF 涨跌幅 = +1.15%", tm.fmt_pct(b.pct) == "+1.15%", tm.fmt_pct(b.pct))
    check("深市 secid", b.secid == "0.159920", b.secid)


def test_sina_parse():
    print("新浪备用源解析")
    import urllib.request
    sample = (
        'var hq_str_sh601231="环旭电子,17.300,17.460,17.160,17.400,17.050,'
        '17.150,17.160,12345600,211234567.000,60000,63456,'
        '17.150,100,17.140,200,17.130,300,17.120,400,17.110,500,'
        '17.160,100,17.170,200,17.180,300,17.190,400,17.200,500,'
        '2026-12-09,14:43:00,00";\n'
        'var hq_str_sz159920="恒生ETF华夏,1.228,1.220,1.234,1.240,1.220,'
        '1.233,1.234,88888800,109876543.000,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,'
        '2026-12-09,14:43:00,00";\n'
        'var hq_str_sz002445="";'
    )

    class FakeResp:
        def __init__(self, d): self.d = d
        def read(self): return self.d
        def __enter__(self): return self
        def __exit__(self, *a): return False

    orig = urllib.request.urlopen
    urllib.request.urlopen = lambda req, timeout=8: FakeResp(sample.encode("gbk"))
    try:
        out = tm.fetch_sina(["1.601231", "0.159920", "0.002445"])
    finally:
        urllib.request.urlopen = orig

    check("空字符串的股票被丢掉", len(out) == 2, len(out))
    a = out["1.601231"]
    check("名称", a.name == "环旭电子", a.name)
    check("现价 17.16", a.price == 17.16, a.price)
    check("涨跌幅 -1.72%", tm.fmt_pct(a.pct) == "-1.72%", tm.fmt_pct(a.pct))
    check("成交额取第 9 字段（元）", a.amount == 211234567.0, a.amount)
    check("沪市两位小数", a.decimals == 2, a.decimals)
    b = out["0.159920"]
    check("深市 secid", b.secid == "0.159920", b.secid)
    check("基金三位小数", b.decimals == 3, b.decimals)
    check("基金涨跌幅 +1.15%", tm.fmt_pct(b.pct) == "+1.15%", tm.fmt_pct(b.pct))


def test_parse_and_format():
    print("格式化")
    check("涨跌幅带正号", tm.fmt_pct(1.234) == "+1.23%")
    check("跌是负号", tm.fmt_pct(-1.72) == "-1.72%")
    check("三位小数", tm.fmt_price(1.2346, 3) == "1.235")
    check("secid 转 symbol", tm.sym("1.601231") == "sh601231")
    check("深市 symbol", tm.sym("0.000001") == "sz000001")


def main():
    for fn in [
        test_phase, test_cross_high, test_cross_once_per_day, test_no_cross,
        test_pct_alert, test_delta, test_pre_open_price,
        test_scheduled_summary, test_gate, test_round, test_split_push,
        test_tencent_parse, test_sina_parse, test_parse_and_format,
    ]:
        fn()
    print()
    if FAILS:
        print(f"{len(FAILS)} 项失败：{', '.join(FAILS)}")
        sys.exit(1)
    print("全部通过")


if __name__ == "__main__":
    main()
