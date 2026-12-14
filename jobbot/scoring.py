"""用 Claude 依 data/profile.md 的評分規則幫職缺打分（0–10）。

- 需要 ANTHROPIC_API_KEY 與 data/profile.md；缺任一項就跳過評分（職缺照常列出，標「未評分」）
- 結果快取在 SQLite，同一職缺不重複評分
- 每次 API 呼叫評 SCORE_BATCH 筆；profile 放在 system 並開啟 prompt caching
"""
from __future__ import annotations

import json
import logging
import os

from . import config, db
from .models import Job

log = logging.getLogger(__name__)

INSTRUCTIONS = """你是一位求職顧問，負責替下方 <profile> 描述的求職者初篩職缺。
依 profile 中的定位、適合度排序、快速判斷規則、扣分項與硬條件，替每個職缺打 0–10 分（可到小數點後一位）。
- 職缺的 line 欄位：main = 主線（台灣以外或遠端的職缺），backup = 備案線（台灣、非遠端的職缺）。依 profile 中該線的標準評分。
- 硬條件明顯不符時直接給 3 分以下。
- 只有職稱與公司、沒有內文時，依已知資訊保守評分，reason 開頭寫「僅依標題」。
- reason 用繁體中文，40 字以內，寫出最關鍵的符合點或扣分點，不要重複職稱。
- 每個輸入的 id 都必須回傳一筆結果。
- 若有 <interests>，那是求職者特別關注的企業與方向：符合者可酌量加分（最多 +1.5），但硬條件不符時仍照規則給低分。"""

SCHEMA = {
    "type": "object",
    "properties": {
        "results": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "score": {"type": "number"},
                    "reason": {"type": "string"},
                },
                "required": ["id", "score", "reason"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["results"],
    "additionalProperties": False,
}


def enabled() -> bool:
    return bool(os.environ.get("ANTHROPIC_API_KEY")) and config.PROFILE_PATH.exists()


def _payload(j: Job) -> dict:
    return {
        "id": j.uid,
        "line": j.line,
        "title": j.title,
        "company": j.company,
        "location": j.location,
        "workplace": j.remote,
        "salary_twd_month": [round(x) for x in (j.month_twd_min, j.month_twd_max) if x] or None,
        "description": j.description[:4000] or None,
    }


def _system(interests: dict | None = None) -> list[dict]:
    profile = config.PROFILE_PATH.read_text(encoding="utf-8")
    text = f"{INSTRUCTIONS}\n\n<profile>\n{profile}\n</profile>"
    interests = interests or {}
    if interests.get("companies") or interests.get("topics"):
        text += ("\n\n<interests>\n"
                 f"企業：{'、'.join(interests.get('companies', [])) or '（無）'}\n"
                 f"方向：{'、'.join(interests.get('topics', [])) or '（無）'}\n</interests>")
    return [{
        "type": "text",
        "text": text,
        "cache_control": {"type": "ephemeral"},
    }]


def score_jobs(jobs: list[Job], conn) -> tuple[int, str]:
    """就地填入 score / reason / basis。回傳 (新評分筆數, 錯誤訊息)。"""
    if not enabled():
        return 0, ""
    import anthropic  # 延遲載入，常駐 bot 不需要

    todo = []
    for j in jobs:
        cached = db.get_score(conn, j.uid)
        if cached and not (cached[2] == "標題" and j.description):  # 先前僅依標題、現在有內文 → 重評
            j.score, j.reason, j.basis = cached
        else:
            todo.append(j)
    todo = todo[: config.SCORE_MAX_PER_RUN]
    if not todo:
        return 0, ""

    client = anthropic.Anthropic()
    system = _system(db.load_settings(conn).get("interests"))
    done, err = 0, ""
    for i in range(0, len(todo), config.SCORE_BATCH):
        batch = todo[i: i + config.SCORE_BATCH]
        by_id = {j.uid: j for j in batch}
        try:
            resp = client.messages.create(
                model=config.CLAUDE_MODEL,
                max_tokens=16000,
                system=system,
                output_config={"effort": "medium", "format": {"type": "json_schema", "schema": SCHEMA}},
                messages=[{"role": "user", "content": json.dumps(
                    {"jobs": [_payload(j) for j in batch]}, ensure_ascii=False)}],
            )
        except anthropic.AuthenticationError:
            return done, "Claude API 金鑰無效"
        except anthropic.RateLimitError:
            err = "Claude API 達到速率上限，部分職缺未評分"
            break
        except anthropic.APIStatusError as e:
            err = f"Claude API 錯誤 {e.status_code}"
            break
        except anthropic.APIConnectionError:
            err = "無法連線 Claude API"
            break
        if resp.stop_reason == "refusal":
            log.warning("評分被拒絕：%s", [j.title for j in batch])
            continue
        text = next((b.text for b in resp.content if b.type == "text"), "")
        try:
            results = json.loads(text)["results"]
        except (json.JSONDecodeError, KeyError, TypeError):
            log.warning("評分回傳格式錯誤（stop_reason=%s）", resp.stop_reason)
            continue
        for r in results:
            j = by_id.get(r.get("id"))
            if not j:
                continue
            j.score = max(0.0, min(10.0, float(r["score"])))
            j.reason = str(r.get("reason", ""))[:120]
            j.basis = "內文" if j.description else "標題"
            db.put_score(conn, j.uid, j.score, j.reason, j.basis)
            done += 1
        log.info("評分批次 %d 筆；cache read=%s", len(batch),
                 getattr(resp.usage, "cache_read_input_tokens", None))
    return done, err
