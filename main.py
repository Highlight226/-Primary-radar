"""独立安卓盯盘 App（Kivy + pytdx + SDI-R 区间模型）。
打包：buildozer -v android debug
"""
import os, sys, time, json, threading, datetime, urllib.request
from kivy.app import App
from kivy.uix.boxlayout import BoxLayout
from kivy.uix.label import Label
from kivy.uix.textinput import TextInput
from kivy.uix.button import Button
from kivy.uix.scrollview import ScrollView
from kivy.clock import Clock
from kivy.core.text import LabelBase
from kivy.properties import StringProperty

import sdi_engine as sdi

CJK_OK = False
for fp in ("/system/fonts/NotoSansCJK-Regular.ttc",
           "/system/fonts/DroidSansFallback.ttf",
           "/system/fonts/NotoSansSC-Regular.otf"):
    if os.path.exists(fp):
        try:
            LabelBase.register("Roboto", fn_regular=fp)
            CJK_OK = True
            break
        except Exception:
            pass


def L(zh, en):
    return zh if CJK_OK else en


def trading_hours(now=None):
    now = now or datetime.datetime.now()
    if now.weekday() >= 5:
        return False
    m = now.hour * 60 + now.minute
    return (9 * 60 + 25 <= m <= 11 * 60 + 30) or (13 * 60 <= m <= 15 * 60 + 2)


def notify(title, body):
    try:
        from plyer import notification
        notification.notify(title=title, message=body[:180], timeout=8)
    except Exception:
        pass


def push_webhook(url, text):
    if not url.strip():
        return
    payload = {"msg_type": "text", "content": {"text": text}} if "feishu.cn" in url else \
              {"msgtype": "text", "text": {"content": text}}
    try:
        req = urllib.request.Request(
            url.strip(), data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=8).read()
    except Exception:
        pass


class Monitor(BoxLayout):
    status = StringProperty("")

    def __init__(self, **kw):
        super().__init__(orientation="vertical", spacing=6, padding=10, **kw)
        self.running = False
        self.last_alert = {}
        self.api = None
        self.source = "通达信"
        self.log_lines = []

        self.add_widget(Label(
            text=L("势大力沉 · 盘中盯盘", "SDI-R Intraday Monitor"),
            size_hint_y=None, height=34, font_size="18sp"))
        self.status_lbl = Label(text="", size_hint_y=None, height=26, font_size="12sp")
        self.add_widget(self.status_lbl)
        self.set_status(L("未启动 · 请开启电池优化白名单", "Stopped · disable battery optimization"))

        self.add_widget(Label(text=L("候选池（每行一个6位代码）", "Watchlist (one 6-digit code per line)"),
                              size_hint_y=None, height=22, font_size="12sp"))
        self.watch = TextInput(text="688343 云天励飞\n301413 安培龙\n300086 康芝药业\n",
                               size_hint_y=None, height=110, font_size="14sp")
        self.add_widget(self.watch)

        self.add_widget(Label(text=L("推送链接（飞书/企微/钉钉，可留空）", "Webhook URL (optional)"),
                              size_hint_y=None, height=22, font_size="12sp"))
        self.webhook = TextInput(text="", size_hint_y=None, height=40, font_size="12sp")
        self.add_widget(self.webhook)

        bar = BoxLayout(size_hint_y=None, height=44, spacing=6)
        self.btn = Button(text=L("开始盯盘", "Start"), font_size="15sp")
        self.btn.bind(on_press=self.toggle)
        bar.add_widget(self.btn)
        self.add_widget(bar)

        self.out = Label(text="", size_hint_y=None, valign="top", halign="left", font_size="12sp")
        self.out.bind(size=lambda inst, val: setattr(inst, "text_size", (val[0], None)))
        sv = ScrollView()
        sv.add_widget(self.out)
        self.add_widget(sv)

    def set_status(self, s):
        self.status = s
        self.status_lbl.text = s

    def log(self, line):
        self.log_lines.append(line)
        self.log_lines = self.log_lines[-120:]
        Clock.schedule_once(lambda dt: setattr(self.out, "text", "\n".join(reversed(self.log_lines))), 0)

    def toggle(self, *args):
        if self.running:
            self.running = False
            self.btn.text = L("开始盯盘", "Start")
            self.set_status(L("已停止", "Stopped"))
            if self.api:
                try:
                    self.api.disconnect()
                except Exception:
                    pass
                self.api = None
        else:
            self.running = True
            self.btn.text = L("停止盯盘", "Stop")
            threading.Thread(target=self.loop, daemon=True).start()

    def loop(self):
        self.log(L("正在连接行情节点…", "Connecting to quote server..."))
        while self.running:
            now = datetime.datetime.now()
            if not trading_hours(now):
                self.set_status(L("非交易时段 · 等待中", "Outside trading hours · waiting"))
                time.sleep(30)
                continue
            if self.api is None:
                self.api, host = sdi.connect_live()
                if self.api:
                    self.source = "通达信"
                    self.set_status(L("通达信已连接", "TDX connected") + f" {host[0]}:{host[1]}")
                else:
                    self.source = "腾讯降级"
                    self.set_status(L("通达信不可用 · 腾讯降级", "TDX unavailable · Tencent fallback"))
            try:
                for line in self.watch.text.splitlines():
                    code = line.strip()[:6]
                    if not code.isdigit() or not self.running:
                        continue
                    if self.api:
                        best = sdi.scan_one(self.api, code)
                    else:
                        best = sdi.scan_one_tencent(code)
                    if not best:
                        continue
                    sc, w, core, level = best
                    if level == "不触发":
                        continue
                    ts = now.timestamp()
                    if ts - self.last_alert.get(code, -1e9) < 300:
                        continue
                    self.last_alert[code] = ts
                    msg = f"[{self.source}][{level}] {code} {now:%H:%M:%S} | " + sdi.fmt(w, sc, core, level)
                    self.log(msg)
                    notify(L("势大力沉异动", "SDI-R Alert"), f"{code} {level} SDI={sc:.0f}")
                    push_webhook(self.webhook.text, msg)
            except Exception as e:
                self.log(f"ERR {type(e).__name__}: {e}")
                if self.api:
                    try:
                        self.api.disconnect()
                    except Exception:
                        pass
                    self.api = None
            time.sleep(15)
        self.set_status(L("已停止", "Stopped"))


class SdiApp(App):
    title = "SDI-R Monitor"

    def build(self):
        return Monitor()


if __name__ == "__main__":
    SdiApp().run()
