# 听股 · 云端监测

交易时段每 30 秒抓一次行情，按规则判断，需要时推到 iPhone。

**为什么放云端**：iOS 不让 App 在后台轮询，手机端想「自己发现条件」根本做不到。
但监控这件事本来就不必发生在手机上——放云端跑，手机只负责收推送。
好处是：不用侧载 App、不用每 7 天重签、不用配快捷指令。

---

## 三步上手

### 1. 装 Bark，拿到 key

App Store 搜 **Bark**（免费，开源）。打开后首页会显示一个地址，形如：

```
https://api.day.app/AbCdEfGh123456/
```

中间那段 `AbCdEfGh123456` 就是你的 key。**不要外传**（拿到 key 的人能往你手机推任意消息）。

> 备选通道：`NTFY_TOPIC`（ntfy.sh，不用注册，填一个只有你知道的随机字符串当主题）
> 或者 `WEBHOOK_URL`（自己接企业微信/钉钉/自建服务）。三个配一个就行。

### 2. 建一个 **public** 仓库，把本目录推上去

必须是 public：这个任务一天跑约 5 小时，一个月 5000+ 分钟。
私有仓库每月只有 2000 分钟免费额度，撑不住；公开仓库免费不限。

```bash
cd /c/Works/tingsgu/monitor
git init
git add .
git commit -m "听股监测"
git branch -M main
git remote add origin https://github.com/<你的账号>/tingsgu-monitor.git
git push -u origin main
```

注意 `.github/workflows/monitor.yml` 要在这个新仓库的**根目录**，它现在就在 `monitor/` 根下，直接推即可。

### 3. 配两个 Secret，然后手动跑一次

仓库 → **Settings → Secrets and variables → Actions → New repository secret**

| Name | Value |
|---|---|
| `BARK_KEY` | 第 1 步拿到的那段 |
| `CONFIG_JSON` | 你的完整配置 JSON（见下） |

**为什么要放 Secret**：仓库是公开的，`config.json` 里写什么全世界都能看到，
等于公开你的持仓。所以真实配置放 `CONFIG_JSON`，仓库里的 `config.json` 只是空模板。

`CONFIG_JSON` 的内容就是把下面这段填好、整段粘进去（一个字符都不能少，包括最外层花括号）：

```json
{
  "stocks": [
    { "code": "601231", "market": 1, "alias": "环旭", "decimals": 2,
      "pctAlert": 3.0, "priceHigh": 0, "priceLow": 0,
      "highNote": "", "lowNote": "",
      "deltaUp": 0.3, "deltaDown": 0.3 }
  ],
  "times": [
    { "at": "09:25", "text": "" },
    { "at": "09:35", "text": "" },
    { "at": "11:30", "text": "" },
    { "at": "13:05", "text": "" },
    { "at": "14:50", "text": "" },
    { "at": "15:05", "text": "" }
  ],
  "deltaPrice": 0.1,
  "deltaPct": 0,
  "flushSec": 60,
  "pollSec": 30,
  "push": { "group": "听股", "level": "timeSensitive", "sound": "alarm" }
}
```

> `CONFIG_JSON` 一旦存在，仓库里的 `config.json` 会被**完全忽略**。
> 以后改股票只改 Secret，不用提交代码。

然后 **Actions → 听股监测 → Run workflow**：

- 第一次先勾 `dry_run = true`，`mode = once`。会推一条**全量快照**（标题带「验证」），
  只看不发，日志里能看到价格对不对。
- 确认没问题，再跑一次 `dry_run = false`，手机应该立刻收到一条。

> 用 Secret 之后，日志里的**正文会被隐去**（只留条数），因为公开仓库的 Actions 日志谁都能看。
> 想临时看到内容，在 workflow 里加 `VERBOSE: "1"`，看完记得删掉。
> 真要确认内容，直接看手机通知更省事。

跑通了就不用管了，周一到周五 09:03 和 12:33（北京时间）会自动开工。

---

## 什么时候会推

**主逻辑是「轮播」，和安卓版一模一样**：每 `pollSec` 秒（默认 30）把全部自选股过一遍，
逐只和「上一次真的播出去的数值」比，变化够大才推，没动的跳过。

| 类型 | 触发条件 | 标题 |
|---|---|---|
| **轮播** | 涨跌幅相对上次播报变化 ≥ `deltaPct` 个百分点，或股价变化 ≥ `deltaPrice` 元 | `听股 10:32` |
| 定时全量 | `times` 里的时刻（默认关） | `听股 09:35` |
| 上破 / 跌破 | 现价穿过 `priceHigh` / `priceLow` | `听股 · 上破` |
| 异动 | 涨跌幅绝对值 ≥ `pctAlert`（**当天只报一次**） | `听股 · 异动` |
| 拉升 / 回落 | 较上次推送涨/跌 ≥ `deltaUp` / `deltaDown` 元 | `听股 · 拉升` |

**`deltaPct` 和 `pctAlert` 是两个完全不同的东西，别混**：

- `deltaPct: 2` —— 门槛。涨跌幅从 0.5% 走到 2.6% 报一次，再到 5.0% 又报一次，
  一天可以报很多次。这是安卓版「播报门槛」的语义。
- `pctAlert: 2` —— 异动。涨跌幅第一次触到 2% 报一条，当天不再报。
  对应安卓版个股设置里的「涨跌幅」，默认关闭。

刚启动（或刚加进配置）时没有基准，第一轮会把所有股票念一遍把基准立起来——
和安卓版一致。所以每个 job 开跑时（09:00 那场约在 09:15 竞价、12:30 那场约在 13:00）
会收到一条完整的列表，之后只报有变化的。

- 穿越、异动**立刻发**，不攒。
- **一轮里有多只同时达标，默认每只单独一条**（`pushMode: "split"`），
  每条带自己的跳转链接，点哪只开哪只。想合并成一条就设 `pushMode: "merge"`。
- **每个 job 的第一轮例外**：那时所有股票都没有基准，会一次性全中，
  合成一条「听股 一览 09:31」的总览，免得开盘瞬间连响十几声。
- 点通知会打开东财的个股页（`push.url`）。

---

## 配置：`CONFIG_JSON` Secret（或本地 `config.json`）

```json
{
  "stocks": [
    {
      "code": "601231", "market": 1, "alias": "环旭", "decimals": 2,
      "pctAlert": 3.0,
      "priceHigh": 0, "priceLow": 0,
      "highNote": "", "lowNote": "",
      "deltaUp": 0.3, "deltaDown": 0.3
    }
  ],
  "times": [{ "at": "09:35", "text": "" }],
  "deltaPrice": 0.1,
  "deltaPct": 0,
  "flushSec": 60,
  "pollSec": 30,
  "push": { "group": "听股", "level": "timeSensitive", "sound": "alarm" }
}
```

| 字段 | 说明 |
|---|---|
| `code` / `market` | 6 位代码；`market` 1 = 沪市，0 = 深市/北交所 |
| `alias` | 通知里显示的名字，不填就用代码 |
| `decimals` | 2 = 股票，3 = 场内基金/可转债 |
| `pctAlert` | 涨跌幅到多少提醒一次（当天一次）。`0` = 关 |
| `priceHigh` / `priceLow` | 上破 / 跌破提醒。`0` = 关 |
| `highNote` / `lowNote` | 念在价格前面的说明，如「压力位」「五日线」 |
| `deltaUp` / `deltaDown` | 较上次推送涨 / 跌多少**元**提醒。`0` = 关 |
| `times` | 定时全量推送的时刻。给 `text` 就推这句话，不给就推全部行情 |
| `deltaPrice` / `deltaPct` | 播报门槛：变化不够大就不认作新基准，避免小幅抖动反复触发 |
| `flushSec` | 攒多久发一次（秒） |
| `pollSec` | 抓取间隔（秒），别低于 10，容易被接口限流 |
| `push.level` | `timeSensitive`（默认，能穿透专注模式）/ `active` / `passive` / `critical` |
| `push.sound` | Bark 音效名，`alarm` 最响；`push.sound` 设为 `""` 则静音 |

> `level: critical` 能穿透静音开关，但需要你在 Bark App 里额外授权「重要警告」，
> 系统不一定会给。给不了就自动降级成普通通知，不会丢。

**嫌吵**：把 `pctAlert` 调到 5，`deltaUp`/`deltaDown` 置 0，`times` 只留 09:35 和 15:05。
**嫌少**：`pollSec` 调到 15，`deltaUp`/`deltaDown` 调到 0.15。

---

## 配置格式：三种都认，不用手工转

`CONFIG_JSON` 里直接粘下面任意一种都行：

| 来源 | 长什么样 |
|---|---|
| 本项目原生（推荐） | `{"stocks":[...], "deltaPct":2}` |
| **PC 版 `state.json`** | `{"Items":[...], "Settings":{...}, "Alerts":[...]}`，整个文件原样粘 |
| 安卓导出 | `[{"code":"601231",...}, ...]`，就是 `items` 数组 |

从 PC 导入时自动做这些映射：

- `Code / Market / Alias / Decimals` → 同名字段
- `ChangePct` → `pctAlert`（**当天一次**的异动）
- `RiseAmt / FallAmt` → `deltaUp / deltaDown`（较上次播报的涨跌额）
- `Settings.DeltaPct / DeltaPrice` → 播报门槛
- `Settings.IntervalSec` → `flushSec`
- `Alerts` → `times`（「五分钟后开盘啦」这类到点推一句）
- `Enabled: false` → **完全跳过**，和两端行为一致
- `Secid / HasRule` 这类只读计算属性直接丢掉

`pollSec` 强制不低于 15 秒——PC 的 `PollSec=5` 是界面刷新频率，照搬到云端一天三千多次请求，容易被东财限流。

### 安卓和 PC 之间并不互通

顺带说清楚一件容易踩的事：**两端存储格式不通，也没有导入/导出功能。**

- **PC**：`%APPDATA%\TingGu\state.json`，`{"Items":[...], "Settings":{...}}`，PascalCase
- **安卓**：`/data/data/com.tingsgu.app/shared_prefs/tingsgu.xml`，键 `items` 的值是一段 JSON **字符串**，camelCase
- 字段也不完全对应：PC 用 `RiseAmt / FallAmt`，安卓叫 `deltaUp / deltaDown`；安卓多出 `bigOrder*`（大单提醒），PC 没有

所以两边的自选股各改各的，改了一边另一边不会跟着变。云端这套是**唯一的汇合点**。

从安卓导出（debug 包可直接 `run-as`）：

```bash
adb exec-out run-as com.tingsgu.app cat shared_prefs/tingsgu.xml > tg.xml
python -c "import re,html; s=open('tg.xml',encoding='utf-8').read(); m=re.search(r'name=\"items\">(.*?)</string>', s, re.S); print(html.unescape(m.group(1)))"
```

输出的数组可以直接当 `CONFIG_JSON` 粘进去。

## 几个必须知道的坑

- **cron 会延迟，甚至被丢弃**。GitHub 官方文档原话：整点是 Actions 的负载高峰，
  任务会延迟，负载足够高时排队的 job **会被直接丢弃**。原来配的 `0 1`（09:00 整）
  就在 2026-12-10 早上被整场丢掉了，一次都没跑。
  现在避开整点，每个时段给两次机会：

  | 北京时间 | cron (UTC) | 角色 |
  |---|---|---|
  | 09:03 | `3 1 * * 1-5` | 上午场主用 |
  | 09:18 | `18 1 * * 1-5` | 上午场兜底 |
  | 12:33 | `33 4 * * 1-5` | 下午场主用 |
  | 12:48 | `48 4 * * 1-5` | 下午场兜底 |

  两次都触发时 `concurrency: cancel-in-progress: true` 会取消前一个，后一个接手。
  因为兜底时间都在开盘（09:30 / 13:00）之前，那时不判轮播，所以不会重复播报。
  代价：如果主用的那次是「延迟」而不是「丢弃」，会白起一次、白重启一次基线。
- **万一定时还是没跑**，手动补一次就行：Actions → Run workflow → `mode=session`。
  12 点前补跑会在 11:35 收工，12 点后补跑会在 15:10 收工。
- **60 天不动仓库，定时任务会被 GitHub 自动停用**。偶尔改一下 config、或者手动点一次
  Run workflow 就行。
- **只认默认分支**。推到别的分支不会触发定时。
- **法定节假日会自动收工**：脚本发现总成交额连续 5 分钟不变，就判定休市退出，
  不会空转 6 小时，也不会给你推一堆 0.00%。
- **一次 job 最多 6 小时**，所以拆成上午、下午两场。上午那场挂了不影响下午。
- **行情源有三家，顺序和安卓版一致：东财 → 新浪 → 腾讯。**
  单个免费接口随时可能限流、改格式、拦机房 IP（GitHub Actions 的出口 IP 就被东财回过 502）。
  降级时日志会打 `[warn] 东财失败…`，然后照常工作，不算故障。
- **涨跌幅一律自己算**（现价 ÷ 昨收），不取各家接口的字段——口径最稳，
  也避免字段错位（腾讯那串 `~` 分隔的字段，位置并不是固定的）。
- 取不到数据时手动测试会返回非零（Actions 里是红的），
  但正式跑的时候只会记日志，不会把 job 搞崩。

---

## 本地自测

不用联网也能验规则：

```bash
python test_monitor.py          # 10 组断言，覆盖时段、穿越、异动、门槛、格式化
python tingsgu_monitor.py --once --dry-run   # 真抓一次，只打印不推送
```

只用标准库，不需要 `pip install`。

---

## 和 iOS App 的关系

两条路互不依赖：

- **只要推送** → 只部署这个仓库，iOS 那边什么都不用做。
- **还想让手机真的念出来** → 装 `ios/` 那个 App，配快捷指令。
  推送这条路可以同时留着当兜底。

戴耳机时，iOS 的「播报通知」会把 Bark 推来的通知念出来——等于白捡一个语音播报。

## 备用触发：外部 cron 服务（2026-12-10 加）

GitHub 自己的 `schedule` 对本仓库**完全不工作**（连续两天 `event=schedule` 计数为 0，
工作流状态 active、默认分支 main、仓库 public 都排查过）。但 `workflow_dispatch`
接口是通的——手动点的每一次都成功。所以把「到点」这件事交给外部 cron。

链路：

```
cron-job.org（09:03 / 12:33 北京时间，周一到周五）
  → POST /repos/<owner>/<repo>/actions/workflows/monitor.yml/dispatches
  → GitHub Actions 起一个 session job
  → 抓行情 → Bark 推送
```

### 需要的凭据

一个 **fine-grained PAT**，权限只要两项：

- Repository access：只勾 `tingsgu-monitor`
- Permissions → Repository permissions → **Actions: Read and write**（其余全 No access）
- 有效期建议 1 年

这个 token 只能「触发一次工作流」，读不到代码、改不了仓库，泄了也就是多跑几次。

### 请求长这样

```
POST https://api.github.com/repos/sayuridoesntknow/tingsgu-monitor/actions/workflows/monitor.yml/dispatches

Authorization: Bearer github_pat_xxx
Accept: application/vnd.github+json
X-GitHub-Api-Version: 2022-11-28
Content-Type: application/json

{"ref":"main","inputs":{"mode":"session","dry_run":"false"}}
```

成功返回 **204 No Content**（没有响应体，正常）。

### 为什么分两个 job

cron 表达式写不出「09:03 和 12:33」这种两个不规律时刻，所以建两条：

| job | cron | 时区 |
|---|---|---|
| 听股-上午 | `3 9 * * 1-5` | Asia/Shanghai |
| 听股-下午 | `33 12 * * 1-5` | Asia/Shanghai |

cron-job.org 免费版：最小间隔 1 分钟、不限 job 数、支持自定义 header 和 POST body、
保留最近 50 次执行记录（响应头和响应体存 2 天）、连续失败 25 次会自动停用并可选邮件通知。
