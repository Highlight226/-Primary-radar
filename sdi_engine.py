"""区间型「势大力沉 / 量价齐升」实时判别器（基于通达信 L1 分钟+逐笔）。
用法:
  python realtime_interval_sdi.py 688343 301413        # 盘中实时扫描指定代码
  python realtime_interval_sdi.py --backtest            # 用21个真实历史窗口+同日滚动窗口自检
"""
import sys, json, math, datetime, statistics as st
import urllib.request, re
from collections import defaultdict

HIST_HOST = ("180.153.18.170", 7709)  # 历史分时/逐笔（--backtest 离线数据已缓存）
# 盘中实时行情服务器候选（需选支持实时 minute/transaction 的节点）
LIVE_HOSTS = [
    ("101.227.73.20", 7709), ("114.80.63.12", 7709), ("123.125.108.90", 7709),
    ("119.147.212.81", 7709), ("115.238.90.165", 7709), ("218.108.98.244", 7709),
    ("124.74.236.94", 7709), ("180.153.18.170", 7709),
]

# ── 区间型参数表（由21个真实拉升样本分位数提取，上界经同日滚动窗口后5分钟收益实证校准）──
# 每项: (下界, 上界, 权重, 说明)  上界 None 表示按涨停幅度动态计算
RANGES = {
    "ret":       (2.5,  None, 22, "窗口涨幅%，上界=0.95×涨停幅度(主板9.5/双创19/北交28.5%)；≥15%为过急区降权"),
    "slope":     (0.75, 6.5,  16, "上升斜率 %/分；4.5~6.5 为过急区，降权"),
    "r2":        (0.88, 1.0,  10, "线性度 R²，要求接近直线推升"),
    "up_min":    (0.99, 1.0,   8, "分钟收盘价严格递增占比"),
    "mdd":       (0.0,  0.30,  6, "窗口内最大回撤%，越低越好"),
    "ofi":       (0.10, 0.85, 14, "主动买净额占比 (B-S)/(B+S)，通达信 BSFlag"),
    "big_share": (0.40, 1.0,  10, "单笔≥20万元成交额占比"),
    "net_wan":   (100.0, 1e12, 6, "主动买净额(万元)下限，过滤小额脉冲"),
    "gap":       (2.5,  12.0,  8, "白线相对黄线偏离%，上界12%防脱离均价过远"),
    "gap_avg":   (2.0,  14.0,  0, "窗口内平均白黄偏离%；≥14%后5分钟100%回落"),
    "avg_lift":  (0.30, None,  0, "黄线抬升%，上界按涨停幅度动态"),
    "vr":        (0.55, 20.0,  0, "量能倍数(相对前15分钟均量)，仅辅助：早盘基线易失真"),
}


def limit_pct(code):
    if code[0] == "9":
        return 30.0
    if code[:2] in ("30", "68"):
        return 20.0
    return 10.0


def membership(x, lo, hi):
    """区间隶属度：区间内=1，区间外线性衰减到0（容差10%）。"""
    if x is None:
        return 0.0
    if lo <= x <= hi:
        return 1.0
    tol = max(abs(hi - lo) * 0.10, 1e-6)
    if x < lo:
        return max(0.0, 1.0 - (lo - x) / tol)
    return max(0.0, 1.0 - (x - hi) / tol)


def tmin(t):
    t = str(t).replace(":", "")
    return int(t[:2]) * 60 + int(t[2:4])


def calc(minute_rows, tick_rows, pre, a, b, code="000000", base_min=15):
    """a,b 为分钟标签(结束标记)分钟数；逐笔对应 [a-1, b-1]。"""
    win = [r for r in minute_rows if a <= tmin(r["t"]) <= b]
    if len(win) < 3:
        return None
    base = [r for r in minute_rows if a - base_min <= tmin(r["t"]) < a]
    p = [r["price"] for r in win]
    v = [r["vol"] for r in win]
    avg = [r["avg"] for r in win]
    pct = [(x / p[0] - 1) * 100 for x in p]
    n = len(win)
    x = list(range(n))
    mx, my = st.mean(x), st.mean(pct)
    den = sum((i - mx) ** 2 for i in x)
    slope = sum((i - mx) * (y - my) for i, y in zip(x, pct)) / den if den else 0.0
    pred = [my + slope * (i - mx) for i in x]
    sst = sum((y - my) ** 2 for y in pct)
    r2 = 1 - sum((y - q) ** 2 for y, q in zip(pct, pred)) / sst if sst > 1e-12 else 0.0
    peak, mdd = p[0], 0.0
    for q in p:
        peak = max(peak, q)
        mdd = max(mdd, (peak - q) / peak * 100)
    gaps = [(r["price"] - r["avg"]) / r["avg"] * 100 for r in win]
    ticks = [tk for tk in tick_rows
             if a - 1 <= tmin(tk["t"]) <= b - 1 and tk["vol"] > 0 and tk["bs"] in (0, 1, 2, 3)]
    buy = sum(tk["price"] * tk["vol"] * 100 for tk in ticks if tk["bs"] == 0)
    sell = sum(tk["price"] * tk["vol"] * 100 for tk in ticks if tk["bs"] == 1)
    tot = sum(tk["price"] * tk["vol"] * 100 for tk in ticks)
    bv = st.mean([r["vol"] for r in base]) if base else None
    lim = limit_pct(code)
    w = {
        "n": n, "p0": p[0], "p1": p[-1], "pre": pre, "lim": lim,
        "ret": (p[-1] / p[0] - 1) * 100,
        "ret_pre1": (p[-1] / pre - 1) * 100 if pre else 0.0,
        "slope": slope, "r2": max(r2, 0.0),
        "up_min": sum(1 for i in range(1, n) if p[i] > p[i - 1]) / (n - 1),
        "mdd": mdd,
        "gap": gaps[-1], "gap_avg": st.mean(gaps),
        "avg_lift": (avg[-1] / avg[0] - 1) * 100 if avg[0] else 0.0,
        "ofi": (buy - sell) / (buy + sell) if (buy + sell) else 0.0,
        "big_share": sum(tk["price"] * tk["vol"] * 100 for tk in ticks
                         if tk["price"] * tk["vol"] * 100 >= 200000) / tot if tot else 0.0,
        "net_wan": (buy - sell) / 1e4,
        "vr": st.mean(v) / bv if bv else None,
        "ntick": len(ticks),
    }
    w["ret_hi"] = 0.95 * lim
    w["avg_lift_hi"] = max(21.0, 0.95 * lim)
    return w


def evaluate(w):
    """返回 (SDI_R得分, 三维门槛, 各维隶属度)。"""
    hi = {"ret": w["ret_hi"], "avg_lift": w["avg_lift_hi"]}
    mem = {}
    for k, (lo, h, _, _) in RANGES.items():
        mem[k] = membership(w.get(k), lo, hi.get(k, h))
    sdi = sum(mem[k] * wt for k, (_, _, wt, _) in RANGES.items())
    # 过急区降权（不否决）：ret≥15%或slope>4.5 时扣分，提示接近封板、可参与性下降
    if w["ret"] >= 15:
        sdi -= 12
    if w["slope"] > 4.5:
        sdi -= 8
    sdi = max(0.0, min(100.0, sdi))
    core = {
        "势": mem["ret"] > 0 and mem["slope"] > 0 and mem["r2"] > 0 and mem["up_min"] > 0 and mem["mdd"] > 0,
        "力": mem["ofi"] > 0 and mem["big_share"] > 0 and mem["net_wan"] > 0,
        "沉": mem["gap"] > 0 and mem["gap_avg"] > 0 and mem["avg_lift"] > 0,
        "量能辅助": (mem["vr"] > 0) if w["vr"] is not None else None,  # None=基线缺失不适用
    }
    level = "强确认" if (core["势"] and core["力"] and core["沉"] and sdi >= 85) else \
            "确认" if (core["势"] and core["力"] and core["沉"] and sdi >= 60) else \
            "观察" if (core["势"] and core["沉"] and sdi >= 50) else "不触发"
    return round(sdi, 1), core, level, mem


def fmt(w, sdi, core, level):
    return (f"SDI-R={sdi:5.1f} [{level}] 势{core['势']}力{core['力']}沉{core['沉']} | "
            f"ret={w['ret']:5.2f}%(≤{w['ret_hi']:.1f}) slope={w['slope']:4.2f} r2={w['r2']:.2f} "
            f"vr={w['vr'] if w['vr'] is not None else float('nan'):5.2f} ofi={w['ofi']:+.2f} big={w['big_share']:.2f} "
            f"净额={w['net_wan']:7.0f}万 gap={w['gap']:5.2f}% gap均={w['gap_avg']:5.2f}% "
            f"黄lift={w['avg_lift']:5.2f}% mdd={w['mdd']:.2f}")



def connect_live():
    """挑选可用的通达信实时行情节点，返回 (api, host)；无可用节点返回 (None, None)。"""
    try:
        from pytdx.hq import TdxHq_API
    except ImportError:
        return None, None
    import socket
    socket.setdefaulttimeout(5)
    for h, p in LIVE_HOSTS:
        a = TdxHq_API(heartbeat=False)
        try:
            if not a.connect(h, p, time_out=4):
                a.disconnect()
                continue
            q = a.get_security_quotes([(1, "600519")])
            tick = a.get_transaction_data(1, "600519", 0, 5)
            if q and float(q[0].get("last_close", 0)) > 100 and tick:
                return a, (h, p)
            a.disconnect()
        except Exception:
            try:
                a.disconnect()
            except Exception:
                pass
    return None, None


def scan_one(api, code):
    """扫描单只代码，返回 (sdi, w, core, level) 或 None。"""
    mkt = 1 if code[0] in "69" else 2 if code[0] == "9" else 0
    m = api.get_minute_time_data(mkt, code) or []
    t = []
    for start in range(0, 4000, 200):
        b = api.get_transaction_data(mkt, code, start, 200)
        if not b:
            break
        t.extend(b)
    if not m or not t:
        return None
    tmap = {}
    for x in t:
        tmap[x["time"]] = {"t": x["time"], "price": float(x["price"]),
                           "vol": float(x["vol"]), "bs": int(x["buyorsell"])}
    ticks = [tmap[k] for k in sorted(tmap)]
    q = api.get_security_quotes([(mkt, code)])
    pre = float(q[0]["last_close"]) if q else 0.0
    cum_v = cum_a = 0.0
    by_tick_min = {}
    for tk in ticks:
        mm = tmin(tk["t"])
        by_tick_min[mm] = by_tick_min.get(mm, 0.0) + tk["price"] * tk["vol"] * 100
    rows = []
    for i, x in enumerate(m):
        mm = 9 * 60 + 31 + i
        if mm > 11 * 60 + 30:
            mm += 90
        vol = float(x["vol"])
        cum_v += vol
        cum_a += by_tick_min.get(mm - 1, vol * float(x["price"]) * 100)
        avg = float(x["avgprice"]) if "avgprice" in x else \
              (cum_a / (cum_v * 100) if cum_v else float(x["price"]))
        rows.append({"t": f"{mm//60:02d}{mm%60:02d}", "price": float(x["price"]),
                     "vol": vol, "avg": avg})
    if not pre:
        pre = rows[0]["price"]
    times = [tmin(r["t"]) for r in rows]
    best = None
    for i, a in enumerate(times):
        for span in (3, 4, 5):
            b = times[min(i + span - 1, len(times) - 1)]
            w = calc(rows, ticks, pre, a, b, code)
            if not w:
                continue
            sdi, core, level, _ = evaluate(w)
            if core["势"] and core["力"] and core["沉"] and (best is None or sdi > best[0]):
                best = (sdi, w, core, level)
    return best


# ── 腾讯降级通道（仅当通达信所有节点连不上时启用）──
# 口径差异：腾讯逐笔方向 B/S/M 为行情商按成交价推断，非通达信官方 BSFlag；
#          映射 B→0(主买)、S→1(主卖)、M→2(中性)，北交所不支持逐笔。

def tencent_sym(code):
    return ("sh" if code[0] == "6" else "bj" if code[0] == "9" else "sz") + code


def _http_text(url, gbk=False):
    req = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
        "Referer": "https://gu.qq.com/",
    })
    b = urllib.request.urlopen(req, timeout=10).read()
    return b.decode("gbk", "ignore") if gbk else b.decode("utf-8", "ignore")


def _tencent_page(sym, p):
    u = f"https://stock.gtimg.cn/data/index.php?appn=detail&action=data&c={sym}&p={p}"
    try:
        s = _http_text(u, gbk=True)
        m = re.search(r"=\[(.*)\]", s, re.S)
        if not m:
            return []
        out = []
        for chunk in m.group(1).split("|"):
            x = chunk.strip().strip('"')
            parts = x.split("/")
            if len(parts) != 7:
                continue
            try:
                idx = int(parts[0].split(",")[-1].strip('"'))
                out.append({"idx": idx, "t": parts[1], "price": float(parts[2]),
                            "vol": float(parts[4]), "dir": parts[6]})
            except ValueError:
                continue
        return out
    except Exception:
        return []


def _tencent_recent_ticks(sym, want_minutes=6):
    """倍增探测末页，取最近若干页逐笔（避免全日翻页太慢）。"""
    if sym.startswith("bj"):
        return []
    probe = _tencent_page(sym, 0)
    if not probe:
        return []
    step, hi = 20, 0
    while hi < 4000:
        it = _tencent_page(sym, hi + step)
        if not it:
            break
        hi += step
    # 回退找到最后一个非空页
    lo = hi
    while lo > 0 and not _tencent_page(sym, lo):
        lo -= 1
    pages = []
    for p in range(max(0, lo - 2), lo + 1):
        it = _tencent_page(sym, p)
        if it:
            pages.append(it)
    ticks = [x for pg in pages for x in pg]
    if not ticks:
        return probe
    # 若最早记录时间早于 want_minutes，截断
    last = tmin(ticks[-1]["t"])
    return [x for x in ticks if last - tmin(x["t"]) <= want_minutes * 60 + 30]


def tencent_quote_ok(sym, today):
    """校验腾讯快照为当日数据，防止拿到过期缓存。"""
    try:
        s = _http_text(f"https://qt.gtimg.cn/q={sym}", gbk=True)
        f = s.split('"')[1].split("~")
        if len(f) > 30 and f[30][:8] == today:
            return float(f[4]), f[30]  # 昨收, 行情时间
    except Exception:
        pass
    return 0.0, ""


def scan_one_tencent(code):
    """腾讯降级扫描，返回 (sdi, w, core, level) 或 None。"""
    sym = tencent_sym(code)
    today = datetime.date.today().strftime("%Y%m%d")
    pre, _ = tencent_quote_ok(sym, today)
    if not pre:
        return None
    s = _http_text(f"https://web.ifzq.gtimg.cn/appstock/app/minute/query?code={sym}")
    x = json.loads(s)["data"][sym]["data"]
    if x.get("date") != today:
        return None
    rows = []
    cv = ca = 0.0
    for line in x["data"]:
        p = line.split()
        if len(p) < 4:
            continue
        tm, price, cum_v, cum_a = p[0], float(p[1]), float(p[2]), float(p[3])
        if tm in ("0930", "1300"):  # 集合竞价行与午休占位行，通达信分钟序列无此两根
            cv, ca = cum_v, cum_a
            continue
        mm = tmin(tm)
        # 腾讯分时累计量单位为「股」，累计额为「元」；统一换算为「手」与通达信口径对齐
        vol, amt = (cum_v - cv) / 100.0, cum_a - ca
        cv, ca = cum_v, cum_a
        avg = cum_a / cv if cv else price
        rows.append({"t": f"{mm//60:02d}{mm%60:02d}", "price": price,
                     "vol": vol, "avg": avg})
    if len(rows) < 5:
        return None
    dmap = {"B": 0, "S": 1, "M": 2}
    ticks = [{"t": tk["t"], "price": tk["price"], "vol": tk["vol"],
              "bs": dmap.get(tk["dir"], 2)}
             for tk in _tencent_recent_ticks(sym)]
    best = None
    times = [tmin(r["t"]) for r in rows]
    for i, a in enumerate(times):
        for span in (3, 4, 5):
            b = times[min(i + span - 1, len(times) - 1)]
            w = calc(rows, ticks, pre, a, b, code)
            if not w:
                continue
            sc, core, level, _ = evaluate(w)
            # 逐笔不可用时，降级为仅"观察"级的分钟判定
            if not ticks:
                level = "观察" if (core["势"] and core["沉"]) else "不触发"
            if (core["势"] and core["沉"] and (core["力"] or not ticks)) and \
               (best is None or sc > best[0]):
                best = (sc, w, core, level)
    return best




def scan_auto(code, api=None):
    """返回 (source, best)；best 为 (sdi, w, core, level) 或 None。"""
    if api is not None:
        return "通达信", scan_one(api, code)
    return "腾讯降级", scan_one_tencent(code)
