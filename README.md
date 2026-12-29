# job-alert-bot

個人求職用的職缺通知 bot。從多個來源抓職缺，依條件過濾，用 Claude 依你的評分規則打分，再推送到 Telegram。

- **每日日報**：來源包括 104、Cake、Indeed、LinkedIn（低頻爬取＋Job Alert 通知信）。
- **官方職缺頁監看**：Lever／Greenhouse／Ashby／Workable／Oracle HCM，每隔幾小時檢查一次。有新職缺就即時通知；推過或已投遞的職缺下架時也會通知。
- **兩條求職線**：主線是海外職缺（到班、混合、遠端都收），備案線是台灣到班職缺（有職級和年薪門檻）。
- **標註**：🛂 內文提到提供簽證、⛔ 內文寫明不提供簽證、⚠️ 合作或競品衝突、📮 已投過、💡 關注的企業或方向。

## 運作方式

### 架構：常駐 bot，按需啟動抓取程序

systemd 服務 `job-alert-bot` 只跑一個輕量的 Telegram bot（長輪詢），它一直在線上做三件事：

1. **接收指令。** 只回應 `.env` 裡 `TG_CHAT_ID` 指定的帳號，其他人的訊息一律忽略。
2. **檢查排程。**
3. **啟動抓取。** 需要抓職缺時，另外啟動子程序 `python -m jobbot.run`，由它負責爬取、評分和推送，跑完就結束、釋放記憶體。同一時間只會跑一個（檔案鎖 `data/run.lock`）。

這樣常駐部分只占約 30 MB，1 GB 的機器也跑得動。

### 兩條排程

| 排程 | 頻率 | 內容 |
|---|---|---|
| ① 每日日報 | 每天一次（預設 09:00，`/time` 調整；`/now` 立即執行） | 從 Indeed、LinkedIn（搜尋至少間隔 20 小時＋Job Alert 信）、104、Cake 抓取，經過濾、合併、Claude 評分後，把達門檻的職缺依分數排序推送一則摘要 |
| ② 官方職缺頁監看 | 每隔幾小時（預設 3 小時，`/watch hours` 調整；`/check` 立即執行） | 直接讀 `/watch` 清單中各公司招募系統的官方 API。新職缺評分達門檻就立即推送；推過或已投遞的職缺下架時也通知 |

**日報**的步驟依序是：略過已看過的職缺 → 補 LinkedIn 缺漏的資料 → 分主線／備案線並套用硬條件 → 跨來源合併 → 標註 → Claude 評分 → LinkedIn 只有標題的職缺補內文重評 → 推送。各步驟細節見下方〈處理流程〉。

**官方職缺頁監看**依序是：

1. 用標題過濾字（`/watch filter`）挑出相關職缺。
2. 如果招募系統的列表沒有內文（例如 Oracle HCM），只對相關的新職缺另外讀內文，每家每次最多 40 筆。
3. 評分並推送。
4. 每次順便替「待補內文」佇列裡的 LinkedIn 職缺補 10 筆內文，避開 LinkedIn 搜尋的時段。

訊息最後會用 ⚠️ 列出出錯的來源；日報另外會用 ⏳ 列出還在等內文、待重評的 LinkedIn 職缺筆數。

### 設定與資料

- **設定存放位置：** 所有設定都用 TG 指令即時調整（見〈TG 指令〉），存在 `data/jobbot.db`，下一次執行就生效，不必重啟。
- **評分依據：** `data/profile.md`，可以用 `/profile` 查看或更新。
- **個人資料與隱私：** profile、排除名單、監看清單、關注清單都只在部署機器的 `data/` 裡，不進 git（見〈隱私〉）。

## 資源需求（實測）

| 部分 | 記憶體 |
|---|---|
| bot 常駐程序 | ~31 MB |
| 每日或官網檢查的子程序 | 載入全部套件約 130 MB，執行中尖峰約 200–250 MB，跑完即釋放 |
| 磁碟 | ~300 MB（venv＋SQLite） |

## 部署（Ubuntu 24.04 / OCI）

1. 把資料夾複製到機器上，例如 `~/job-alert-bot`。
2. （可選）把個人檔案放進 `data/`。這個資料夾不在 git 裡；不放也能啟動，之後在 TG 設定即可：
   - `data/profile.md`：給 Claude 評分用的背景與規則（範本：`deploy/profile.example.md`，附填寫說明；完整示範：`deploy/profile.sample.md`）。也可以啟動後直接把 `.md` 檔傳給 bot。
   - `data/seed_settings.json`：第一次啟動時套用的設定（範本：`deploy/seed_settings.example.json`）。只在還沒用 TG 改過任何設定時讀一次。
3. 執行：
   ```bash
   cd ~/job-alert-bot
   bash deploy/install.sh     # 第一次會建立 .env 後停下
   nano .env                  # 填入 TG_BOT_TOKEN、ANTHROPIC_API_KEY、IMAP_USER、IMAP_PASSWORD
   bash deploy/install.sh     # 安裝並啟動服務
   ```
4. 在 Telegram 對 bot 傳 `/start`，它會回覆你的 chat id。填進 `.env` 的 `TG_CHAT_ID`，然後執行 `sudo systemctl restart job-alert-bot`。
5. 傳 `/settings` 確認設定，再傳 `/check` 和 `/now` 各測試一次。

## 先單獨測試各來源

```bash
cd ~/job-alert-bot
.venv/bin/python -m jobbot.run --mode ats --dry-run                # 官方職缺頁
.venv/bin/python -m jobbot.run --source 104 --dry-run
.venv/bin/python -m jobbot.run --source cake --dry-run
.venv/bin/python -m jobbot.run --source indeed --dry-run
.venv/bin/python -m jobbot.run --source linkedin --dry-run
.venv/bin/python -m jobbot.run --source linkedin_email --dry-run   # Job Alert 信
```

`--dry-run` 只把結果印在終端機上，不推送、不記為已通知，但**會**呼叫 Claude 評分（評分結果會快取）。

## Telegram 互動方式

### bot 主動推送的訊息

| 訊息 | 何時 | 內容 |
|---|---|---|
| 📋 職缺日報 | 每天一次（預設 09:00） | 分主線、備案線兩段，依分數由高到低排（同分時新刊登的在前）。超過每次上限的部分隔天再推。沒有符合的職缺也照發，告訴你今天沒有新職缺 |
| 🆕 官方職缺頁新職缺 | 每隔幾小時檢查（預設 3 小時） | 只在有新職缺或下架時才發，沒有變化就不發，不會洗版 |
| 🚫 已下架 | 跟著官方職缺頁檢查 | 只列推過或標記已投遞的職缺 |
| ❌ 抓取程序異常結束 | 子程序崩潰時 | 提醒你去看 `journalctl -u job-alert-bot` |

日報最後有一段狀態列：
```
📊 抓到 N 筆 → 條件過濾後 N 筆 → 評分 7 分以上 N 筆
⏳ N 筆 LinkedIn 職缺只有標題、分數接近門檻，補到內文後重評
⚠️ 出錯的來源和錯誤原因
⏭ 某來源：距上次抓取未滿 N 小時，略過（/now force 可強制）
```
官方職缺頁的通知只在最後附上讀取失敗的公司（⚠️）。

每筆職缺的卡片格式：
```
1. 職稱　⭐8.5          ← 編號對應訊息下方的按鈕
🏢 公司 · 📍 地點 · 遠端／混合／到班
💰 薪資（沒寫就標示未提供）
💬 Claude 的評分理由
🛂／⛔ 內文提到的簽證文字（有才顯示）
💡 關注：符合的關注企業或方向
⚠️ 合作／競品衝突：廠商名
📮 已投過，請直接聯絡招募，不要重投
🔗 官網 | LinkedIn | Indeed   ← 跨來源合併時並排
```
連結預覽是關閉的。訊息超過 Telegram 4096 字上限時，會在職缺之間自動拆成多則。

### 下指令

- **指令選單**：在輸入框打 `/` 就會跳出指令選單和中文說明。bot 每次啟動都會重新註冊這份選單。
- **設定立即生效**：設定類指令的修改馬上存進資料庫，下一次執行就套用，不必重啟。
- **`/now` 和 `/check`**：bot 會先回「🔎 開始…」，結果完成後另外推送（日報約 3–10 分鐘）。如果已有抓取程序在跑，會回覆「執行中，請稍後再試」，同一時間只跑一個。
- **打錯指令**：bot 會提示你用 `/help`。
- **一次貼多行指令**：每一行都以 `/` 開頭時，bot 會逐行執行（最多 20 行），每行各回一次。`/profile set` 例外，因為它本來就要多行。某一行執行出錯時，bot 會回報是第幾行，其他行照常執行。
- **有一行不像指令時**：例如漏了斜線，整則訊息會當成第一行的指令。清單型設定（`/kw`、`/region`、`/exclude` 等）會把每一行當成一項加進去，加錯了用 `del` 移除。`/label`、`/applied`、`/salary`、`/now`、`/watch add` 只接受一行，參數有換行時不執行，並提醒你檢查後面幾行。

### 按鈕與檔案

| 情境 | 互動方式 |
|---|---|
| `/sources` | 每個來源一顆 ✅／⬜ 按鈕，點一下切換開關 |
| `/add_interested 名稱`（沒指定是企業還是方向） | 出現「🏢 企業」「🧭 方向」按鈕讓你選 |
| 加入關注企業 | 自動找這家公司的 Lever／Greenhouse／Ashby／Workable 職缺頁。找到時出現「➕ 加入監看」按鈕 |
| 日報、官方職缺頁通知 | 每則訊息下方有這則裡的職缺編號。點編號展開這筆的操作（點的時候會跳出「職稱 — 公司」確認），操作完自動收起，編號旁留下標記（例如 `1✅`）。不會另外發新訊息 |
| 　✅ 已投遞 | 記進 `/applied`（備註自動填「公司｜職稱」）；之後同一職缺再出現標「已投過」，下架也會通知。再點一次取消 |
| 　🙈 不要 | 只做標記，留給之後的統計使用。再點一次取消 |
| 　💡 關注公司 | 加進關注企業，並自動找官網職缺頁（同 `/add_interested`） |
| 　🚫 排除公司 | 公司名加進排除字，之後不再推送；`/exclude del 公司` 可還原。排除字也會比對職稱，公司名太常見時要留意 |
| 傳 `.md`／`.txt` 檔給 bot | 取代評分用的 profile（須為 UTF-8）。會清除評分快取，還沒推過的職缺用新規則重評；`/profile undo` 可還原 |

### 安全性

- bot 只回應 `.env` 裡 `TG_CHAT_ID` 指定的帳號。其他人傳的訊息、按的按鈕一律忽略。
- 還沒設定 `TG_CHAT_ID` 時，bot 唯一會做的事是回覆對方的 chat id，方便你填進 `.env`。

## TG 指令

| 指令 | 說明 |
|---|---|
| `/kw main add …`、`/kw main del …`、`/kw backup add …`、`/kw list` | 主線／備案線關鍵字。LinkedIn 支援 `AND`、`OR`、引號 |
| `/region add Malaysia`、`/region del Japan`、`/region list` | 主線地區 |
| `/salary main 400萬`、`/salary backup 150萬`、`/salary unknown off` | 年薪門檻（台幣）；沒寫薪資的職缺預設照列 |
| `/level add manager`、`/level del vp` | 備案線職稱必須包含的職級字 |
| `/exclude add 範例銀行, 外包`、`/exclude del 外包` | 標題或公司含這些字就排除 |
| `/conflict add 廠商A`、`/conflict del 廠商A` | 公司名稱含這些字時標註 ⚠️，不排除 |
| `/score 7` | 只推送幾分以上的職缺 |
| `/label main 🎯 主線・海外支付`、`/label backup 🏠 台灣` | 推送訊息裡兩條線的標題 |
| `/watch list`、`/watch add https://jobs.lever.co/公司 [名稱]`、`/watch del 名稱` | 管理監看的官方職缺頁 |
| `/watch filter add tokeniz`、`/watch filter del tokeniz`、`/watch hours 3` | 官方職缺頁的標題過濾字、檢查間隔 |
| `/add_interested Acme`、`/add_interested 企業 範例銀行`、`/add_interested 方向 tokenized deposits` | 新增關注企業或方向。不指定時 bot 會出按鈕讓你選；企業會自動找 Lever／Greenhouse／Ashby／Workable 職缺頁，找到就出「加入監看」按鈕 |
| `/interested`、`/interested del Acme` | 查看、刪除關注清單。符合的職缺標 💡，評分時酌量加分（最多 +1.5，硬條件不符仍是低分） |
| `/check` | 立即檢查官方職缺頁 |
| `/applied 網址 [備註]`、`/applied del 網址` | 記錄或刪除已投遞的職缺（日報的「✅ 已投遞」按鈕也會記進來） |
| `/applied`、`/applied all` | 投遞進度：預設只列進行中（📨 已投遞、🗣️ 面試中、🎉 Offer），`all` 含已結束（❌ 未錄取、🚪 放棄）。點編號展開：改狀態、📝 加備註（回覆 bot 的訊息輸入，自動加日期）、🗑 刪除（需再按一次確認） |
| `/profile`、`/profile set`（換行後貼上內容）、`/profile undo` | 查看、更新、還原評分規則；也可以直接把 `.md` 或 `.txt` 檔傳給 bot。更新後會清除評分快取，還沒推送過的職缺用新規則重新評分 |
| `/history`、`/history custody`（`/search` 同） | 推送紀錄，每頁 8 筆、按鈕翻頁；加關鍵字搜尋職稱、公司、地點和內文。結果附編號按鈕，可直接標已投遞、排除等 |
| `/top`、`/top 7.5` | 推送過的職缺依分數高到低排列，只列 7.5 分以上（不帶數字用目前的評分門檻）；一樣分頁、附編號按鈕 |
| `/low`、`/low custody` | 分數低於門檻、沒推送的職缺，含評分理由；加關鍵字搜尋。點編號可 📤 手動推送（移進推送紀錄並發一張帶按鈕的卡片）；LinkedIn 職缺可 🔄 補內文重評（背景執行，完成後通知，達門檻時附推送按鈕） |
| `/stats`、`/stats 90` | 統計（預設近 30 天，可指定 1–365 天）：推送數、來源、分數分布、按鈕標記、推送最多的公司、每週推送長條圖、投遞結果 |
| `/export`、`/export history｜low｜applied` | 匯出 CSV：推送紀錄（含內文）、低分沒推送、投遞進度。UTF-8 BOM，Excel 直接開不亂碼；沒資料的略過 |
| `/queue` | 待補佇列：LinkedIn 只有標題、等補內文或重評的職缺，含分數、已等幾天、缺內文或待重評 |
| `/sources` | 用按鈕開關各來源 |
| `/time 09:00`、`/max 40` | 日報時間、每次最多列幾筆 |
| `/settings`、`/now`、`/now force` | 目前設定、立即產生日報 |
| `/help`、`/help_all` | 精簡版說明（約 30 行，一個畫面多一點）、完整指令說明 |

清單型設定（`/kw`、`/region`、`/level`、`/exclude`、`/conflict`、`/watch filter`）都支援 `add`、`del`、`list`、`clear`；多個項目用逗號分隔，刪除不分大小寫。

## 處理流程

1. **抓取**：
   - 主線：主線關鍵字 × 每個主線地區，再加上台灣的遠端職缺。
   - 備案線：備案線關鍵字 × 台灣，來源是 104、Cake、Indeed、LinkedIn。
   - Job Alert 信和官方職缺頁依地點分線：在台灣且不是遠端的歸備案線，其他歸主線。
2. **已通知過的略過**：用職缺 id 和「公司＋職稱」判斷。
3. **補資料**：Job Alert 信只有職缺 id，會先打開 LinkedIn 公開職缺頁補齊職稱、公司、地點。
4. **條件過濾**：排除字；備案線的職級字；年薪門檻（沒寫薪資的照列）；刊登超過 7 天的略過（官方職缺頁不受此限）。
5. **合併**：跨平台的同一職缺先合併成一筆，連結並排（公司名的 Global、Group 等字尾與前綴差異會視為同一家）；同一職位開在多個地點的也會合併。LinkedIn 那筆沒有內文時，會借用其他來源的內文。
6. **標註**：簽證、合作衝突、已投過。
7. **Claude 評分**：
   - 依 `data/profile.md` 打分，每 8 筆送一次 API，profile 開啟 prompt caching，結果會快取，同一職缺不重評；先前只依標題評分、後來補到內文的會重評。
   - LinkedIn 只有標題的職缺，分數高或接近門檻的優先打開職缺頁補內文再重評（每次最多 30 筆）。LinkedIn 的 429 是逐筆、機率性的：遇到時等 30 秒重試一次，仍被擋就跳過那筆、繼續下一筆；連續 3 筆都被擋或累計等待超過 5 分鐘才停止。LinkedIn 搜尋的每個查詢也一樣會重試一次。
   - 仍沒補到內文、分數在門檻下 2 分內的，放進「待補」佇列，不算低分：之後每次官網檢查順便補 10 筆，下一次日報用內文重評。佇列裡的職缺不再套用刊登天數的限制（第一次抓到時已檢查過），也不做跨來源去重（同公司同職稱的另一筆已讀，不代表這筆已有結果）。
   - 低於門檻的職缺記為已讀，不會再出現。
   - 超過單次上限（200 筆）或 API 出錯而沒評到的，也放進「待補」佇列，下一次日報重評。
   - 佇列裡的職缺這次若沒有任何結果（沒推送、沒判低分、沒重新進佇列，也不是被條件濾掉），原樣留在佇列，加入時間不變。
   - 在佇列裡超過 7 天仍沒補到內文或評不到分（或佇列超過 80 筆）的，不會靜默丟掉：日報最後列在「👀 只有標題、可能相關」，附連結請你自己點開確認，之後標為已讀。
8. **推送**：依分數排序。超過每次上限的部分留到下次。

## 資料保存

所有資料都在 `data/jobbot.db`。重啟服務、重開機、`git pull` 都不會清除；刪掉資料夾或重新 clone 才會遺失，建議定期備份。

| 紀錄 | 保存期限 |
|---|---|
| 已通知過的職缺、評分結果 | 120 天。官方職缺頁上仍開著的職缺每次檢查都會刷新期限，下架後才開始倒數；用 `/profile` 更新規則時清除評分結果 |
| 推送紀錄（`/history`）、低分沒推送的職缺（`/low`） | 一年 |
| 官方職缺頁追蹤、已投遞紀錄、設定 | 不刪除 |

## 費用

用預設的 Claude Haiku 5.5，一筆職缺約 2–3K input tokens，一天評幾十筆，每月大約幾十元台幣。第一次檢查官方職缺頁時，會一次評完所有目前開著的職缺（約 300 筆），之後只評新出現的職缺。

## 部署給另一個人

這個 bot 是單人使用的設計：一份部署只服務一個 Telegram 帳號、一份評分規則。給另一個人用，就是**另外部署一份**，資料完全分開。

**對方要準備：**

| 項目 | 說明 |
|---|---|
| Telegram bot | 用 @BotFather 另建一個，token 填進新那份的 `.env` |
| `data/profile.md` | 照 `deploy/profile.example.md` 填寫；參考 `deploy/profile.sample.md` 的示範 |
| `data/seed_settings.json` | 選填，照 `deploy/seed_settings.example.json` 修改。關鍵字、地區、監看清單之後都能在 TG 設定 |
| Anthropic API key | 可以共用，但費用會算在 key 的擁有者帳上 |
| Gmail IMAP | 選填，要收 LinkedIn Job Alert 信才需要，用對方自己的信箱 |

**同一台機器跑第二份：**

```bash
git clone https://github.com/<owner>/<repo>.git ~/job-alert-bot-alice
cd ~/job-alert-bot-alice
bash deploy/install.sh alice     # 第一次建立 .env 後停下
nano .env                        # 填對方的 TG_BOT_TOKEN 等
# 放入 data/profile.md、data/seed_settings.json（選填）
bash deploy/install.sh alice     # 服務名稱為 job-alert-bot-alice
```

- 不加名稱時，服務名稱是 `job-alert-bot`。如果要裝的資料夾跟這個名稱已經在用的不同，腳本會停下來，不會蓋掉原本的服務。
- 每份常駐約 30 MB；抓取子程序尖峰約 200–250 MB。1 GB 的機器上，請用 `/time` 把各份的日報時間錯開至少 30 分鐘。官網監看的排程偶爾仍可能撞在一起，要完全隔離就開另一台 VM。

**適用範圍：** 兩條線依職缺地點自動分流（地點在台灣且不是遠端 → 備案線，其他 → 主線），所以適合「人在台灣、同時看海外和台灣機會」的人，領域不限。只想看一條線的話，在 profile 裡把另一條寫成「不考慮，一律給 2 分以下」，並把那條線的關鍵字留空、少抓用不到的職缺（Job Alert 信和官網職缺仍會依地點分到那條線，由評分擋掉）。

## 隱私

- `data/`（profile、初始設定、資料庫）和 `.env` 都在 `.gitignore` 裡，不會進 git。
- 每次評分時，profile 和職缺內容會送到 Anthropic API。

## Slack（選用）

Slack 與 Telegram 可以並用，也可以只用其中一個。兩邊共用同一個資料庫與設定：日報、官方職缺頁通知、異常提醒會同時送到兩邊；在任一邊下指令或按按鈕，效果都一樣。

### 運作方式

- **連線方式：Socket Mode。** bot 主動連出一條 WebSocket 到 Slack，不需要公開網址、HTTPS 憑證或開防火牆，跟 Telegram 的長輪詢一樣適合放在 OCI 上。
- **下指令：私訊 App，不加斜線。** 例如 `kw main add custody`、`history custody`、`applied`。Slack 的輸入框會把 `/` 開頭當成 Slack 自己的指令，所以說明文字裡的指令在 Slack 會顯示成 `kw` 這樣的格式。
- **按鈕：** 日報職缺按鈕、翻頁、投遞進度、`/low` 救回都和 Telegram 相同。Slack 沒有點擊提示，操作結果改用「只有你看得到」的暫時訊息顯示；單純展開某筆時不另外提示。
- **加備註：** 投遞進度的「📝 加備註」在 Slack 會跳出輸入視窗，不用回覆訊息。
- **與 Telegram 的差異：** 更新評分規則請用 `profile set` 換行後貼上內容；傳 `.md` 檔更新只支援 Telegram。`/sources` 等其他功能相同。

### 1. 準備 workspace

建議另外開一個**個人的免費 workspace**，不要裝在公司的 workspace：管理員看得到安裝的 App 和相關紀錄，有些公司裝 App 也要先經核准。免費方案只保留 90 天的訊息，職缺資料都在資料庫裡，不受影響。

### 2. 建立 App

1. 到 <https://api.slack.com/apps> →「Create New App」→「From a manifest」，選擇你的 workspace。
2. 貼上以下 manifest（YAML）。名稱可以自己改：

```yaml
display_information:
  name: Job Alert
features:
  app_home:
    home_tab_enabled: false
    messages_tab_enabled: true
    messages_tab_read_only_enabled: false
  bot_user:
    display_name: job-alert
    always_online: false
oauth_config:
  scopes:
    bot:
      - chat:write
      - im:history
      - im:read
      - files:write
      - im:write
settings:
  event_subscriptions:
    bot_events:
      - message.im
  interactivity:
    is_enabled: true
  org_deploy_enabled: false
  socket_mode_enabled: true
  token_rotation_enabled: false
```

權限用途：`chat:write` 推送訊息；`im:history`、`im:read` 和 `message.im` 事件讀取你私訊給 App 的指令；`im:write` 開啟與你的私訊頻道（主動推送日報用）；`files:write` 上傳匯出的 CSV；`interactivity` 接收按鈕點擊與輸入視窗。

已經用舊版 manifest 建好 App 的話：到 App 設定頁「OAuth & Permissions」→「Bot Token Scopes」加上 `im:write`，再到「Install App」按「Reinstall to Workspace」。

### 3. 取得兩個 token

1. **App-Level Token（`xapp-` 開頭）**：App 設定頁「Basic Information」→「App-Level Tokens」→「Generate Token and Scopes」，名稱隨意，scope 選 `connections:write`。Socket Mode 連線用。
2. **Bot Token（`xoxb-` 開頭）**：「Install App」→「Install to Workspace」→ 允許後，複製「Bot User OAuth Token」。

### 4. 取得自己的 member ID

在 Slack 點自己的頭像 →「Profile」→「⋮」→「Copy member ID」（`U` 開頭）。bot 只回應這個帳號，作用跟 `TG_CHAT_ID` 一樣。

### 5. 填入 `.env`

```bash
SLACK_BOT_TOKEN=xoxb-...
SLACK_APP_TOKEN=xapp-...
SLACK_USER_ID=U...
```

token 只放在伺服器的 `.env`，不要貼到聊天、issue 或 commit 裡。三項都設定才會啟用 Slack；沒設定時只用 Telegram。也可以只設定 Slack、不設定 `TG_BOT_TOKEN`。

Slack 需要額外的套件 `slack_sdk`。從舊版更新的部署要重新安裝一次套件：

```bash
cd ~/job-alert-bot && git pull && .venv/bin/pip install -q -r requirements.txt && sudo systemctl restart job-alert-bot
```

### 6. 開始使用

重啟服務後，`journalctl -u job-alert-bot` 會看到「Slack Socket Mode 已連線」。在 Slack 左側「Apps」找到 Job Alert，打開「Messages」分頁，傳 `help` 確認有回應。指令不用加斜線；一次貼多行時，每一行開頭都是指令（例如 `region add Fiji`）就會逐行執行，`profile set` 除外。token 外洩時，到 App 設定頁重新產生（Bot Token 用「Install App」→「Reinstall」，App-Level Token 刪掉重建），再更新 `.env` 並重啟服務。

## 已知限制

- **104 和 Cake 沒有公開 API**，用的是網站前端的介面，網站改版時可能失效。摘要最後會用 ⚠️ 標示。
- **LinkedIn 和 Indeed 會阻擋資料中心 IP**，可能出現 429 或 403。單一來源失敗不影響其他來源。Job Alert 信這個管道不受影響。
- **Job Alert 信的格式由 LinkedIn 決定。** 如果解析不到職缺，請把一封原始信件（Gmail 的「顯示原始郵件」）存成 `.eml` 交給開發者調整。
- **官方職缺頁支援 Lever、Greenhouse、Ashby、Workable、Oracle HCM。** Workday 會擋程式讀取（許多銀行都用），SuccessFactors 等其他系統也未支援，這些公司請改用 LinkedIn Job Alert。
- **Oracle HCM 的大公司請先篩地點。** 全球職缺上千筆的公司，請先在它的職缺頁選好國家（例如 Taiwan），再把網址貼給 `/watch add`。網址裡的 `location=` 會一起保存，只抓該地點的職缺。

## 版本

`main` 只有一條線，持續更新的就是通用版。個人化內容放在 `data/` 和資料庫的設定裡，不放在程式碼中，所以不需要為每個使用者分 branch。tag 只是某個時間點的快照，要回到舊版時用 `git checkout <tag>`。

| tag | 內容 |
|---|---|
| `personal-v1` | 通用化之前的最後版本。兩條線的標題、評分說明和預設值都寫死成原使用者的設定。 |
| `generic-v1` | 通用化：附 profile 範本與範例、新增 `/label` 自訂兩條線的標題、預設值改為中性、可用不同名稱在同一台機器部署多個實例。 |
| `generic-v2` | LinkedIn 遇到 429 時等待後重試，不再一次就放棄；搜尋仍被擋的查詢彙整成一行警告（被擋幾個、哪些地區、是否略過其餘查詢），不會被截斷。等補內文的職缺不會再被年齡篩選或過期悄悄丟掉；沒評到分的職缺也會排進待補。超過 7 天仍沒內文，或待補佇列已滿（80 筆）時，改列在摘要的「👀 只有標題、可能相關」區塊。 |
| `generic-v3` | 待補佇列裡的職缺不再因跨來源去重或這一輪沒有結果而悄悄消失：照常補內文、重評，到期列進 👀。`/help` 改成約 30 行的精簡版，新增 `/help_all` 完整版；清單型設定的 `del`／`list` 用法補進說明。日報職缺加編號與按鈕（✅ 已投遞、🙈 不要、💡 關注公司、🚫 排除公司）。查詢分頁：`/history` 可搜內文，新增 `/low`（低分沒推送）、`/queue`（待補佇列）。`/applied` 改成投遞進度追蹤（狀態、備註）。新增 `/stats` 統計與 `/export` CSV 匯出。`/low` 可手動推送或補內文重評低分職缺。 |
| `generic-v4-slack` | Slack 整合（Socket Mode）：私訊下指令、按鈕、輸入視窗加備註、CSV 上傳；推送同時送到 Telegram 與 Slack。新增相依套件 `slack_sdk`。 |
| `generic-v5` | 新增 `/top` 依分數排列推送過的職缺。日誌和錯誤訊息遮掉 token、金鑰等機密（Telegram 連線失敗時網址會帶出 bot token）。一則訊息貼多行指令會逐行執行（Telegram 每行以 `/` 開頭，Slack 每行開頭是指令即可），某一行出錯不影響其他行；`/label`、`/applied`、`/salary`、`/now`、`/watch add` 參數有換行時不執行並提醒。`.gitignore` 排除 `.env` 備份檔。 |

## 開發

```bash
docker run --rm -v "$PWD":/app -w /app python:3.12-slim \
  sh -c "pip install -q -r requirements.txt && python -m unittest -v tests.test_core"
```
