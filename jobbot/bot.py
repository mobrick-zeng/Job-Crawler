"""常駐 Telegram bot：接收設定指令，並依排程啟動抓取子程序。

    python -m jobbot.bot
"""
from __future__ import annotations

import logging
import os
import queue
import re
import subprocess
import sys
import threading
import time
from datetime import datetime
from zoneinfo import ZoneInfo

from . import config, db, logsetup, notify, pending, process, scoring, slack, stats, summary, telegram
from .chat import TgChat, TgClick
from .sources import LABELS, SOURCES
from .models import Job
from .sources import linkedin_detail
from .sources.ats import LABELS as ATS_LABELS, fetch_board, find_board, parse_watch_arg
from .telegram import esc

log = logging.getLogger("jobbot.bot")

HELP = """<b>📖 指令說明</b>
藍色點一下執行；灰底點一下複製後修改。
清單型設定（kw、region、level、exclude、conflict、watch filter）都用 add／del／list／clear，多項用逗號。

<b>🔍 搜尋條件</b>
/kw 關鍵字　<code>/kw main add custody</code>
/region 主線地區　<code>/region add Malaysia</code>
/level 備案線職級字
<code>/salary main 400萬</code> — 年薪門檻（台幣）
<code>/score 7</code> — 只推幾分以上

<b>🚫 過濾與標註</b>
/exclude 排除字　<code>/exclude del 外包</code>
/conflict 衝突標註（標 ⚠️，不排除）

<b>🏢 官方職缺頁</b>
/watch 監看清單　<code>/watch add 網址 名稱</code>
<code>/watch filter add tokeniz</code>
/check 立即檢查

<b>💡 關注</b>　<code>/add_interested Acme</code>　/interested
<b>📮 投遞進度</b>　/applied　<code>/applied 網址 備註</code>
<b>🔎 查詢</b>　/history 推送紀錄　/top 高分排行　/low 低分　/queue 待補
<code>/top 7.5</code> — 7.5 分以上，分數高到低
<b>📊 統計</b>　/stats　<code>/stats 90</code>　/export 匯出 CSV
<code>/history custody</code>（也搜內文）
<b>🔘 日報按鈕</b>　點職缺編號 → ✅已投 🙈不要 💡關注 🚫排除
<b>📝 評分規則</b>　/profile 查看；傳 .md 檔更新
<code>/profile undo</code> 還原

<b>⚙️ 其他</b>
/settings　/sources　/now
<code>/time 09:00</code>　<code>/max 40</code>　<code>/label main 標題</code>
不加參數送出指令會回覆用法；完整說明：/help_all"""

HELP_FULL = """<b>📖 完整指令說明</b>
藍色指令點一下直接執行；灰底範例點一下可複製，改完再送出。
清單型設定都能用 add／del／list／clear，多個項目用逗號分隔，刪除不分大小寫。

<b>🔍 搜尋條件</b>
/kw — 關鍵字（main 主線／backup 備案線）
<code>/kw main add "digital assets" AND custody</code>
<code>/kw backup del 資深產品經理</code>
LinkedIn 支援 AND／OR／引號
/region — 主線地區
<code>/region add Malaysia</code>
<code>/region del Japan</code>
/level — 備案線職級字
<code>/level add manager</code>
<code>/level del vp</code>
/salary — 年薪門檻（台幣；0 = 不限）
<code>/salary main 400萬</code>
<code>/salary backup 150萬</code>
<code>/salary unknown off</code> — 不列沒寫薪資的（on 恢復）
<code>/score 7</code> — 只推幾分以上（0–10）

<b>🚫 過濾與標註</b>
/exclude — 排除字（標題或公司）
<code>/exclude add 外包</code>
<code>/exclude del 外包</code>
/conflict — 衝突標註（標 ⚠️，不排除）
<code>/conflict add 廠商A</code>
<code>/conflict del 廠商A</code>

<b>🏢 官方職缺頁</b>
/watch — 監看清單
<code>/watch add 職缺頁網址 名稱</code>
<code>/watch del 名稱</code>
<code>/watch filter add tokeniz</code> — 標題過濾字
<code>/watch filter del tokeniz</code>
<code>/watch hours 3</code> — 檢查間隔（小時）
/check — 立即檢查
支援 Lever、Greenhouse、Ashby、Workable、Oracle HCM。Oracle HCM 請先在職缺頁選好地點再貼網址

<b>💡 關注企業／方向</b>（標 💡、評分酌量加分）
<code>/add_interested Acme</code> — 會問是企業還是方向；企業會自動找官網職缺頁
<code>/add_interested 企業 範例銀行, Acme</code>
<code>/add_interested 方向 tokenized deposits</code>
/interested — 查看
<code>/interested del Acme</code>
<code>/interested clear</code>

<b>📋 紀錄</b>
<code>/applied 職缺網址 備註</code> — 記錄已投遞
/applied — 投遞進度（進行中）；點編號改狀態 📨已投遞 🗣️面試中 🎉Offer ❌未錄取 🚪放棄、加備註、刪除
<code>/applied all</code> — 含已結束的全部紀錄
<code>/applied del 職缺網址</code>

<b>🔎 查詢</b>（每頁 8 筆，下方按鈕翻頁）
/history — 推送紀錄（保留一年）；推送過的職缺也有編號按鈕
<code>/history custody</code> — 搜尋職稱／公司／地點／內文（/search 同）
/top — 推送過的職缺依分數高到低排列（預設用目前評分門檻）
<code>/top 7.5</code> — 只列 7.5 分以上
/low — 低分沒推送的職缺，含評分理由；點編號可 📤 手動推送，LinkedIn 職缺可 🔄 補內文重評
<code>/low custody</code> — 搜尋
/queue — 待補佇列：只有標題、等補內文或重評的職缺

<b>📊 統計與匯出</b>
/stats — 近 30 天：推送數、來源、分數分布、按鈕標記、每週推送、投遞結果
<code>/stats 90</code> — 指定天數（1–365）
/export — 匯出推送紀錄（含內文）、低分職缺、投遞進度三個 CSV，Excel 可直接開
<code>/export applied</code> — 只匯出一種（history／low／applied）

<b>🔘 日報職缺按鈕</b>
每則日報下方有職缺編號，點編號展開操作：
✅ 已投遞 — 記入 /applied，之後再出現標「已投過」（再點取消）
🙈 不要 — 只做標記（再點取消）
💡 關注公司 — 加入關注企業，並找官網職缺頁
🚫 排除公司 — 公司名加入排除字（/exclude del 還原）

<b>📝 評分規則</b>
/profile — 查看
直接傳 .md 或 .txt 檔 — 更新
<code>/profile set</code> — 換行後貼上內容更新
<code>/profile undo</code> — 還原上一版

<b>⚙️ 其他</b>
/settings — 目前設定
/sources — 開關來源
<code>/time 09:00</code> — 日報時間
<code>/max 40</code> — 每次最多幾筆（1–200）
<code>/label main 🎯 主線・海外</code>
<code>/label backup 🏠 台灣</code> — 兩條線的標題
/now — 立即產生日報
<code>/now force</code> — 連 LinkedIn 也強制抓（忽略 20 小時間隔）
/help — 精簡版說明
一則訊息可貼多行指令（每行都以 / 開頭；Slack 每行開頭是指令即可），會逐行執行，最多 20 行；某一行出錯會回報是第幾行，其他行照常執行
有一行不像指令時，整則當成一個指令：清單型設定會把每行當成一項；/label、/applied、/salary、/now、/watch add 只接受一行，會提醒你檢查、不執行"""


MULTI_MAX = 20  # 一則訊息最多拆成幾行指令
# 只接受一行參數的指令：參數有換行多半是多行指令裡某一行打錯，後面幾行混了進來
SINGLE_LINE_CMDS = {"label", "applied", "salary", "now"}
ONE_LINE_MSG = "這個指令一次只接受一行，請檢查後面幾行的指令（沒有執行）"
# 認得的指令（Slack 多行訊息判斷用；新增指令時一併加上）
KNOWN_CMDS = {
    "help", "help_all", "helpall", "start", "settings", "kw", "region", "level", "exclude", "conflict",
    "salary", "watch", "applied", "profile", "history", "search", "top", "stats", "export", "low", "queue",
    "add_interested", "addinterested", "interest", "interested", "score", "sources", "time", "max", "label",
    "now", "check",
}

SLACK_NOTE = "<i>Slack：指令不用加斜線，直接私訊例如 kw main add custody；按鈕操作與 Telegram 相同。</i>\n\n"

COMMANDS = [
    ("settings", "目前設定"), ("kw", "關鍵字 main/backup add/del/list"), ("region", "主線地區 add/del/list"),
    ("salary", "年薪門檻"), ("level", "備案線職級字 add/del/list"), ("exclude", "排除字 add/del/list"), ("conflict", "衝突標註 add/del/list"),
    ("score", "評分門檻"), ("label", "兩條線的標題"), ("watch", "官方職缺頁"), ("check", "立即檢查官方職缺頁"),
    ("add_interested", "新增關注企業／方向"), ("interested", "關注清單：查看／刪除"),
    ("applied", "投遞進度：狀態／備註"), ("profile", "評分規則：查看／更新"), ("history", "推送紀錄：最近／搜尋"), ("top", "高分排行：/top 7.5"), ("low", "低分沒推送的職缺"), ("queue", "待補佇列"), ("stats", "統計"), ("export", "匯出 CSV"), ("sources", "開關來源"), ("time", "每日推送時間"),
    ("max", "每次最多幾筆"), ("now", "立即產生日報"), ("help", "說明"), ("help_all", "完整指令說明"),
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


def _chunks(text: str, size: int) -> list[str]:
    """依行切段，每段不超過 size 字。"""
    out, cur = [], ""
    for line in text.splitlines(keepends=True):
        if cur and len(cur) + len(line) > size:
            out.append(cur)
            cur = ""
        cur += line[:size]
    if cur:
        out.append(cur)
    return out


def money_text(v: int) -> str:
    return "不限" if not v else f"NT${v / 10000:g}萬/年"


PROFILE_MAX_BYTES = 50 * 1024
PAGE_SIZE = 8  # 查詢結果每頁幾筆
# 投遞進度：代碼 → (狀態, 圖示, 名稱)
PROGRESS = {"a": ("applied", "📨", "已投遞"), "i": ("interview", "🗣️", "面試中"), "o": ("offer", "🎉", "Offer"),
            "r": ("rejected", "❌", "未錄取"), "w": ("withdrawn", "🚪", "放棄")}
STATUS_INFO = {st: (code, icon, name) for code, (st, icon, name) in PROGRESS.items()}


def _line_tag(line: str) -> str:
    return "🎯" if line == "main" else "🏠"


def _score(sc) -> str:
    return f" ⭐{sc:.1f}" if sc is not None else ""


def _loc(loc: str) -> str:
    return f" · {esc(loc[:25])}" if loc else ""


def _profile_backup():
    return config.PROFILE_PATH.with_suffix(config.PROFILE_PATH.suffix + ".bak")


class Bot:
    def __init__(self):
        self.conn = db.connect()
        self.offset = db.kv_get(self.conn, "tg_offset", 0) or 0
        self.proc: subprocess.Popen | None = None
        self.tz = ZoneInfo(config.TZ_NAME)
        self.rescoring: set[str] = set()
        self.inbox: queue.Queue = queue.Queue()  # Telegram 與 Slack 的事件都放這裡，由主執行緒依序處理
        self.slack_client = None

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
            f"<b>主線</b>（{esc(s['labels']['main'])}）關鍵字：{esc('、'.join(s['main']['keywords']) or '（未設定）')}\n"
            f"　地區：{esc('、'.join(s['main']['regions']) or '（未設定，只搜台灣遠端）')}\n"
            f"　年薪門檻：{money_text(s['main']['salary_min_year_twd'])}\n"
            f"<b>備案線</b>（{esc(s['labels']['backup'])}）關鍵字：{esc('、'.join(s['backup']['keywords']) or '（未設定）')}\n"
            f"　年薪門檻：{money_text(s['backup']['salary_min_year_twd'])}\n"
            f"　職級字：{esc('、'.join(s['backup']['levels']))}\n"
            f"排除字：{esc('、'.join(s['exclude']) or '無')}\n"
            f"衝突標註：{esc('、'.join(s['conflicts']) or '無')}\n"
            f"關注企業：{esc('、'.join(s['interests']['companies']) or '無')}　"
            f"關注方向：{esc('、'.join(s['interests']['topics']) or '無')}\n"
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
            if "\n" in rest.strip():  # 監看名稱不會有換行；filter 是清單，可以換行
                return ONE_LINE_MSG
            target, _, name = rest.strip().partition(" ")
            parsed = parse_watch_arg(target if target.startswith("http") else rest)
            if not parsed:
                return ("看不懂這個網址。支援：jobs.lever.co/…、job-boards.greenhouse.io/…、jobs.ashbyhq.com/…、"
                        "apply.workable.com/…、…oraclecloud.com/hcmUI/CandidateExperience/…/sites/…，"
                        "或「/watch add lever certik」")
            ats, slug = parsed
            if target.startswith("http"):
                name = name.strip()
            else:
                name = " ".join(rest.split()[2:])
            entry = {"ats": ats, "slug": slug, "name": name or slug.split("?")[0].split("/")[-1]}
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
        if sub in ("del", "rm"):
            n = db.del_applied(self.conn, rest.strip())
            return "已刪除" if n else "找不到這筆紀錄"
        url = sub
        if not url.startswith("http"):
            return "用法：/applied 職缺網址 [備註]"
        mkey = ""
        row = self.conn.execute("SELECT company, title FROM ats_jobs WHERE url=?", (url,)).fetchone()
        if row:
            mkey = process.merge_key(Job("x", "x", row[1], row[0], url))
        db.add_applied(self.conn, url, mkey, rest.strip())
        return "已記錄。之後這個職缺再出現會標「已投過」，下架時也會通知你。"

    # ---------- 關注企業／方向 ----------
    def interests_text(self) -> str:
        it = self.s["interests"]
        return ("<b>關注清單</b>\n"
                f"🏢 企業：{esc('、'.join(it['companies']) or '（無）')}\n"
                f"🧭 方向：{esc('、'.join(it['topics']) or '（無）')}\n"
                "符合的職缺會標 💡，評分時酌量加分（硬條件不符仍是低分）")

    def add_interests(self, kind: str, items: list[str]) -> list[str]:
        s = self.s
        lst = s["interests"]["companies" if kind == "c" else "topics"]
        added = [x for x in items if x.lower() not in (y.lower() for y in lst)]
        lst.extend(added)
        self.save(s)
        return added

    def suggest_watch(self, chat, company: str):
        """替關注企業找官網職缺頁，找到就給「加入監看」按鈕。"""
        if any(company.lower() in ((w.get("name") or "").lower(), w["slug"].lower()) for w in self.s["watch"]):
            return
        found = find_board(company)
        if not found:
            return chat.send(
                f"找不到 {esc(company)} 的公開職缺頁（Lever／Greenhouse／Ashby／Workable）。\n"
                "• 有職缺頁網址的話：/watch add 網址 名稱\n"
                "• 或在 LinkedIn 對這家公司設定 Job Alert，日報會一起收進來")
        ats, slug, n = found
        pend = db.kv_get(self.conn, "watch_suggest", {}) or {}
        key = str(int(time.time() * 1000) % 10**9)
        pend = dict(list(pend.items())[-20:])
        pend[key] = {"ats": ats, "slug": slug, "name": company}
        db.kv_set(self.conn, "watch_suggest", pend)
        chat.send(f"找到 {esc(company)} 的 {ATS_LABELS.get(ats, ats)} 職缺頁（{n} 個職缺），要加入官網監看嗎？",
                      reply_markup={"inline_keyboard": [[{"text": "➕ 加入監看", "callback_data": f"iw:{key}"}]]})

    def cmd_add_interested(self, chat, arg: str):
        m = re.match(r"(企業|公司|company|方向|topic)\s+(.+)", arg, re.I | re.S)
        if m:
            kind = "c" if m.group(1).lower() in ("企業", "公司", "company") else "t"
            items = split_list(m.group(2))
            added = self.add_interests(kind, items)
            chat.send(f"已加入：{esc('、'.join(added) or '（都已在清單中）')}\n\n" + self.interests_text())
            if kind == "c":
                for c in added:
                    self.suggest_watch(chat, c)
            return None
        items = split_list(arg)
        if not items:
            return chat.send("用法：/add_interested Acme（會問你是企業還是方向）\n"
                                 "或 /add_interested 企業 範例銀行, Acme　/add_interested 方向 tokenized deposits")
        pend = db.kv_get(self.conn, "interest_pending", {}) or {}
        key = str(int(time.time() * 1000) % 10**9)
        pend = dict(list(pend.items())[-20:])
        pend[key] = items
        db.kv_set(self.conn, "interest_pending", pend)
        kb = {"inline_keyboard": [[{"text": "🏢 企業", "callback_data": f"int:c:{key}"},
                                   {"text": "🧭 方向", "callback_data": f"int:t:{key}"}]]}
        return chat.send(f"「{esc('、'.join(items))}」是企業還是方向？", reply_markup=kb)

    def cmd_interested(self, arg: str) -> str:
        sub, _, rest = arg.partition(" ")
        if sub.lower() in ("del", "rm", "remove") and rest.strip():
            low = {x.lower() for x in split_list(rest)}
            s = self.s
            for k in ("companies", "topics"):
                s["interests"][k] = [x for x in s["interests"][k] if x.lower() not in low]
            self.save(s)
        elif sub.lower() == "clear":
            s = self.s
            s["interests"] = {"companies": [], "topics": []}
            self.save(s)
        elif sub:
            return "用法：/interested　/interested del Acme　/interested clear"
        return self.interests_text()

    # ---------- 查詢（分頁） ----------
    def _date(self, ts) -> str:
        return datetime.fromtimestamp(ts, self.tz).strftime("%m/%d")

    def page_view(self, kind: str, query: str, page: int, qkey: str,
                  open_id: str | None = None) -> tuple[str, dict | None]:
        """kind：h 推送紀錄、t 高分排行、l 低分沒推送、q 待補佇列。回傳 (訊息, 按鈕)。"""
        if kind in ("a", "A"):
            return self.applied_view(kind, page)
        off = page * PAGE_SIZE
        refs, lines, marks = [], [], {}
        qtext = f"：「{esc(query)}」" if query else ""
        if kind in ("h", "t"):
            if kind == "t":
                total, rows = db.top_history(self.conn, float(query), off, PAGE_SIZE)
                title = f"<b>🏆 高分職缺</b>：{esc(query)} 分以上，分數高到低"
                if not total:
                    return f"推送紀錄裡沒有 {esc(query)} 分以上的職缺。", None
            else:
                total, rows = db.search_history(self.conn, query, off, PAGE_SIZE)
                title = f"<b>📋 推送紀錄</b>{qtext}"
            empty = "推送紀錄"
            for i, (ts, line, t, co, loc, url, sc, jid, st) in enumerate(rows, off + 1):
                mark = summary.MARKS.get(st, "")
                lines.append(f"{i}. {self._date(ts)} {_line_tag(line)}{_score(sc)}{mark} "
                             f'<a href="{esc(url)}">{esc(t[:90])}</a>\n　　{esc(co)}{_loc(loc)}')
                if jid:
                    refs.append((i, jid))
                    marks[jid] = st
        elif kind == "l":
            total, rows = db.search_low(self.conn, query, off, PAGE_SIZE)
            title, empty = f"<b>📉 低分沒推送</b>{qtext}", "低分職缺紀錄"
            low_btns, open_row = [], None
            for i, (ts, line, t, co, loc, url, sc, reason, uid) in enumerate(rows, off + 1):
                why = f"\n　　💬 {esc(reason[:90])}" if reason else ""
                lines.append(f"{i}. {self._date(ts)} {_line_tag(line)}{_score(sc)} "
                             f'<a href="{esc(url)}">{esc(t[:90])}</a>\n　　{esc(co)}{_loc(loc)}{why}')
                lid = db.job_id(uid)
                low_btns.append({"text": f"▶{i}" if lid == open_id else str(i),
                                 "callback_data": f"lo:o:{i}:{lid}:{page}:{qkey}"})
                if lid == open_id:
                    open_row = uid
        else:
            items = []
            for uid, e in pending.load(self.conn).items():
                j = e["job"]
                if query and not any(query.lower() in (j.get(k) or "").lower() for k in ("title", "company", "location")):
                    continue
                sc = db.get_score(self.conn, uid)
                items.append((sc[0] if sc else None, e["ts"], j))
            items.sort(key=lambda x: (x[0] is not None, x[0] or 0), reverse=True)
            total, rows = len(items), items[off:off + PAGE_SIZE]
            title = f"<b>⏳ 待補佇列</b>{qtext}"
            empty = "待補佇列"
            now = time.time()
            for i, (sc, ts, j) in enumerate(rows, off + 1):
                days = int((now - ts) // 86400)
                state = "有內文、待重評" if j.get("description") else "缺內文"
                lines.append(f"{i}.{_score(sc) or ' 未評分'} "
                             f'<a href="{esc(j.get("url", ""))}">{esc((j.get("title") or "")[:90])}</a>\n'
                             f"　　{esc(j.get('company') or '')} · 已等 {days} 天 · {state}")
        if not total:
            return (f"找不到含「{esc(query)}」的{empty}。" if query else f"{empty}目前是空的。"), None
        pages = (total + PAGE_SIZE - 1) // PAGE_SIZE
        head = f"{title}　共 {total} 筆" + (f"（第 {page + 1}／{pages} 頁）" if pages > 1 else "")
        if kind == "l" and page == 0:
            head += "\n分數低於門檻、沒推送的職缺（保留一年）。點編號可手動推送；LinkedIn 職缺可補內文重評"
        if kind == "q" and page == 0:
            head += f"\nLinkedIn 只有標題或沒評到分的職缺，等補內文後重評；超過 {config.PENDING_DAYS} 天列進日報 👀"
        kb = summary.job_keyboard(refs, marks) or {"inline_keyboard": []}
        if kind == "l":
            kb["inline_keyboard"] += [low_btns[j:j + summary.KB_COLS] for j in range(0, len(low_btns), summary.KB_COLS)]
            if open_row:
                cb = lambda act: f"lo:{act}::{open_id}:{page}:{qkey}"  # noqa: E731
                acts = [{"text": "📤 推送", "callback_data": cb("p")}]
                if open_row.startswith("linkedin:") and scoring.enabled():
                    acts.append({"text": "🔄 補內文重評", "callback_data": cb("r")})
                kb["inline_keyboard"] += [acts, [{"text": "✖ 收起", "callback_data": cb("c")}]]
        nav = []
        if page > 0:
            nav.append({"text": "◀ 上一頁", "callback_data": f"pg:{kind}:{page - 1}:{qkey}"})
        if page + 1 < pages:
            nav.append({"text": "下一頁 ▶", "callback_data": f"pg:{kind}:{page + 1}:{qkey}"})
        if nav:
            kb["inline_keyboard"].append(nav)
        return head + "\n\n" + "\n".join(lines), (kb if kb["inline_keyboard"] else None)

    def _ago(self, ts) -> str:
        days = int((time.time() - ts) // 86400)
        return "今天更新" if days <= 0 else f"{days} 天前更新"

    def applied_view(self, kind: str, page: int, open_aid: str | None = None,
                     confirm: bool = False) -> tuple[str, dict | None]:
        """投遞進度：a 進行中、A 全部。點編號展開：改狀態、加備註、刪除。"""
        everything = db.list_progress(self.conn, active_only=False)
        rows = [r for r in everything if kind == "A" or r[4] in db.APPLIED_ACTIVE]
        count = {st: sum(r[4] == st for r in everything) for st in STATUS_INFO}
        closed = count["rejected"] + count["withdrawn"]
        if not rows:
            if everything:
                return f"沒有進行中的投遞（已結束 {closed} 筆）。看全部：/applied all", None
            return "還沒有投遞紀錄。在日報職缺按「✅ 已投遞」，或用 /applied 職缺網址 [備註]", None
        pages = (len(rows) + PAGE_SIZE - 1) // PAGE_SIZE
        page = min(page, pages - 1)
        stats = " · ".join(f"{STATUS_INFO[st][1]} {count[st]}" for st in db.APPLIED_ACTIVE)
        head = (f"<b>📮 投遞進度</b>（{'全部' if kind == 'A' else '進行中'} {len(rows)} 筆"
                + (f"，第 {page + 1}／{pages} 頁" if pages > 1 else "") + f"）\n{stats}｜已結束 {closed}")
        if kind == "a" and closed:
            head += "（/applied all 看全部）"
        lines, grid = [], []
        for i, (aid, url, note, ts, st, upd, memo) in enumerate(rows[page * PAGE_SIZE:(page + 1) * PAGE_SIZE],
                                                               page * PAGE_SIZE + 1):
            _c, icon, name = STATUS_INFO.get(st, ("a", "📨", "已投遞"))
            last = (memo or "").strip().split("\n")[-1]
            lines.append(f'{i}. {icon} <a href="{esc(url)}">{esc((note or url)[:90])}</a>\n'
                         f"　　{name} · 投遞 {self._date(ts)} · {self._ago(upd)}"
                         + (f"\n　　📝 {esc(last[:90])}" if last else ""))
            grid.append({"text": f"▶{i}" if aid == open_aid else f"{i}{icon}",
                         "callback_data": f"ap:o:{i}:{aid}:{kind}:{page}"})
        kb = [grid[j:j + summary.KB_COLS] for j in range(0, len(grid), summary.KB_COLS)]
        row = db.applied_by_aid(self.conn, open_aid) if open_aid else None
        if row:
            cb = lambda act, arg="": f"ap:{act}:{arg}:{open_aid}:{kind}:{page}"  # noqa: E731
            btn = lambda code: {"text": ("✓" if PROGRESS[code][0] == row[4] else "") + PROGRESS[code][1] + PROGRESS[code][2],  # noqa: E731
                                "callback_data": cb("s", code)}
            kb.append([btn("a"), btn("i"), btn("o")])
            kb.append([btn("r"), btn("w")])
            if confirm:
                kb.append([{"text": "⚠️ 確定刪除", "callback_data": cb("D")}, {"text": "取消", "callback_data": cb("o")}])
            else:
                kb.append([{"text": "📝 加備註", "callback_data": cb("m")}, {"text": "🗑 刪除", "callback_data": cb("d")}])
            kb.append([{"text": "✖ 收起", "callback_data": cb("c")}])
        nav = []
        if page > 0:
            nav.append({"text": "◀ 上一頁", "callback_data": f"pg:{kind}:{page - 1}:"})
        if page + 1 < pages:
            nav.append({"text": "下一頁 ▶", "callback_data": f"pg:{kind}:{page + 1}:"})
        if nav:
            kb.append(nav)
        return head + "\n\n" + "\n".join(lines), {"inline_keyboard": kb}

    def applied_action(self, click, val: str):
        act, arg, aid, kind, page = (val.split(":") + [""] * 5)[:5]
        kind = kind if kind in ("a", "A") else "a"
        page = int(page) if page.isdigit() else 0
        row = db.applied_by_aid(self.conn, aid)
        toast, open_aid, confirm, info = "", None, False, False
        if not row:
            toast = "找不到這筆投遞紀錄（可能已刪除）"
        else:
            _aid, url, note, _ts, st, _upd, memo = row
            label = note or url
            if act == "o":
                open_aid, info = aid, True
                toast = label + (f"\n📝 {memo}" if memo else "")
            elif act == "s" and arg in PROGRESS:
                new = PROGRESS[arg][0]
                db.set_progress(self.conn, url, status=new)
                toast = f"{PROGRESS[arg][1]} 已改為「{PROGRESS[arg][2]}」"
                if kind == "a" and new not in db.APPLIED_ACTIVE:
                    toast += "，已移到 /applied all"
            elif act == "m":
                open_aid = aid
                ask = (f"請<b>回覆這則訊息</b>輸入「{esc(label[:60])}」的備註（會自動加上日期）" if click.platform == "tg"
                       else f"「{esc(label[:60])}」的備註（會自動加上日期）")
                wait_id = click.prompt(ask, "例如：一面約 12/27", url)
                if wait_id:  # Telegram：記住要等哪一則訊息的回覆
                    wait = db.kv_get(self.conn, "memo_wait", {}) or {}
                    wait = dict(list(wait.items())[-20:])
                    wait[wait_id] = url
                    db.kv_set(self.conn, "memo_wait", wait)
                    toast = "請在下方回覆備註"
            elif act == "d":
                open_aid, confirm = aid, True
            elif act == "D":
                db.del_applied(self.conn, url)
                toast = "🗑 已刪除"
        click.answer(toast, info=info)
        text, kb = self.applied_view(kind, page, open_aid, confirm)
        click.edit(text, kb)
        return None

    def handle_memo_reply(self, chat, msg: dict) -> bool:
        """Telegram：使用者回覆「輸入備註」那則訊息時，把內容存成投遞備註。"""
        reply_to = msg.get("reply_to_message") or {}
        wait = db.kv_get(self.conn, "memo_wait", {}) or {}
        url = wait.pop(str(reply_to.get("message_id")), None)
        text = (msg.get("text") or "").strip()
        if not url or not text or text.startswith("/"):
            return False
        db.kv_set(self.conn, "memo_wait", wait)
        self.save_memo(chat, url, text)
        return True

    def save_memo(self, chat, url: str, text: str) -> None:
        text = text.strip()
        if not db.applied_by_aid(self.conn, db.job_id(url)):
            chat.send("這筆投遞紀錄已不存在。")
            return
        db.set_progress(self.conn, url, memo_line=text[:300])
        chat.send(f"📝 已加入備註：{esc(text[:300])}\n/applied 查看投遞進度")

    # ---------- 統計與匯出 ----------
    def cmd_stats(self, chat, arg: str):
        a = arg.strip().rstrip("天d")
        if a and not (a.isdigit() and 1 <= int(a) <= 365):
            return chat.send("用法：/stats（近 30 天）或 /stats 7、/stats 90（1–365 天）")
        return chat.send(stats.stats_text(self.conn, int(a or 30), self.tz))

    def cmd_export(self, chat, arg: str):
        a = arg.strip().lower()
        kinds = list(stats.EXPORTS) if a in ("", "all") else [a]
        if any(k not in stats.EXPORTS for k in kinds):
            return chat.send("用法：/export（全部）或 /export history｜low｜applied")
        for k in kinds:
            name, data, n = stats.export_csv(self.conn, k, self.tz)
            if not n:
                chat.send(f"{stats.EXPORTS[k][0]}：沒有資料，略過")
                continue
            try:
                chat.send_file(name, data, f"{stats.EXPORTS[k][0]}（{n} 筆）")
            except Exception as e:  # noqa: BLE001
                chat.send(f"{stats.EXPORTS[k][0]} 匯出失敗：{esc(e)}")
        return None

    # ---------- 低分職缺救回 ----------
    @staticmethod
    def _low_job(row) -> Job:
        uid, _ts, line, source, title, company, location, url, score, reason = row
        j = Job(source or uid.split(":", 1)[0], uid.split(":", 1)[1], title or "", company or "", url or "",
                location=location or "", line=line or "main")
        j.score, j.reason = score, reason or ""
        return j

    def push_low(self, conn, row, chat) -> None:
        """把低分職缺移進推送紀錄，發一張帶按鈕的職缺卡片。"""
        j = self._low_job(row)
        db.add_history(conn, [j])
        db.del_low(conn, j.uid)
        chat.send("📤 <b>手動推送</b>\n\n" + summary.job_block(j, 1),
                      reply_markup=summary.job_keyboard([(1, db.job_id(j.uid))]))

    def rescore_low(self, uid: str, chat) -> None:
        """背景執行：補 LinkedIn 內文後重新評分（429 時可能要等幾分鐘）。"""
        conn = db.connect()
        try:
            row = conn.execute(f"SELECT {db.LOW_COLS} FROM low_jobs WHERE uid=?", (uid,)).fetchone()
            if not row:
                return
            j = self._low_job(row)
            old = j.score
            j.score = None
            _ok, err = linkedin_detail.enrich([j], 1)
            if not j.description:
                chat.send(f"🔄 {esc(j.title)}：抓不到 LinkedIn 內文（{esc(err or '職缺可能已關閉')}），沒有重評。"
                              "稍後再試，或直接點開連結確認。")
                return
            conn.execute("DELETE FROM scores WHERE uid=?", (uid,))
            conn.commit()
            _n, err = scoring.score_jobs([j], conn)
            if j.score is None:
                chat.send(f"🔄 {esc(j.title)}：評分失敗（{esc(err)}）")
                return
            db.update_low_score(conn, uid, j.score, j.reason)
            floor = db.load_settings(conn)["score_min"]
            verdict = "達到門檻" if j.score >= floor else "仍低於門檻"
            old_txt = f"{old:.1f}" if old is not None else "未評分"
            kb = {"inline_keyboard": [[{"text": "📤 推送", "callback_data": f"lo:p::{db.job_id(uid)}::"}]]}
            chat.send(f"🔄 <b>補內文重評</b>：{esc(j.title)}｜{esc(j.company)}\n"
                          f"⭐ {old_txt} → {j.score:.1f}（{verdict} {floor:g}）\n💬 {esc(j.reason)}", reply_markup=kb)
        except Exception as e:  # noqa: BLE001
            log.exception("重評失敗")
            chat.send(f"🔄 重評失敗：{esc(e)}")
        finally:
            self.rescoring.discard(uid)
            conn.close()

    def low_action(self, click, val: str):
        act, _n, lid, page, qkey = (val.split(":") + [""] * 5)[:5]
        row = db.low_by_lid(self.conn, lid)
        toast, open_id, info = "", None, False
        if not row:
            toast = "找不到這筆（可能已推送或超過一年已清除）"
        elif act == "o":
            open_id, info = lid, True
            toast = f"{row[4]} — {row[5]}"
        elif act == "p":
            self.push_low(self.conn, row, click.chat)
            toast = "📤 已推送，卡片在下方"
        elif act == "r":
            if row[0] in self.rescoring:
                toast = "這筆正在重評中"
            else:
                self.rescoring.add(row[0])
                threading.Thread(target=self.rescore_low, args=(row[0], click.chat), daemon=True).start()
                toast = "🔄 補內文重評中，完成後通知（LinkedIn 擋的話可能要幾分鐘）"
        click.answer(toast, info=info)
        if not page.isdigit():  # 重評結果訊息上的按鈕：推送後拿掉按鈕
            if act == "p" and row:
                click.edit_kb(None)
            return None
        query = (db.kv_get(self.conn, "page_query", {}) or {}).get(qkey, "") if qkey else ""
        text, kb = self.page_view("l", query, int(page), qkey, open_id)
        click.edit(text, kb)
        return None

    def cmd_page(self, chat, kind: str, query: str):
        qkey = ""
        if query:  # 查詢字串存起來，按鈕只帶短代號（按鈕資料上限 64 bytes）
            saved = db.kv_get(self.conn, "page_query", {}) or {}
            qkey = str(int(time.time() * 1000) % 10**9)
            saved = dict(list(saved.items())[-30:])
            saved[qkey] = query
            db.kv_set(self.conn, "page_query", saved)
        text, kb = self.page_view(kind, query, 0, qkey)
        return chat.send(text, reply_markup=kb)

    def cmd_top(self, chat, arg: str):
        """/top 7：推送紀錄中 7 分以上，依分數排列；不帶數字用目前的評分門檻"""
        try:
            v = float(arg) if arg else float(self.s.get("score_min") or 7)
            assert 0 <= v <= 10
        except (ValueError, AssertionError):
            return chat.send("用法：/top 7（列出 7 分以上，0–10，可用小數如 7.5）")
        return self.cmd_page(chat, "t", f"{v:g}")

    def page_turn(self, click, val: str):
        click.answer()
        kind, page, qkey = (val.split(":") + ["", "", ""])[:3]
        query = (db.kv_get(self.conn, "page_query", {}) or {}).get(qkey, "") if qkey else ""
        if kind not in ("h", "t", "l", "q", "a", "A") or not page.isdigit() or (qkey and not query):
            return click.chat.send("這個按鈕已失效，請重新查詢")
        text, kb = self.page_view(kind, query, int(page), qkey)
        click.edit(text, kb)
        return None

    # ---------- 評分規則 ----------
    def show_profile(self, chat):
        if not config.PROFILE_PATH.exists():
            return chat.send("還沒有評分規則，評分功能未啟用。\n直接傳 .md 檔給我，或用 /profile set 換行後貼上內容。")
        text = config.PROFILE_PATH.read_text(encoding="utf-8")
        blocks = [f"<b>目前的評分規則</b>（{len(text)} 字）"] + [
            f"<pre>{esc(p)}</pre>" for p in _chunks(text, 3500)]
        for m in telegram.split_blocks(blocks):
            chat.send(m)

    def save_profile(self, content: str) -> str:
        content = content.strip()
        if len(content) < 20:
            return "內容太短，沒有更新。"
        if len(content.encode("utf-8")) > PROFILE_MAX_BYTES:
            return f"內容太長（上限 {PROFILE_MAX_BYTES // 1024} KB），沒有更新。"
        config.PROFILE_PATH.parent.mkdir(parents=True, exist_ok=True)
        if config.PROFILE_PATH.exists():
            _profile_backup().write_text(config.PROFILE_PATH.read_text(encoding="utf-8"), encoding="utf-8")
        config.PROFILE_PATH.write_text(content + "\n", encoding="utf-8")
        n = db.clear_scores(self.conn)
        note = "" if os.environ.get("ANTHROPIC_API_KEY") else "\n⚠️ 尚未設定 ANTHROPIC_API_KEY，評分仍未啟用。"
        return (f"✅ 評分規則已更新（{len(content)} 字），清除 {n} 筆評分快取。\n"
                f"還沒推送過的職缺會用新規則重新評分；已推送或已判定低分的不會再出現。\n"
                f"想還原上一版：/profile undo{note}")

    def cmd_profile(self, chat, arg: str):
        if arg[:3].lower() == "set" and (len(arg) == 3 or arg[3].isspace()):
            sub, rest = "set", arg[3:]
        else:
            sub, _, rest = arg.partition(" ")
            sub = sub.strip().lower()
        if sub in ("", "show"):
            return self.show_profile(chat)
        if sub == "set":
            if not rest.strip():
                return chat.send("用法：/profile set 換行後貼上完整內容（或直接傳 .md 檔）")
            return chat.send(self.save_profile(rest))
        if sub == "undo":
            bak = _profile_backup()
            if not bak.exists():
                return chat.send("沒有上一版可以還原。")
            current = config.PROFILE_PATH.read_text(encoding="utf-8") if config.PROFILE_PATH.exists() else ""
            config.PROFILE_PATH.write_text(bak.read_text(encoding="utf-8"), encoding="utf-8")
            if current:
                bak.write_text(current, encoding="utf-8")
            db.clear_scores(self.conn)
            return chat.send("↩️ 已還原上一版評分規則（再執行一次 /profile undo 可以換回來）。")
        return chat.send("用法：/profile　/profile set …　/profile undo，或直接傳 .md 檔")

    def handle_document(self, chat, doc: dict):
        name = (doc.get("file_name") or "").lower()
        if not name.endswith((".md", ".txt", ".markdown")):
            return chat.send("只接受 .md 或 .txt 檔，用來更新評分規則。")
        try:
            raw = telegram.download(doc["file_id"], PROFILE_MAX_BYTES)
            content = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            return chat.send("檔案不是 UTF-8 編碼，沒有更新。")
        except Exception as e:  # noqa: BLE001
            return chat.send(f"下載失敗：{esc(e)}")
        return chat.send(self.save_profile(content))

    def handle(self, chat, text: str):
        if not hasattr(chat, "send"):  # 相容：直接給 Telegram chat id
            chat = TgChat(chat)
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        if self._is_multi(chat, lines):
            # 一次貼多行指令：逐行執行，某一行出錯不影響其他行
            for i, ln in enumerate(lines[:MULTI_MAX], 1):
                try:
                    self._handle_one(chat, ln)
                except Exception:
                    log.exception("多行指令第 %d 行失敗", i)
                    try:
                        chat.send(f"第 {i} 行執行失敗：<code>{esc(ln[:200])}</code>")
                    except Exception:
                        log.exception("回報失敗")
            if len(lines) > MULTI_MAX:
                chat.send(f"一次最多執行 {MULTI_MAX} 行指令，後面 {len(lines) - MULTI_MAX} 行沒有執行。")
            return None
        return self._handle_one(chat, text)

    @staticmethod
    def _is_multi(chat, lines: list[str]) -> bool:
        """多行且每行都是指令：Telegram 看是否 / 開頭；Slack 不用斜線，看第一個字是不是已知指令。
        /profile set 本來就要多行，不拆（有沒有斜線都算）。"""
        if len(lines) < 2:
            return False
        words = [ln.split(None, 1)[0].split("@")[0].lstrip("/").lower() for ln in lines]
        if any(w == "profile" and re.match(r"/?\S+\s+set\b", ln, re.I) for w, ln in zip(words, lines)):
            return False
        if chat.platform == "slack":
            return all(w in KNOWN_CMDS for w in words)
        return all(ln.startswith("/") for ln in lines)

    def _handle_one(self, chat, text: str):
        m = re.match(r"\s*(\S+)[ \t]*(.*)", text, re.S)
        cmd, arg = (m.group(1), m.group(2)) if m else ("", "")
        cmd = cmd.split("@")[0].lower().lstrip("/")
        arg = arg.strip()
        reply = lambda t, **k: chat.send(t, **k)  # noqa: E731
        if cmd in SINGLE_LINE_CMDS and "\n" in arg:
            return reply(ONE_LINE_MSG)

        note = SLACK_NOTE if chat.platform == "slack" else ""
        if cmd in ("help_all", "helpall") or (cmd == "help" and arg.lower() in ("all", "full")):
            return reply(note + HELP_FULL)
        if cmd in ("start", "help"):
            return reply(note + HELP)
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
            if arg.lower() in ("", "list", "all"):
                return self.cmd_page(chat, "A" if arg.lower() == "all" else "a", "")
            return reply(self.cmd_applied(arg))
        if cmd == "profile":
            return self.cmd_profile(chat, arg)
        if cmd in ("history", "search"):
            return self.cmd_page(chat, "h", arg)
        if cmd == "top":
            return self.cmd_top(chat, arg)
        if cmd == "stats":
            return self.cmd_stats(chat, arg)
        if cmd == "export":
            return self.cmd_export(chat, arg)
        if cmd == "low":
            return self.cmd_page(chat, "l", arg)
        if cmd == "queue":
            return self.cmd_page(chat, "q", arg)
        if cmd in ("add_interested", "addinterested", "interest"):
            return self.cmd_add_interested(chat, arg)
        if cmd == "interested":
            return reply(self.cmd_interested(arg))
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
        if cmd == "label":
            s = self.s
            line, _, text = arg.partition(" ")
            if line not in ("main", "backup") or not text.strip():
                return reply("用法：/label main 🎯 主線・海外　或　/label backup 🏠 台灣\n"
                             f"目前：主線「{esc(s['labels']['main'])}」、備案線「{esc(s['labels']['backup'])}」")
            s["labels"][line] = text.strip()[:40]
            self.save(s)
            return reply(f"已更新：{esc(s['labels'][line])}")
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

    def job_action(self, click, val: str):
        """日報職缺按鈕：o 展開、c 收起、a 已投遞、s 不要、i 關注公司、x 排除公司。"""
        act, _, rest = val.partition(":")
        jid = rest.rsplit(":", 1)[-1]
        refs, extra = [], []  # 從原本的按鈕還原這則訊息有哪些職缺；其他按鈕（例如翻頁）原樣保留
        for row in click.kb.get("inline_keyboard", []):
            if not any((b.get("callback_data") or "").startswith("j:") for b in row):
                extra.append(row)
                continue
            for b in row:
                parts = (b.get("callback_data") or "").split(":")
                if parts[:2] == ["j", "o"] and len(parts) == 4 and parts[2].isdigit():
                    refs.append((int(parts[2]), parts[3]))
        row = db.history_job(self.conn, jid)
        if not row:
            return click.answer("找不到這筆職缺（推送紀錄只保留一年）", alert=True)
        uid, title, company, url, status = row
        toast, open_jid, follow, info = "", None, None, False
        if act == "o":
            open_jid, info = jid, True
            toast = f"{title} — {company}"
        elif act == "a":
            if status == "applied":
                db.del_applied(self.conn, url)
                status, toast = None, "已取消已投遞"
            else:
                mkey = process.merge_key(Job("x", "x", title or "", company or "", url))
                db.add_applied(self.conn, url, mkey, f"{company}｜{title}")
                status, toast = "applied", "✅ 已記錄投遞，之後再出現會標「已投過」，下架也會通知"
        elif act == "s":
            status = None if status == "skip" else "skip"
            toast = "已取消" if status is None else "🙈 已標記不要"
        elif act in ("i", "x"):
            if not company:
                return click.answer("這筆職缺沒有公司名稱")
            if act == "i":
                added = self.add_interests("c", [company])
                status = "interest"
                toast = f"💡 已關注 {company}（/interested del {company} 可移除）"
                if added:
                    follow = company
            else:
                s = self.s
                if company.lower() not in (y.lower() for y in s["exclude"]):
                    s["exclude"].append(company)
                    self.save(s)
                status = "exclude"
                toast = f"🚫 已排除 {company}（/exclude del {company} 可還原）"
        if act in ("a", "s", "i", "x"):
            db.set_status(self.conn, jid, status)
        click.answer(toast, info=info)
        if refs:
            kb = summary.job_keyboard(refs, db.statuses(self.conn, [j for _n, j in refs]), open_jid,
                                      {"status": status, "company": company})
            kb["inline_keyboard"] += extra
            click.edit_kb(kb)
        if follow:
            self.suggest_watch(click.chat, follow)
        return None

    def handle_callback(self, cq: dict):
        """Telegram 按鈕。"""
        return self.handle_click(TgClick(cq))

    def handle_click(self, click):
        kind, _, val = click.data.partition(":")
        chat = click.chat
        if kind == "j":
            return self.job_action(click, val)
        if kind == "pg":
            return self.page_turn(click, val)
        if kind == "ap":
            return self.applied_action(click, val)
        if kind == "lo":
            return self.low_action(click, val)
        if kind == "int":
            click.answer()
            which, _, key = val.partition(":")
            pend = db.kv_get(self.conn, "interest_pending", {}) or {}
            items = pend.pop(key, None)
            db.kv_set(self.conn, "interest_pending", pend)
            if not items or which not in ("c", "t"):
                return chat.send("這個按鈕已失效，請重新輸入 /add_interested")
            added = self.add_interests(which, items)
            label = "企業" if which == "c" else "方向"
            click.edit(f"已加入關注{label}：{esc('、'.join(added) or '（都已在清單中）')}")
            if which == "c":
                for c in added:
                    self.suggest_watch(chat, c)
            return None
        if kind == "iw":
            click.answer()
            pend = db.kv_get(self.conn, "watch_suggest", {}) or {}
            entry = pend.pop(val, None)
            db.kv_set(self.conn, "watch_suggest", pend)
            if not entry:
                return chat.send("這個按鈕已失效")
            s = self.s
            if not any(w["ats"] == entry["ats"] and w["slug"].lower() == entry["slug"].lower() for w in s["watch"]):
                s["watch"].append(entry)
                self.save(s)
            click.edit(f"✅ 已加入官網監看：{esc(entry['name'])}（{ATS_LABELS.get(entry['ats'], entry['ats'])}）。"
                       "下次 /check 或排程時檢查。")
            return None
        click.answer()
        if kind == "src" and val in SOURCES:
            s = self.s
            s["sources"][val] = not s["sources"].get(val, True)
            self.save(s)
            click.edit_kb(self.sources_kb())
        return None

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
                    notify.broadcast(f"❌ 抓取程序異常結束（代碼 {rc}），請查看 journalctl -u {config.SERVICE_NAME}")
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
        """Telegram 的一則更新。"""
        if "callback_query" in u:
            cq = u["callback_query"]
            if str((cq.get("message") or {}).get("chat", {}).get("id")) == config.TG_CHAT_ID:
                self.handle_callback(cq)
            return
        msg = u.get("message") or {}
        text = msg.get("text") or ""
        doc = msg.get("document")
        chat_id = str(msg.get("chat", {}).get("id", ""))
        if not chat_id:
            return
        chat = TgChat(chat_id)
        if chat_id == config.TG_CHAT_ID and msg.get("reply_to_message") and self.handle_memo_reply(chat, msg):
            return
        if not (text.startswith("/") or doc):
            return
        if not config.TG_CHAT_ID:
            chat.send(f"你的 chat id 是 <code>{chat_id}</code>\n請填入 .env 的 TG_CHAT_ID 後重啟服務。")
            return
        if chat_id != config.TG_CHAT_ID:
            log.warning("忽略非擁有者的訊息 chat_id=%s", chat_id)
            return
        if doc:
            self.handle_document(chat, doc)
        else:
            self.handle(chat, text)

    def handle_slack(self, rtype: str, payload: dict):
        """Slack 的一個事件：私訊文字當指令（不必加斜線）、按鈕點擊、輸入視窗送出。"""
        if rtype == "events_api":
            ev = payload.get("event") or {}
            if (ev.get("type") != "message" or ev.get("channel_type") != "im"
                    or ev.get("bot_id") or ev.get("subtype")):
                return
            if ev.get("user") != config.SLACK_USER_ID:
                log.warning("忽略非擁有者的 Slack 訊息 user=%s", ev.get("user"))
                return
            text = slack.from_slack(ev.get("text") or "").strip()
            if text:
                self.handle(slack.SlackChat(ev["channel"]), text)
            return
        if rtype != "interactive" or (payload.get("user") or {}).get("id") != config.SLACK_USER_ID:
            return
        if payload.get("type") == "block_actions":
            self.handle_click(slack.SlackClick(payload))
        elif payload.get("type") == "view_submission":
            key, ch, value = slack.prompt_result(payload)
            if key and value.strip() and ch:
                self.save_memo(slack.SlackChat(ch), key, value)

    def poll_telegram(self):
        """背景執行緒：長輪詢 Telegram，把更新放進佇列交給主執行緒。"""
        offset = self.offset
        while True:
            try:
                updates = telegram.call("getUpdates", _timeout=40, timeout=25, offset=offset,
                                        allowed_updates=["message", "callback_query"])
            except Exception as e:  # noqa: BLE001
                log.warning("getUpdates 失敗：%s", e)
                time.sleep(10)
                continue
            for u in updates:
                offset = u["update_id"] + 1
                self.inbox.put(("tg", u))

    def dispatch(self, item: tuple):
        if item[0] == "tg":
            u = item[1]
            self.offset = u["update_id"] + 1
            db.kv_set(self.conn, "tg_offset", self.offset)
            self.process_update(u)
        elif item[0] == "slack":
            self.handle_slack(item[1], item[2])

    def run_forever(self):
        if config.TG_BOT_TOKEN and config.TG_CHAT_ID:
            try:
                telegram.call("setMyCommands", commands=[{"command": c, "description": d} for c, d in COMMANDS])
            except Exception:  # noqa: BLE001
                log.exception("setMyCommands 失敗")
        if config.TG_BOT_TOKEN:
            threading.Thread(target=self.poll_telegram, daemon=True).start()
        if slack.enabled():
            try:
                self.slack_client = slack.start(self.inbox)
            except Exception:  # noqa: BLE001
                log.exception("Slack 連線失敗")
        log.info("bot 啟動")
        ready = bool(config.TG_CHAT_ID) or slack.enabled()
        last_check = 0.0
        while True:
            try:
                item = self.inbox.get(timeout=5)
            except queue.Empty:
                item = None
            if item:
                try:
                    self.dispatch(item)
                except Exception:  # noqa: BLE001
                    log.exception("處理訊息失敗")
            self.reap()
            if ready and time.time() - last_check >= 20:
                last_check = time.time()
                self.check_schedule()



def main():
    logsetup.setup()
    if not (config.TG_BOT_TOKEN or slack.enabled()):
        sys.exit("請在 .env 設定 TG_BOT_TOKEN，或 Slack 的 SLACK_BOT_TOKEN、SLACK_APP_TOKEN、SLACK_USER_ID")
    Bot().run_forever()


if __name__ == "__main__":
    main()
