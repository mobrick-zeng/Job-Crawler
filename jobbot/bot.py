"""常駐 Telegram bot：接收設定指令，並依排程啟動抓取子程序。

    python -m jobbot.bot
"""
from __future__ import annotations

import logging
import re
import subprocess
import sys
import time
from datetime import datetime
from zoneinfo import ZoneInfo

from . import config, db, process, scoring, telegram
from .sources import LABELS, SOURCES
from .sources.ats import fetch_board, parse_watch_arg
from .telegram import esc

log = logging.getLogger("jobbot.bot")

HELP = """<b>職缺通知 bot</b>
<b>關鍵字</b>（多個用逗號分隔；LinkedIn 支援 AND / OR / 引號）
/kw main add "digital assets" AND custody
/kw backup add 資深產品經理, Senior Product Manager
/kw main del …　/kw list
<b>地區</b>（主線）/region add Malaysia　/region del Japan
<b>薪資</b>（年薪台幣，沒寫薪資的照列）
/salary main 400萬　/salary backup 150萬　/salary unknown off
<b>備案線職級字</b> /level add manager　/level del vp
<b>排除字</b>（標題或公司）/exclude add 範例銀行, 外包
<b>衝突標註</b> /conflict add 廠商A, 廠商B
<b>評分門檻</b> /score 7
<b>官方職缺頁</b>
/watch list　/watch add https://jobs.lever.co/certik
/watch del certik　/watch filter add tokeniz　/watch hours 3
/check — 立即檢查官方職缺頁
<b>已投遞</b> /applied 職缺網址 [備註]　/applied list　/applied del 網址
<b>其他</b>
/sources — 開關來源　/time 09:00　/max 40
/settings — 目前設定　/now — 立即產生日報（/now force 連 LinkedIn 也強制）"""

COMMANDS = [
    ("settings", "目前設定"), ("kw", "關鍵字 main/backup add/del/list"), ("region", "主線地區"),
    ("salary", "年薪門檻"), ("level", "備案線職級字"), ("exclude", "排除字"), ("conflict", "衝突標註"),
    ("score", "評分門檻"), ("watch", "官方職缺頁"), ("check", "立即檢查官方職缺頁"),
    ("applied", "已投遞紀錄"), ("sources", "開關來源"), ("time", "每日推送時間"),
    ("max", "每次最多幾筆"), ("now", "立即產生日報"), ("help", "說明"),
]

# 清單型設定：指令 → (設定路徑, 顯示名稱)
LIST_SETTINGS = {
    "region": (("main", "regions"), "主線地區"),
    "level": (("backup", "levels"), "備案線職級字"),
    "exclude": (("exclude",), "排除字"),
    "conflict": (("conflicts",), "衝突標註"),
}


def parse_money(s: str) -> int | None:
    s = s.strip().lower().replace(",", "").replace("nt$", "").replace("$", "")
    m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*(萬|w|k|千|m)?", s)
    if not m:
        return None
    n = float(m.group(1))
    n *= {"萬": 1e4, "w": 1e4, "k": 1e3, "千": 1e3, "m": 1e6}.get(m.group(2) or "", 1)
    return int(n)


def split_list(arg: str) -> list[str]:
    return [x.strip() for x in re.split(r"[,，、\n]", arg) if x.strip()]


def _get(s: dict, path: tuple):
    for p in path[:-1]:
        s = s[p]
    return s, path[-1]


def money_text(v: int) -> str:
    return "不限" if not v else f"NT${v / 10000:g}萬/年"


class Bot:
    def __init__(self):
        self.conn = db.connect()
        self.offset = db.kv_get(self.conn, "tg_offset", 0) or 0
        self.proc: subprocess.Popen | None = None
        self.tz = ZoneInfo(config.TZ_NAME)

    @property
    def s(self) -> dict:
        return db.load_settings(self.conn)

    def save(self, s: dict):
        db.save_settings(self.conn, s)

    # ---------- 顯示 ----------
    def settings_text(self) -> str:
        s = self.s
        srcs = " ".join(("✅" if s["sources"].get(k, True) else "⬜") + LABELS[k] for k in SOURCES)
        last = db.kv_get(self.conn, "last_run") or {}
        last_ats = db.kv_get(self.conn, "last_ats_run")
        ats_time = datetime.fromtimestamp(last_ats, self.tz).strftime("%m/%d %H:%M") if last_ats else "尚未執行"
        watch = "、".join(w.get("name") or w["slug"] for w in s["watch"]) or "（無）"
        score = f"{s['score_min']:g} 分以上" if scoring.enabled() else "未啟用（缺 ANTHROPIC_API_KEY 或 profile）"
        return (
            "<b>目前設定</b>\n"
            f"<b>主線</b> 關鍵字：{esc('、'.join(s['main']['keywords']) or '（未設定）')}\n"
            f"　地區：{esc('、'.join(s['main']['regions']))}\n"
            f"　年薪門檻：{money_text(s['main']['salary_min_year_twd'])}\n"
            f"<b>備案線</b> 關鍵字：{esc('、'.join(s['backup']['keywords']) or '（未設定）')}\n"
            f"　年薪門檻：{money_text(s['backup']['salary_min_year_twd'])}\n"
            f"　職級字：{esc('、'.join(s['backup']['levels']))}\n"
            f"排除字：{esc('、'.join(s['exclude']) or '無')}\n"
            f"衝突標註：{esc('、'.join(s['conflicts']) or '無')}\n"
            f"沒寫薪資：{'列出' if s['include_unknown_salary'] else '不列出'}　評分：{score}\n"
            f"來源：{srcs}\n"
            f"官方職缺頁（每 {s['watch_hours']} 小時）：{esc(watch)}\n"
            f"推送時間：每天 {s['time']}　最多 {s['max_items']} 筆\n"
            f"上次日報：{last.get('date', '尚未執行')}　上次檢查官網：{ats_time}"
        )

    # ---------- 指令 ----------
    def list_cmd(self, path: tuple, label: str, arg: str, usage: str) -> str:
        s = self.s
        parent, key = _get(s, path)
        sub, _, rest = arg.partition(" ")
        sub = sub.lower()
        items = split_list(rest)
        if sub == "add" and items:
            for x in items:
                if x.lower() not in (y.lower() for y in parent[key]):
                    parent[key].append(x)
        elif sub in ("del", "rm", "remove") and items:
            low = {x.lower() for x in items}
            parent[key] = [y for y in parent[key] if y.lower() not in low]
        elif sub == "clear":
            parent[key] = []
        elif sub not in ("", "list"):
            return f"用法：{usage} add|del|list|clear …"
        self.save(s)
        return f"{label}：{esc('、'.join(parent[key]) or '（空）')}"

    def cmd_kw(self, arg: str) -> str:
        line, _, rest = arg.partition(" ")
        if line in ("", "list"):
            s = self.s
            return (f"主線關鍵字：{esc('、'.join(s['main']['keywords']) or '（空）')}\n"
                    f"備案線關鍵字：{esc('、'.join(s['backup']['keywords']) or '（空）')}")
        if line not in ("main", "backup"):
            return "用法：/kw main add …　或　/kw backup add …"
        return self.list_cmd((line, "keywords"), "主線關鍵字" if line == "main" else "備案線關鍵字",
                             rest, f"/kw {line}")

    def cmd_salary(self, arg: str) -> str:
        s = self.s
        a = arg.lower().split()
        if a[:1] == ["unknown"]:
            s["include_unknown_salary"] = not (len(a) > 1 and a[1] == "off")
            self.save(s)
            return f"沒寫薪資的職缺：{'列出' if s['include_unknown_salary'] else '不列出'}"
        if len(a) == 2 and a[0] in ("main", "backup"):
            v = parse_money(a[1])
            if v is not None:
                s[a[0]]["salary_min_year_twd"] = v
                self.save(s)
                return f"{'主線' if a[0] == 'main' else '備案線'}年薪門檻：{money_text(v)}"
        return "用法：/salary main 400萬　/salary backup 150萬（0 = 不限）　/salary unknown off"

    def cmd_watch(self, arg: str) -> str:
        s = self.s
        sub, _, rest = arg.partition(" ")
        sub = sub.lower()
        if sub in ("", "list"):
            if not s["watch"]:
                return "還沒有監看任何官方職缺頁。用法：/watch add https://jobs.lever.co/公司"
            lines = [f"• {esc(w.get('name') or w['slug'])}（{w['ats']}:{esc(w['slug'])}）" for w in s["watch"]]
            return (f"<b>監看中的官方職缺頁</b>（每 {s['watch_hours']} 小時）\n" + "\n".join(lines)
                    + f"\n標題過濾字：{esc('、'.join(s['watch_filter']) or '（不過濾）')}")
        if sub == "add":
            target, _, name = rest.strip().partition(" ")
            parsed = parse_watch_arg(target if target.startswith("http") else rest)
            if not parsed:
                return ("看不懂這個網址。支援：jobs.lever.co/…、job-boards.greenhouse.io/…、jobs.ashbyhq.com/…，"
                        "或「/watch add lever certik」")
            ats, slug = parsed
            if target.startswith("http"):
                name = name.strip()
            else:
                name = " ".join(rest.split()[2:])
            entry = {"ats": ats, "slug": slug, "name": name or slug}
            try:
                jobs = fetch_board(entry)
            except Exception as e:  # noqa: BLE001
                return f"讀取失敗（{type(e).__name__}），請確認網址或公司代號"
            s["watch"] = [w for w in s["watch"] if not (w["ats"] == ats and w["slug"].lower() == slug.lower())]
            s["watch"].append(entry)
            self.save(s)
            return f"已加入 {esc(entry['name'])}（{ats}），目前共 {len(jobs)} 個職缺。下次 /check 或排程時檢查。"
        if sub in ("del", "rm", "remove"):
            key = rest.strip().lower()
            before = len(s["watch"])
            s["watch"] = [w for w in s["watch"] if key not in (w["slug"].lower(), (w.get("name") or "").lower())]
            self.save(s)
            return "已移除" if len(s["watch"]) < before else "找不到這個公司"
        if sub == "filter":
            return self.list_cmd(("watch_filter",), "標題過濾字", rest, "/watch filter")
        if sub == "hours":
            if rest.strip().isdigit() and 1 <= int(rest) <= 24:
                s["watch_hours"] = int(rest)
                self.save(s)
                return f"每 {rest.strip()} 小時檢查一次官方職缺頁"
            return "用法：/watch hours 3（1–24）"
        return "用法：/watch list | add 網址 [名稱] | del 名稱 | filter add 字 | hours 3"

    def cmd_applied(self, arg: str) -> str:
        sub, _, rest = arg.partition(" ")
        if sub in ("", "list"):
            rows = db.list_applied(self.conn)[:30]
            if not rows:
                return "還沒有已投遞紀錄。用法：/applied 職缺網址 [備註]"
            return "<b>已投遞</b>\n" + "\n".join(
                f"• {datetime.fromtimestamp(ts).strftime('%m/%d')} {esc(note or url)}" for url, _k, note, ts in rows)
        if sub in ("del", "rm"):
            n = db.del_applied(self.conn, rest.strip())
            return "已刪除" if n else "找不到這筆紀錄"
        url = sub
        if not url.startswith("http"):
            return "用法：/applied 職缺網址 [備註]"
        mkey = ""
        row = self.conn.execute("SELECT company, title FROM ats_jobs WHERE url=?", (url,)).fetchone()
        if row:
            from .models import Job
            mkey = process.merge_key(Job("x", "x", row[1], row[0], url))
        db.add_applied(self.conn, url, mkey, rest.strip())
        return "已記錄。之後這個職缺再出現會標「已投過」，下架時也會通知你。"

    def handle(self, chat_id, text: str):
        cmd, _, arg = text.strip().partition(" ")
        cmd = cmd.split("@")[0].lower().lstrip("/")
        arg = arg.strip()
        reply = lambda t, **k: telegram.send(t, chat_id, **k)  # noqa: E731

        if cmd in ("start", "help"):
            return reply(HELP)
        if cmd == "settings":
            return reply(self.settings_text())
        if cmd == "kw":
            return reply(self.cmd_kw(arg))
        if cmd in LIST_SETTINGS:
            path, label = LIST_SETTINGS[cmd]
            return reply(self.list_cmd(path, label, arg, f"/{cmd}"))
        if cmd == "salary":
            return reply(self.cmd_salary(arg))
        if cmd == "watch":
            return reply(self.cmd_watch(arg))
        if cmd == "applied":
            return reply(self.cmd_applied(arg))
        if cmd == "score":
            try:
                v = float(arg)
                assert 0 <= v <= 10
            except (ValueError, AssertionError):
                return reply("用法：/score 7（0–10）")
            s = self.s
            s["score_min"] = v
            self.save(s)
            return reply(f"只推送 {v:g} 分以上的職缺")
        if cmd == "sources":
            return reply("點擊開關來源：", reply_markup=self.sources_kb())
        if cmd == "time":
            m = re.fullmatch(r"(\d{1,2}):(\d{2})", arg)
            if not m or int(m.group(1)) > 23 or int(m.group(2)) > 59:
                return reply("用法：/time 09:00")
            s = self.s
            s["time"] = f"{int(m.group(1)):02d}:{m.group(2)}"
            self.save(s)
            return reply(f"每日推送時間：{s['time']}")
        if cmd == "max":
            if not arg.isdigit() or not 1 <= int(arg) <= 200:
                return reply("用法：/max 40（1–200）")
            s = self.s
            s["max_items"] = int(arg)
            self.save(s)
            return reply(f"每次最多 {arg} 筆")
        if cmd == "now":
            if self.start_run(["--force"] if arg == "force" else []):
                return reply("🔎 開始產生日報，完成後推送（約 3–10 分鐘）")
            return reply("已有抓取程序在執行中，請稍後再試")
        if cmd == "check":
            if self.start_run(["--mode", "ats"]):
                return reply("🔎 檢查官方職缺頁中，有新職缺或下架才會通知")
            return reply("已有抓取程序在執行中，請稍後再試")
        return reply("看不懂這個指令，輸入 /help 查看說明")

    # ---------- 按鈕 ----------
    def sources_kb(self):
        s = self.s["sources"]
        keys = list(SOURCES)
        rows = [keys[i:i + 3] for i in range(0, len(keys), 3)]
        return {"inline_keyboard": [[
            {"text": ("✅ " if s.get(k, True) else "⬜ ") + LABELS[k], "callback_data": f"src:{k}"}
            for k in row] for row in rows]}

    def handle_callback(self, cq: dict):
        kind, _, val = (cq.get("data") or "").partition(":")
        msg = cq.get("message") or {}
        kb = None
        if kind == "src" and val in SOURCES:
            s = self.s
            s["sources"][val] = not s["sources"].get(val, True)
            self.save(s)
            kb = self.sources_kb()
        telegram.call("answerCallbackQuery", callback_query_id=cq["id"])
        if kb and msg:
            try:
                telegram.call("editMessageReplyMarkup", chat_id=msg["chat"]["id"],
                              message_id=msg["message_id"], reply_markup=kb)
            except RuntimeError:
                pass

    # ---------- 排程與子程序 ----------
    def start_run(self, extra: list[str]) -> bool:
        if self.proc and self.proc.poll() is None:
            return False
        self.proc = subprocess.Popen([sys.executable, "-m", "jobbot.run", *extra], cwd=config.ROOT)
        return True

    def reap(self):
        if self.proc and self.proc.poll() is not None:
            rc = self.proc.returncode
            if rc not in (0, 1):  # 1 = 另一個程序執行中
                try:
                    telegram.send(f"❌ 抓取程序異常結束（代碼 {rc}），請查看 journalctl -u job-alert-bot")
                except Exception:  # noqa: BLE001
                    log.exception("回報失敗")
            self.proc = None

    def check_schedule(self):
        now = datetime.now(self.tz)
        s = self.s
        today = now.date().isoformat()
        if db.kv_get(self.conn, "scheduled_date") != today and now.strftime("%H:%M") >= s["time"]:
            if self.start_run([]):
                db.kv_set(self.conn, "scheduled_date", today)
                log.info("啟動每日日報")
            return
        last = db.kv_get(self.conn, "ats_started", 0) or 0
        if s["watch"] and time.time() - last >= s["watch_hours"] * 3600:
            if self.start_run(["--mode", "ats"]):
                db.kv_set(self.conn, "ats_started", time.time())
                log.info("啟動官方職缺頁檢查")

    # ---------- 主迴圈 ----------
    def process_update(self, u: dict):
        if "callback_query" in u:
            cq = u["callback_query"]
            if str((cq.get("message") or {}).get("chat", {}).get("id")) == config.TG_CHAT_ID:
                self.handle_callback(cq)
            return
        msg = u.get("message") or {}
        text = msg.get("text") or ""
        chat_id = str(msg.get("chat", {}).get("id", ""))
        if not text.startswith("/") or not chat_id:
            return
        if not config.TG_CHAT_ID:
            telegram.send(f"你的 chat id 是 <code>{chat_id}</code>\n請填入 .env 的 TG_CHAT_ID 後重啟服務。", chat_id)
            return
        if chat_id != config.TG_CHAT_ID:
            log.warning("忽略非擁有者的訊息 chat_id=%s", chat_id)
            return
        self.handle(chat_id, text)

    def run_forever(self):
        if config.TG_CHAT_ID:
            try:
                telegram.call("setMyCommands", commands=[{"command": c, "description": d} for c, d in COMMANDS])
            except Exception:  # noqa: BLE001
                log.exception("setMyCommands 失敗")
        log.info("bot 啟動")
        while True:
            try:
                updates = telegram.call("getUpdates", _timeout=40, timeout=25, offset=self.offset,
                                        allowed_updates=["message", "callback_query"])
            except Exception as e:  # noqa: BLE001
                log.warning("getUpdates 失敗：%s", e)
                time.sleep(10)
                updates = []
            for u in updates:
                self.offset = u["update_id"] + 1
                db.kv_set(self.conn, "tg_offset", self.offset)
                try:
                    self.process_update(u)
                except Exception:  # noqa: BLE001
                    log.exception("處理訊息失敗")
            self.reap()
            if config.TG_CHAT_ID:
                self.check_schedule()


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if not config.TG_BOT_TOKEN:
        sys.exit("請在 .env 設定 TG_BOT_TOKEN")
    Bot().run_forever()


if __name__ == "__main__":
    main()
