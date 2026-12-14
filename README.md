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
   - `data/profile.md`：給 Claude 評分用的背景與規則（範本：`deploy/profile.example.md`）。也可以啟動後直接把 `.md` 檔傳給 bot。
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

## TG 指令

| 指令 | 說明 |
|---|---|
| `/kw main add …`、`/kw backup add …`、`/kw list` | 主線／備案線關鍵字。LinkedIn 支援 `AND`、`OR`、引號 |
| `/region add Malaysia`、`/region del Japan` | 主線地區 |
| `/salary main 400萬`、`/salary backup 150萬`、`/salary unknown off` | 年薪門檻（台幣）；沒寫薪資的職缺預設照列 |
| `/level add manager` | 備案線職稱必須包含的職級字 |
| `/exclude add 範例銀行, 外包` | 標題或公司含這些字就排除 |
| `/conflict add 廠商A` | 公司名稱含這些字時標註 ⚠️，不排除 |
| `/score 7` | 只推送幾分以上的職缺 |
| `/watch list`、`/watch add https://jobs.lever.co/公司 [名稱]`、`/watch del 名稱` | 管理監看的官方職缺頁 |
| `/watch filter add tokeniz`、`/watch hours 3` | 官方職缺頁的標題過濾字、檢查間隔 |
| `/add_interested Acme`、`/add_interested 企業 範例銀行`、`/add_interested 方向 tokenized deposits` | 新增關注企業或方向。不指定時 bot 會出按鈕讓你選；企業會自動找 Lever／Greenhouse／Ashby／Workable 職缺頁，找到就出「加入監看」按鈕 |
| `/interested`、`/interested del Acme` | 查看、刪除關注清單。符合的職缺標 💡，評分時酌量加分（最多 +1.5，硬條件不符仍是低分） |
| `/check` | 立即檢查官方職缺頁 |
| `/applied 網址 [備註]`、`/applied list`、`/applied del 網址` | 記錄已投遞的職缺 |
| `/profile`、`/profile set`（換行後貼上內容）、`/profile undo` | 查看、更新、還原評分規則；也可以直接把 `.md` 或 `.txt` 檔傳給 bot。更新後會清除評分快取，還沒推送過的職缺用新規則重新評分 |
| `/history`、`/history custody` | 最近推送過的 20 筆職缺；加關鍵字可以搜尋職稱、公司、地點 |
| `/sources` | 用按鈕開關各來源 |
| `/time 09:00`、`/max 40` | 日報時間、每次最多列幾筆 |
| `/settings`、`/now`、`/now force` | 目前設定、立即產生日報 |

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
   - LinkedIn 只有標題的職缺，分數高或接近門檻的優先打開職缺頁補內文再重評（每次最多 30 筆，遇到 429 就停止）。
   - 仍沒補到內文、分數在門檻下 2 分內的，放進「待補內文」佇列，不算低分：之後每次官網檢查順便補 10 筆，下一次日報用內文重評；7 天內沒補到才照標題分數處理。
   - 低於門檻的職缺記為已讀，不會再出現。
   - 超過單次上限（200 筆）或 API 出錯而沒評到的，留到下次處理。
8. **推送**：依分數排序。超過每次上限的部分留到下次。

## 資料保存

所有資料都在 `data/jobbot.db`。重啟服務、重開機、`git pull` 都不會清除；刪掉資料夾或重新 clone 才會遺失，建議定期備份。

| 紀錄 | 保存期限 |
|---|---|
| 已通知過的職缺、評分結果 | 120 天。官方職缺頁上仍開著的職缺每次檢查都會刷新期限，下架後才開始倒數；用 `/profile` 更新規則時清除評分結果 |
| 推送紀錄（`/history`） | 一年 |
| 官方職缺頁追蹤、已投遞紀錄、設定 | 不刪除 |

## 費用

用預設的 Claude Haiku 5.5，一筆職缺約 2–3K input tokens，一天評幾十筆，每月大約幾十元台幣。第一次檢查官方職缺頁時，會一次評完所有目前開著的職缺（約 300 筆），之後只評新出現的職缺。

## 隱私

- `data/`（profile、初始設定、資料庫）和 `.env` 都在 `.gitignore` 裡，不會進 git。
- 每次評分時，profile 和職缺內容會送到 Anthropic API。

## 已知限制

- **104 和 Cake 沒有公開 API**，用的是網站前端的介面，網站改版時可能失效。摘要最後會用 ⚠️ 標示。
- **LinkedIn 和 Indeed 會阻擋資料中心 IP**，可能出現 429 或 403。單一來源失敗不影響其他來源。Job Alert 信這個管道不受影響。
- **Job Alert 信的格式由 LinkedIn 決定。** 如果解析不到職缺，請把一封原始信件（Gmail 的「顯示原始郵件」）存成 `.eml` 交給開發者調整。
- **官方職缺頁支援 Lever、Greenhouse、Ashby、Workable、Oracle HCM。** Workday 會擋程式讀取（許多銀行都用），SuccessFactors 等其他系統也未支援，這些公司請改用 LinkedIn Job Alert。
- **Oracle HCM 的大公司請先篩地點。** 全球職缺上千筆的公司，請先在它的職缺頁選好國家（例如 Taiwan），再把網址貼給 `/watch add`。網址裡的 `location=` 會一起保存，只抓該地點的職缺。

## 開發

```bash
docker run --rm -v "$PWD":/app -w /app python:3.12-slim \
  sh -c "pip install -q -r requirements.txt && python -m unittest -v tests.test_core"
```
