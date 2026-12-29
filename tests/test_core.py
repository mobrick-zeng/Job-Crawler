import json
import os
import time
import tempfile
import unittest
from datetime import date
from email.message import EmailMessage
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

_TMP = Path(tempfile.mkdtemp())
os.environ["DB_PATH"] = str(_TMP / "t.db")
os.environ["SEED_PATH"] = str(_TMP / "none.json")
os.environ["PROFILE_PATH"] = str(_TMP / "profile.md")
os.environ["TG_CHAT_ID"] = "42"
os.environ["TG_BOT_TOKEN"] = "x"
os.environ.pop("ANTHROPIC_API_KEY", None)

from jobbot import config, db, process, salary, scoring, summary  # noqa: E402
from jobbot.chat import TgChat  # noqa: E402
from jobbot.models import Job  # noqa: E402
from jobbot.sources import ats, cake, linkedin_detail, linkedin_email, s104  # noqa: E402

RATES = {"TWD": 1.0, "USD": 32.0, "SGD": 24.0}


def settings(**kw):
    s = json.loads(json.dumps(config.DEFAULT_SETTINGS))
    s["main"]["keywords"] = ["digital assets"]
    s["backup"]["keywords"] = ["資深產品經理"]
    for k, v in kw.items():
        if isinstance(v, dict):
            s[k].update(v)
        else:
            s[k] = v
    return s


def job(**kw):
    base = dict(source="104", source_id="1", title="資深產品經理", company="好公司股份有限公司",
                url="https://x/1", remote="onsite", line="backup")
    base.update(kw)
    return Job(**base)


class SalaryTest(unittest.TestCase):
    def test_usd_yearly_to_twd_month(self):
        j = job(salary_min=120000, salary_max=150000, salary_currency="USD", salary_interval="yearly")
        salary.normalize(j, RATES)
        self.assertAlmostEqual(j.month_twd_min, 320000)
        self.assertIn("原 USD", salary.describe(j))
        self.assertIn("年 384萬", salary.describe(j))

    def test_notes(self):
        self.assertEqual(salary.describe(job(salary_note="面議")), "薪資面議")
        self.assertIn("未換算", salary.describe(job(salary_note="$200K - $250K")))


class FilterTest(unittest.TestCase):
    def test_backup_level(self):
        s = settings()
        self.assertTrue(process.passes(job(title="資深產品經理"), s)[0])
        self.assertTrue(process.passes(job(title="Senior Product Manager"), s)[0])
        self.assertEqual(process.passes(job(title="產品經理"), s), (False, "職級"))
        self.assertFalse(process.passes(job(title="Seniority Analyst"), s)[0])  # 整字比對

    def test_salary_year_floor(self):
        s = settings()  # 備案線 150 萬
        low = job(salary_min=80000, salary_max=100000, salary_interval="monthly")
        ok = job(salary_min=100000, salary_max=140000, salary_interval="monthly")
        unk = job()
        for j in (low, ok, unk):
            salary.normalize(j, RATES)
        self.assertEqual(process.passes(low, s), (False, "薪資"))
        self.assertTrue(process.passes(ok, s)[0])
        self.assertTrue(process.passes(unk, s)[0])
        s["include_unknown_salary"] = False
        self.assertFalse(process.passes(unk, s)[0])

    def test_main_has_no_level_filter_and_exclude(self):
        s = settings(exclude=["範例銀行", "Acme Bank"])
        self.assertTrue(process.passes(job(line="main", title="Product Manager, Digital Assets"), s)[0])
        self.assertFalse(process.passes(job(company="範例銀行股份有限公司"), s)[0])
        self.assertFalse(process.passes(job(line="main", title="PM", company="Acme Bank Taiwan"), s)[0])

    def test_age(self):
        old = job(posted=date(2026, 1, 1))
        self.assertEqual(process.passes(old, settings(), today=date(2026, 12, 14)), (False, "過舊"))
        old_ats = job(source="ats", line="main", posted=date(2026, 1, 1))
        self.assertTrue(process.passes(old_ats, settings(), today=date(2026, 12, 14))[0])

    def test_classify(self):
        a = job(line="", location="Taipei City, Taiwan", remote="onsite")
        b = job(line="", location="Singapore")
        c = job(line="", location="Taiwan", remote="full")
        for j in (a, b, c):
            process.classify(j)
        self.assertEqual((a.line, b.line, c.line), ("backup", "main", "main"))


class TagTest(unittest.TestCase):
    def test_visa_and_conflicts_and_applied(self):
        s = settings(conflicts=["BitGo", "TRM"])
        pos = job(line="main", company="BitGo Inc.",
                  description="We offer visa sponsorship and relocation support for the right candidate.")
        neg = job(line="main", company="Strumpet",  # 不應誤判為 TRM
                  description="Candidates must have the right to work in Singapore. We are unable to sponsor visas.")
        applied = process.applied_index([("https://x/1", "", "", 1765700000)])
        process.tag(pos, s, applied)
        process.tag(neg, s, {})
        self.assertTrue(pos.visa.startswith("+"))
        self.assertTrue(neg.visa.startswith("-"))
        self.assertEqual(pos.conflicts, ["BitGo"])
        self.assertEqual(neg.conflicts, [])
        self.assertTrue(pos.applied)

    def test_norm_url_linkedin(self):
        self.assertEqual(process.norm_url("https://www.linkedin.com/jobs/view/senior-pm-at-x-4012345678/?trk=a"),
                         "linkedin:4012345678")
        self.assertEqual(process.norm_url("https://www.linkedin.com/comm/jobs/view/4012345678"), "linkedin:4012345678")


class MergeTest(unittest.TestCase):
    def test_cross_source_merge(self):
        a = job(source="linkedin", source_id="L1", company="Good Company Inc.", title="Senior Product Manager")
        b = job(source="104", source_id="9", company="Good Company", title="Senior Product Manager (Taipei)",
                salary_min=120000, salary_interval="monthly")
        c = job(source="cake", source_id="c", company="Other", title="Senior Product Manager")
        a.score, a.reason = 8.5, "對口"
        for j in (a, b, c):
            salary.normalize(j, RATES)
        out = process.merge([a, b, c])
        self.assertEqual(len(out), 2)
        kept = [j for j in out if j.company.startswith("Good")][0]
        self.assertEqual(kept.source, "104")
        self.assertEqual(kept.also[0][0], "linkedin")
        self.assertEqual(kept.score, 8.5)  # 取較高分
        self.assertIn("linkedin:L1", kept.dup_keys)

    def test_company_suffix_and_description_borrow(self):
        a = job(source="linkedin", source_id="L9", company="Bullish", location="Hong Kong SAR",
                title="Director, Product Management, Custody as a Service", line="main")
        b = job(source="indeed", source_id="i9", company="BULLISH GLOBAL", location="Hong Kong",
                title="Director, Product Management, Custody as a Service", line="main", description="API, SLA")
        [m] = process.merge([a, b])
        self.assertEqual(m.source, "linkedin")
        self.assertEqual(m.description, "API, SLA")
        self.assertEqual(m.also[0][0], "indeed")
        self.assertFalse(process._similar(job(company="Bull"), job(company="Bullish")))  # 太短不比前綴

    def test_same_role_multiple_locations(self):
        a = job(source="ats", source_id="a", company="CertiK", title="Solutions Consultant", location="Dubai")
        b = job(source="ats", source_id="b", company="CertiK", title="Solutions Consultant", location="Singapore")
        [m] = process.merge([a, b])
        self.assertEqual(m.location, "Dubai / Singapore")
        self.assertIn("ats:b", m.dup_keys)


class SummaryTest(unittest.TestCase):
    def test_sections_split_escape(self):
        jobs = [job(source_id=str(i), title=f"<Senior> {i} " + "x" * 80, line="main" if i % 2 else "backup",
                    score=7 + (i % 3)) for i in range(120)]
        msgs = summary.build(jobs, settings(max_items=120), {"linkedin": "429"}, [],
                             {"raw": 300, "passed": 150, "kept": 120}, date(2026, 12, 14))
        self.assertGreater(len(msgs), 1)
        self.assertTrue(all(len(m) <= 4096 for m in msgs))
        self.assertIn("&lt;Senior&gt;", msgs[0])
        self.assertIn("主線", msgs[0])
        self.assertIn("LinkedIn：429", msgs[-1])
        self.assertIn("抓到 300 筆", msgs[-1])

    def test_ats_message(self):
        msgs = summary.build_ats([job(line="main", source="ats", score=8)], [("CertiK", "Lead PM", "https://u")], [])
        self.assertIn("官方職缺頁新職缺", msgs[0])
        self.assertIn("已下架", msgs[0])
        self.assertEqual(summary.build_ats([], [], ["x"]), [])


class ParserTest(unittest.TestCase):
    def test_104_item(self):
        item = {"jobNo": "abc", "jobName": "資深產品經理", "custName": "某公司",
                "link": {"job": "https://www.104.com.tw/job/abc"}, "salaryLow": 120000,
                "salaryHigh": 9999999, "salaryType": 50, "remoteWorkType": 0, "appearDate": "20261213",
                "description": "負責 B2B 產品"}
        j = s104._parse(item, "py")
        self.assertEqual((j.line, j.salary_min, j.salary_max, j.description), ("backup", 120000, None, "負責 B2B 產品"))

    def test_cake_next_data(self):
        data = {"props": {"x": [{"title": "Senior PM", "path": "spm", "page": {"name": "Cake Co", "path": "cakeco"},
                                 "salary_min": "100000", "salary_type": "per_month"}]}}
        html = f'<script id="__NEXT_DATA__" type="application/json">{json.dumps(data)}</script>'
        [j] = cake.parse_html(html, "py")
        self.assertEqual((j.line, j.url), ("backup", "https://www.cake.me/companies/cakeco/jobs/spm"))

    def test_linkedin_email(self):
        msg = EmailMessage()
        msg["Subject"] = "Digital assets: new jobs"
        msg.set_content("plain")
        msg.add_alternative(
            '<a href="https://www.linkedin.com/comm/jobs/view/4011111111/?trk=x">Senior PM, Digital Assets</a>'
            '<a href="https://www.linkedin.com/comm/jobs/view/4011111111/?trk=y">View job</a>'
            '<a href="https://www.linkedin.com/comm/jobs/view/4022222222">Custody Lead</a>'
            '<a href="https://www.linkedin.com/comm/jobs/search">See all jobs</a>', subtype="html")
        jobs = {j.source_id: j for j in linkedin_email.parse_message(msg.as_bytes())}
        self.assertEqual(set(jobs), {"4011111111", "4022222222"})
        self.assertEqual(jobs["4011111111"].title, "Senior PM, Digital Assets")
        self.assertEqual(jobs["4011111111"].uid, "linkedin:4011111111")

    def test_linkedin_detail(self):
        page = ('<h2 class="top-card-layout__title topcard__title">Head of Custody</h2>'
                '<a class="topcard__org-name-link topcard__flavor--black-link" href="#"> Zodia </a>'
                '<span class="topcard__flavor topcard__flavor--bullet"> Singapore </span>'
                '<div class="show-more-less-html__markup">We <b>sponsor</b> visas.<br>Apply now</div>')
        d = linkedin_detail.parse_detail(page)
        self.assertEqual((d["title"], d["company"], d["location"]), ("Head of Custody", "Zodia", "Singapore"))
        self.assertIn("Apply now", d["description"])

    def test_linkedin_detail_backoff(self):
        # 依你在 OCI 的實測：429 是逐筆、機率性的，重試常會成功，某筆被擋後面的照樣能讀
        page = '<div class="show-more-less-html__markup">Body</div>'
        script = {"1": [200], "2": [429, 200], "3": [429, 429], "4": [200]}
        calls = []

        def fake_get(self_, url, timeout=None):
            jid = url.rsplit("/", 1)[-1]
            calls.append(jid)
            code = script[jid].pop(0)
            return SimpleNamespace(status_code=code, text=page, headers={})
        jobs = [job(source="linkedin", source_id=i, description="") for i in "1234"]
        with mock.patch.object(linkedin_detail.requests.Session, "get", fake_get), \
                mock.patch.object(linkedin_detail.time, "sleep"):
            ok, err = linkedin_detail.enrich(jobs)
        self.assertEqual(ok, 3)
        self.assertEqual([j.description for j in jobs], ["Body", "Body", "", "Body"])
        self.assertEqual(calls, ["1", "2", "2", "3", "3", "4"])
        self.assertIn("1 筆重試後仍被擋", err)

    def test_linkedin_detail_stops_when_blocked(self):
        calls = []

        def fake_get(self_, url, timeout=None):
            calls.append(url)
            return SimpleNamespace(status_code=429, text="", headers={"Retry-After": "5"})
        jobs = [job(source="linkedin", source_id=str(i), description="") for i in range(10)]
        with mock.patch.object(linkedin_detail.requests.Session, "get", fake_get), \
                mock.patch.object(linkedin_detail.time, "sleep") as sl:
            ok, err = linkedin_detail.enrich(jobs)
        self.assertEqual((ok, len(calls)), (0, 2 * config.LINKEDIN_MAX_CONSEC_429))
        self.assertIn(mock.call(5.0), sl.call_args_list)  # 照 Retry-After
        self.assertIn("連續 3 筆被擋", err)

    def test_linkedin_search_retry(self):
        from jobbot.sources import jobspy_src

        class DF:
            def __init__(self, rows, errs):
                self.rows, self.attrs = rows, {"errors": {"x": e for e in errs}} if errs else {}

            def to_dict(self, _):
                return self.rows
        row = {"job_url": "https://www.linkedin.com/jobs/view/4000000001", "title": "PM", "id": "li-4000000001"}
        row2 = {"job_url": "https://www.linkedin.com/jobs/view/4000000002", "title": "PM2", "id": "li-4000000002"}
        results = [DF([row], ["response status code 429"]), DF([row2], [])]
        fake = SimpleNamespace(scrape_jobs=lambda **k: results.pop(0))
        s = settings()
        s["main"]["keywords"], s["main"]["regions"], s["backup"]["keywords"] = ["kw"], ["Singapore"], []
        with mock.patch.dict("sys.modules", {"jobspy": fake}), \
                mock.patch.object(jobspy_src.time, "sleep"), \
                mock.patch.object(jobspy_src, "queries", lambda _s: iter([("kw", "Singapore", False, "main")])):
            jobs, errs = jobspy_src.collect_linkedin(s)
        self.assertEqual(sorted(j.source_id for j in jobs), ["4000000001", "4000000002"])  # 兩次結果都保留
        self.assertEqual(errs, [])  # 重試成功就不報錯

    def test_linkedin_search_429_summary(self):
        from jobbot.sources import jobspy_src

        class DF:
            attrs = {"errors": {"x": "response status code 429 (blocked: use a proxy)"}}

            def to_dict(self, _):
                return []
        fake = SimpleNamespace(scrape_jobs=lambda **k: DF())
        qs = [("a", "Hong Kong", False, "main"), ("b", "Hong Kong", False, "main"),
              ("c", "Australia", False, "main"), ("d", "Taiwan", True, "main"), ("e", "Taiwan", False, "backup")]
        with mock.patch.dict("sys.modules", {"jobspy": fake}), \
                mock.patch.object(jobspy_src.time, "sleep"), \
                mock.patch.object(jobspy_src, "queries", lambda _s: iter(qs)):
            jobs, errs = jobspy_src.collect_linkedin(settings())
        self.assertEqual(jobs, [])
        self.assertEqual(len(errs), 1)  # 彙整成一行，不會被截斷
        self.assertIn("3/3 個查詢", errs[0])
        self.assertIn("Hong Kong×2、Australia", errs[0])
        self.assertIn("其餘 2 個查詢這次略過", errs[0])
        self.assertNotIn("proxy", errs[0])

    def test_watch_url_parsing(self):
        p = ats.parse_watch_arg
        self.assertEqual(p("https://jobs.lever.co/certik/90a1766e"), ("lever", "certik"))
        self.assertEqual(p("https://job-boards.greenhouse.io/fireblocks/jobs/123"), ("greenhouse", "fireblocks"))
        self.assertEqual(p("https://jobs.ashbyhq.com/elliptic"), ("ashby", "elliptic"))
        self.assertEqual(p("lever nium"), ("lever", "nium"))
        self.assertIsNone(p("https://example.com/jobs"))


class AtsTest(unittest.TestCase):
    def test_new_and_closed(self):
        conn = db.connect()
        s = settings(watch=[{"ats": "lever", "slug": "co", "name": "Co"}], watch_filter=["product"])
        lever_jobs = [
            {"id": "a", "text": "Product Lead, Digital Assets", "hostedUrl": "https://jobs.lever.co/co/a",
             "categories": {"location": "Singapore"}, "workplaceType": "hybrid", "createdAt": 1765600000000,
             "descriptionPlain": "Visa sponsorship available", "lists": [], "additionalPlain": "",
             "salaryRange": {"min": 150000, "max": 200000, "currency": "SGD", "interval": "per-year-salary"}},
            {"id": "b", "text": "Backend Engineer", "hostedUrl": "https://jobs.lever.co/co/b", "categories": {}},
        ]
        with mock.patch.object(ats, "_get", return_value=lever_jobs):
            new, errs, closed = ats.check(s, conn)
        self.assertEqual([j.title for j in new], ["Product Lead, Digital Assets"])
        j = new[0]
        self.assertEqual((j.remote, j.salary_interval, j.salary_currency), ("hybrid", "yearly", "SGD"))
        ats.mark_notified(conn, [j.uid])
        with mock.patch.object(ats, "_get", return_value=lever_jobs[1:]):
            new2, _, closed2 = ats.check(s, conn)
        self.assertEqual(new2, [])
        # 沒有評分時，第一次看到的公司只建立基準
        s2 = settings(watch=[{"ats": "lever", "slug": "other", "name": "O"}], watch_filter=["product"])
        with mock.patch.object(ats, "_get", return_value=lever_jobs):
            base, _, _ = ats.check(s2, conn, include_first=False)
            again, _, _ = ats.check(s2, conn, include_first=False)
        self.assertEqual((len(base), len(again)), (0, 1))
        self.assertEqual(closed2, [("Co", "Product Lead, Digital Assets", "https://jobs.lever.co/co/a")])


class AtsTypesTest(unittest.TestCase):
    def test_parse_new_urls(self):
        self.assertEqual(ats.parse_watch_arg("https://apply.workable.com/sampletrust/"), ("workable", "sampletrust"))
        self.assertEqual(ats.parse_watch_arg(
            "https://abcd.fa.em2.oraclecloud.com/hcmUI/CandidateExperience/en/sites/bankCareers/jobs"),
            ("oracle", "abcd.fa.em2.oraclecloud.com/bankCareers"))
        self.assertEqual(ats.parse_watch_arg(
            "https://abcd.fa.em2.oraclecloud.com/hcmUI/CandidateExperience/en/sites/bankCareers/jobs"
            "?location=Hong+Kong&locationId=123&locationLevel=country"),
            ("oracle", "abcd.fa.em2.oraclecloud.com/bankCareers?location=Hong Kong"))
        self.assertEqual(ats.parse_watch_arg(
            "https://abcd.fa.em2.oraclecloud.com/hcmUI/CandidateExperience/en/sites/bankCareers/jobs?locationId=123"),
            ("oracle", "abcd.fa.em2.oraclecloud.com/bankCareers?locationId=123"))

    def test_oracle_location_filter(self):
        # Oracle 對不到的地點名稱會靜默回傳全部職缺，程式要再依名稱過濾
        listing = {"items": [{"TotalJobsCount": 2, "requisitionList": [
            {"Id": "1", "Title": "A", "PrimaryLocation": "Taipei, Taiwan", "secondaryLocations": []},
            {"Id": "2", "Title": "B", "PrimaryLocation": "Mumbai, India", "secondaryLocations": []}]}]}
        calls = []

        def fake_get(url):
            calls.append(url)
            return listing
        with mock.patch.object(ats, "_get", fake_get):
            jobs = ats.fetch_board({"ats": "oracle", "slug": "h.oraclecloud.com/s1?location=Taiwan", "name": "Bank"})
            ats.fetch_board({"ats": "oracle", "slug": "h.oraclecloud.com/s1?locationId=99", "name": "Bank"})
        self.assertEqual([j.location for j in jobs], ["Taipei, Taiwan"])
        self.assertIn('siteNumber=s1,location="Taiwan",limit=', calls[0])
        self.assertIn("siteNumber=s1,locationId=99,limit=", calls[1])
        self.assertTrue(jobs[0].url.endswith("/sites/s1/job/1"))

    def test_workable(self):
        data = {"jobs": [{"title": "Product Manager, Custody", "shortcode": "AB12", "url": "https://apply.workable.com/x/j/AB12/",
                          "city": "Hong Kong", "country": "Hong Kong", "telecommuting": False,
                          "published_on": "2026-12-01", "description": "<p>Custody <b>platform</b></p>"}]}
        with mock.patch.object(ats, "_get", return_value=data):
            [j] = ats.fetch_board({"ats": "workable", "slug": "x", "name": "Sample Trust"})
        self.assertEqual((j.uid, j.location, j.posted, j.description),
                         ("ats:workable:x:AB12", "Hong Kong, Hong Kong", date(2026, 12, 1), "Custody platform"))

    def test_oracle_list_and_details(self):
        conn = db.connect()
        entry = {"ats": "oracle", "slug": "h.oraclecloud.com/site1", "name": "Bank"}
        s = settings(watch=[entry], watch_filter=["digital asset"])
        listing = {"items": [{"TotalJobsCount": 2, "requisitionList": [
            {"Id": "11", "Title": "VP, Digital Assets Product", "PrimaryLocation": "Dubai, United Arab Emirates",
             "PostedDate": "2026-12-10", "WorkplaceType": "Hybrid", "secondaryLocations": []},
            {"Id": "12", "Title": "Teller", "PrimaryLocation": "Dubai", "secondaryLocations": []}]}]}
        detail = {"items": [{"ExternalDescriptionStr": "<p>Lead tokenization</p>"}]}
        calls = []

        def fake_get(url):
            calls.append(url)
            return detail if "Details" in url else listing
        with mock.patch.object(ats, "_get", fake_get):
            new, errs, _ = ats.check(s, conn, include_first=True)
        self.assertEqual(errs, [])
        [j] = new
        self.assertEqual((j.title, j.remote, j.description), ("VP, Digital Assets Product", "hybrid", "Lead tokenization"))
        self.assertTrue(j.url.endswith("/sites/site1/job/11"))
        self.assertEqual(sum("Details" in u for u in calls), 1)  # 只讀相關職缺的內文

    def test_find_board(self):
        class R:
            def __init__(self, ok, data):
                self.ok, self._d = ok, data

            def json(self):
                return self._d

        def fake(url, **kw):
            return R(True, {"jobs": [1, 2]}) if "greenhouse" in url and "/sampletrust/" in url else R(False, {})
        with mock.patch.object(ats.requests, "get", fake):
            self.assertEqual(ats.find_board("Sample Trust"), ("greenhouse", "sampletrust", 2))
            self.assertIsNone(ats.find_board("Nobody Here"))


class InterestTest(unittest.TestCase):
    def test_tag_and_summary(self):
        s = settings(interests={"companies": ["Acme"], "topics": ["tokenized deposits"]})
        j = job(company="Acme Bank PJSC", title="Product Lead", description="Build tokenized deposits rails", line="main")
        process.tag(j, s, {})
        self.assertEqual(j.interest, ["Acme", "tokenized deposits"])
        self.assertIn("💡 關注：Acme、tokenized deposits", summary.job_block(j))

    def test_scoring_prompt_includes_interests(self):
        Path(os.environ["PROFILE_PATH"]).write_text("profile", encoding="utf-8")
        try:
            text = scoring._system({"companies": ["Example Bank"], "topics": []})[0]["text"]
            self.assertIn("</interests>", text)
            self.assertIn("Example Bank", text)
            self.assertNotIn("</interests>", scoring._system({})[0]["text"])
        finally:
            Path(os.environ["PROFILE_PATH"]).unlink()


class RetentionTest(unittest.TestCase):
    def test_open_ats_job_survives_prune(self):
        import time as _t
        conn = db.connect()
        s = settings(watch=[{"ats": "lever", "slug": "keep", "name": "K"}], watch_filter=["product"])
        posting = [{"id": "z", "text": "Product Lead", "hostedUrl": "https://jobs.lever.co/keep/z",
                    "categories": {"location": "Singapore"}}]
        old = int(_t.time()) - 200 * 86400
        conn.execute("INSERT INTO seen(key, ts) VALUES(?, ?)", ("ats:lever:keep:z", old))
        conn.execute("INSERT INTO scores(uid, score, reason, basis, ts) VALUES(?,?,?,?,?)",
                     ("ats:lever:keep:z", 8, "r", "內文", old))
        conn.execute("INSERT INTO seen(key, ts) VALUES(?, ?)", ("linkedin:999", old))  # 一般來源照常過期
        conn.commit()
        with mock.patch.object(ats, "_get", return_value=posting):
            ats.check(s, conn)
        db.prune_seen(conn)
        self.assertTrue(db.is_seen(conn, ["ats:lever:keep:z"]))
        self.assertIsNotNone(db.get_score(conn, "ats:lever:keep:z"))
        self.assertFalse(db.is_seen(conn, ["linkedin:999"]))
        # 下架後不再刷新，倒數開始
        with mock.patch.object(ats, "_get", return_value=[]):
            ats.check(s, conn)
        conn.execute("UPDATE seen SET ts=? WHERE key=?", (old, "ats:lever:keep:z"))
        conn.commit()
        db.prune_seen(conn)
        self.assertFalse(db.is_seen(conn, ["ats:lever:keep:z"]))

    def test_history(self):
        conn = db.connect()
        db.add_history(conn, [job(source_id="h1", title="Head of Custody", company="Zodia", line="main",
                                  location="Singapore", score=8.6),
                              job(source_id="h2", title="資深產品經理", company="某科技")])
        total, rows = db.search_history(conn, "custody")
        self.assertEqual(([r[2] for r in rows], total), (["Head of Custody"], 1))
        self.assertGreaterEqual(db.search_history(conn, "")[0], 2)
        self.assertEqual(db.search_history(conn, "不存在"), (0, []))


class PendingTest(unittest.TestCase):
    def test_queue_and_fill(self):
        from jobbot import pending
        conn = db.connect()
        near = job(source="linkedin", source_id="111", title="Product Lead", company="X", line="main",
                   posted=date(2026, 12, 1))
        far = job(source="linkedin", source_id="222", title="Intern", company="Y", line="main")
        rich = job(source="linkedin", source_id="333", title="PM", company="Z", line="main", description="d")
        near.score, far.score, rich.score = 6.0, 3.0, 6.5
        waiting, low, expired = pending.update(conn, [far, near, rich], 7.0)
        self.assertEqual(expired, [])
        self.assertEqual([j.uid for j in waiting], ["linkedin:111"])
        self.assertEqual({j.uid for j in low}, {"linkedin:222", "linkedin:333"})
        self.assertEqual(pending.jobs(conn)[0].posted, date(2026, 12, 1))

        def fake_enrich(jobs, limit):
            for j in jobs[:limit]:
                j.description = "filled"
            return len(jobs[:limit]), ""
        with mock.patch.object(linkedin_detail, "enrich", fake_enrich):
            self.assertEqual(pending.fill(conn), (1, ""))
        self.assertEqual(pending.jobs(conn)[0].description, "filled")
        with mock.patch.object(config, "PENDING_DAYS", 0):  # 過期 → 標已讀，但列給使用者確認，不靜默丟掉
            waiting, low, expired = pending.update(conn, [near], 7.0)
        self.assertEqual((waiting, [j.uid for j in low], [j.uid for j in expired]),
                         ([], ["linkedin:111"], ["linkedin:111"]))

    def test_unscored_queued_then_listed(self):
        from jobbot import pending
        conn = db.connect()
        a = job(source="linkedin_email", source_id="9", title="Head of Tokenization", url="https://li/9")
        waiting, low, expired = pending.update(conn, [], 7.0, unscored=[a])
        self.assertEqual(([j.uid for j in waiting], low, expired), (["linkedin_email:9"], [], []))
        with mock.patch.object(config, "PENDING_DAYS", 0):
            _w, low, expired = pending.update(conn, [], 7.0, unscored=[a])
        self.assertEqual([j.uid for j in expired], ["linkedin_email:9"])
        block = summary.expired_block(expired)
        self.assertIn('<a href="https://li/9">Head of Tokenization</a>', block)
        self.assertIn("未評分", block)

    def test_queued_jobs_skip_age_filter(self):
        from jobbot import run
        conn = db.connect()
        today = date(2026, 12, 15)
        old_q = job(source="linkedin", source_id="1", title="Senior PM", posted=date(2026, 12, 1), description="d")
        old_new = job(source="linkedin", source_id="2", title="Senior PM 2", posted=date(2026, 12, 1), description="d")
        s = settings()
        with mock.patch.object(salary, "get_rates", lambda c: {}):
            kept, low, unscored, stats = run.pipeline([old_q, old_new], s, conn, today, False,
                                                      frozenset({"linkedin:1"}))
        self.assertEqual([j.uid for j in kept], ["linkedin:1"])  # 評分未啟用時通過條件即保留


    def test_queued_jobs_skip_merge_key_gate(self):
        from jobbot import run
        conn = db.connect()
        q = job(source="linkedin", source_id="1", title="Senior PM", company="Addepar")
        other = job(source="linkedin", source_id="2", title="Senior PM", company="Addepar")
        db.mark_seen(conn, [process.merge_key(q)])  # 同公司同職稱的另一筆已被標已讀
        with mock.patch.object(salary, "get_rates", lambda c: {}):
            kept, *_ = run.pipeline([q], settings(), conn, date(2026, 12, 15), False, frozenset({"linkedin:1"}))
            kept2, *_ = run.pipeline([other], settings(), conn, date(2026, 12, 15), False)
        self.assertEqual([j.uid for j in kept], ["linkedin:1"])  # 佇列裡的照常處理
        self.assertEqual(kept2, [])  # 新抓到的仍照常去重

    def test_carry_keeps_queue_entry_and_age(self):
        from jobbot import pending
        conn = db.connect()
        a = job(source="linkedin", source_id="7", title="PM")
        pending.update(conn, [], 7.0, unscored=[a])
        ts = pending.load(conn)["linkedin:7"]["ts"]
        waiting, _low, expired = pending.update(conn, [], 7.0, carry=[a])  # 這次沒有任何結果
        self.assertEqual(([j.uid for j in waiting], expired), (["linkedin:7"], []))
        self.assertEqual(pending.load(conn)["linkedin:7"]["ts"], ts)  # 加入時間不重設
        with mock.patch.object(config, "PENDING_DAYS", 0):
            _w, _low, expired = pending.update(conn, [], 7.0, carry=[a])
        self.assertEqual([j.uid for j in expired], ["linkedin:7"])  # 到期照樣列出

    def test_history_keeps_description_and_low_jobs(self):
        conn = db.connect()
        db.add_history(conn, [job(source_id="h1", title="PM", company="Acme", description="完整內文")])
        db.add_low(conn, [job(source_id="l1", title="Analyst", company="Beta")])
        self.assertEqual(conn.execute("SELECT description FROM history WHERE uid='104:h1'").fetchone(), ("完整內文",))
        self.assertEqual(conn.execute("SELECT title, company FROM low_jobs WHERE uid='104:l1'").fetchall(), [("Analyst", "Beta")])

    def test_old_history_table_migrated(self):
        conn = db.connect()
        conn.execute("DROP TABLE history")
        conn.execute("CREATE TABLE history (uid TEXT PRIMARY KEY, ts INTEGER NOT NULL, line TEXT, source TEXT, "
                     "title TEXT, company TEXT, location TEXT, url TEXT, score REAL, reason TEXT)")
        conn.commit()
        conn = db.connect()
        db.add_history(conn, [job(source_id="h2", description="d")])
        self.assertEqual(conn.execute("SELECT description FROM history WHERE uid='104:h2'").fetchone(), ("d",))
        self.assertEqual(db.history_job(conn, db.job_id("104:h2"))[0], "104:h2")

class FakeSlack:
    """記錄呼叫的假 Slack WebClient。"""
    def __init__(self):
        self.calls = []

    def _rec(self, name, **k):
        self.calls.append((name, k))
        return {"ts": f"{len(self.calls)}.0", "channel": {"id": "D1"}, "ok": True}

    def __getattr__(self, name):
        if name.startswith(("chat_", "views_", "files_", "conversations_")):
            return lambda **k: self._rec(name, **k)
        raise AttributeError(name)

    def last(self, name):
        return [k for n, k in self.calls if n == name][-1]


class SlackTest(unittest.TestCase):
    def setUp(self):
        from jobbot import bot, slack
        self.slack, self.bot_mod = slack, bot
        self.fake = FakeSlack()
        self.patches = [mock.patch.object(slack, "_client", self.fake), mock.patch.object(slack, "_dm", None),
                        mock.patch.object(config, "SLACK_BOT_TOKEN", "xoxb-t"),
                        mock.patch.object(config, "SLACK_APP_TOKEN", "xapp-t"),
                        mock.patch.object(config, "SLACK_USER_ID", "U1")]
        for p in self.patches:
            p.start()
        self.b = bot.Bot()

    def tearDown(self):
        for p in self.patches:
            p.stop()

    def test_mrkdwn(self):
        sl = self.slack
        t = sl.to_mrkdwn('<b>職缺日報</b>：<a href="https://x.com/a?b=1&amp;c=2">PM | Lead</a> 用 /help_all 或 '
                         '<code>/kw main add x</code>，&quot;q&quot; <i>註</i> https://x.com/kw')
        self.assertIn("\u200b*職缺日報*\u200b", t)
        self.assertIn("<https://x.com/a?b=1&amp;c=2|PM ｜ Lead>", t)
        self.assertIn("`help_all`", t)
        self.assertIn("`kw main add x`", t)
        self.assertIn('"q"', t)
        self.assertIn("https://x.com/kw", t)  # 網址裡的 /kw 不動
        self.assertEqual(sl.from_slack("applied <https://a.com/x?y=1&amp;z=2> &lt;備註&gt; “AND”"),
                         'applied https://a.com/x?y=1&z=2 <備註> "AND"')
        long = "\n\n".join("x" * 1000 for _ in range(7))
        blks = sl.blocks(long, {"inline_keyboard": [[{"text": "1", "callback_data": "j:o:1:a"}]]})
        self.assertTrue(all(len(b["text"]["text"]) <= 3000 for b in blks if b["type"] == "section"))
        self.assertEqual(sl.kb_from_blocks(blks), {"inline_keyboard": [[{"text": "1", "callback_data": "j:o:1:a"}]]})

    def test_dm_commands_and_owner_check(self):
        ev = lambda text, user="U1", **k: ("events_api", {"event": {  # noqa: E731
            "type": "message", "channel_type": "im", "channel": "D1", "user": user, "text": text, **k}})
        self.b.dispatch(("slack", *ev("region add Vietnam")))
        self.assertIn("Vietnam", db.load_settings(self.b.conn)["main"]["regions"])
        reply = self.fake.last("chat_postMessage")
        self.assertEqual(reply["channel"], "D1")
        self.assertIn("Vietnam", reply["blocks"][0]["text"]["text"])
        n = len(self.fake.calls)
        self.b.dispatch(("slack", *ev("region add Laos", user="U2")))  # 不是擁有者
        self.b.dispatch(("slack", *ev("region add Laos", bot_id="B1")))  # bot 自己的訊息
        self.assertEqual(len(self.fake.calls), n)
        self.b.dispatch(("slack", *ev("help")))
        self.assertIn("指令不用加斜線", self.fake.last("chat_postMessage")["blocks"][0]["text"]["text"])

    def test_multiline_slack(self):
        ev = lambda text: ("events_api", {"event": {  # noqa: E731
            "type": "message", "channel_type": "im", "channel": "D1", "user": "U1", "text": text}})
        conn = self.b.conn
        posts = lambda: [c for c in self.fake.calls if c[0] == "chat_postMessage"]  # noqa: E731
        n = len(posts())
        self.b.dispatch(("slack", *ev("region add Brunei\n/region add Fiji\nlevel add Staff")))
        st = db.load_settings(conn)
        self.assertIn("Brunei", st["main"]["regions"])
        self.assertIn("Fiji", st["main"]["regions"])
        self.assertIn("Staff", st["backup"]["levels"])
        self.assertEqual(len(posts()) - n, 3)
        # 第二行不是已知指令：照舊當成一則（換行當清單分隔）
        self.b.dispatch(("slack", *ev("region add Nauru\nTuvalu")))
        self.assertIn("Tuvalu", db.load_settings(conn)["main"]["regions"])
        # profile set 不拆（不加斜線也認得）
        with mock.patch.object(self.b, "cmd_profile") as prof:
            self.b.dispatch(("slack", *ev("profile set\nkw main add x")))
            prof.assert_called_once()
        s = db.load_settings(conn)
        for r in ("Brunei", "Fiji", "Nauru", "Tuvalu"):
            s["main"]["regions"].remove(r)
        s["backup"]["levels"].remove("Staff")
        self.b.save(s)

    def test_buttons_and_memo_modal(self):
        conn = self.b.conn
        j = job(source_id="sl1", line="main", score=8, title="Custody Lead", company="Slackco", url="https://s/1")
        db.add_history(conn, [j])
        [m] = summary.build([j], db.load_settings(conn), {}, [])
        blks = self.slack.blocks(m, m.kb)
        jid = db.job_id(j.uid)
        click = lambda value, blocks: ("interactive", {  # noqa: E731
            "type": "block_actions", "user": {"id": "U1"}, "channel": {"id": "D1"}, "trigger_id": "T1",
            "message": {"ts": "9.9", "blocks": blocks}, "actions": [{"value": value}]})
        self.b.dispatch(("slack", *click(f"j:o:1:{jid}", blks)))
        upd = self.fake.last("chat_update")
        self.assertEqual(upd["ts"], "9.9")
        texts = [e["text"]["text"] for b in upd["blocks"] if b["type"] == "actions" for e in b["elements"]]
        self.assertIn("▶1", texts)
        self.assertTrue(any(b["type"] == "section" for b in upd["blocks"]))  # 職缺內容保留
        self.assertNotIn("chat_postEphemeral", [n for n, _ in self.fake.calls])  # 展開只是資訊，不另外提示
        self.b.dispatch(("slack", *click(f"j:a:{jid}", upd["blocks"])))
        self.assertIn("已記錄投遞", self.fake.last("chat_postEphemeral")["text"])
        self.assertIn("https://s/1", [r[0] for r in db.list_applied(conn)])
        # 投遞進度：加備註用輸入視窗
        self.b.dispatch(("slack", "events_api", {"event": {"type": "message", "channel_type": "im", "channel": "D1",
                                                            "user": "U1", "text": "applied"}}))
        msg = self.fake.last("chat_postMessage")
        aid = db.job_id("https://s/1")
        self.b.dispatch(("slack", *click(f"ap:m::{aid}:a:0", msg["blocks"])))
        view = self.fake.last("views_open")["view"]
        self.assertEqual(self.fake.last("views_open")["trigger_id"], "T1")
        self.b.dispatch(("slack", "interactive", {
            "type": "view_submission", "user": {"id": "U1"},
            "view": {"private_metadata": view["private_metadata"],
                     "state": {"values": {"prompt": {"text": {"value": "一面約週五"}}}}}}))
        self.assertTrue(db.applied_by_aid(conn, aid)[6].endswith("一面約週五"))
        self.assertIn("已加入備註", self.fake.last("chat_postMessage")["blocks"][0]["text"]["text"])
        conn.execute("DELETE FROM applied")
        conn.commit()

    def test_export_and_broadcast(self):
        from jobbot import notify
        conn = self.b.conn
        db.add_applied(conn, "https://s/2", "", "Export Co")
        self.addCleanup(lambda: (conn.execute("DELETE FROM applied"), conn.commit()))
        self.b.dispatch(("slack", "events_api", {"event": {"type": "message", "channel_type": "im", "channel": "D1",
                                                            "user": "U1", "text": "export applied"}}))
        up = self.fake.last("files_upload_v2")
        self.assertTrue(up["filename"].startswith("applied-"))
        self.assertIn("Export Co", up["file"].decode("utf-8-sig"))
        tg = []
        with mock.patch.object(config, "TG_BOT_TOKEN", "t"), mock.patch.object(config, "TG_CHAT_ID", "42"), \
             mock.patch("jobbot.telegram.send", lambda t, c=None, **k: tg.append((t, c, k))):
            notify.broadcast("<b>日報</b>", {"inline_keyboard": [[{"text": "1", "callback_data": "j:o:1:x"}]]})
        self.assertEqual(tg[0][1], "42")
        self.assertEqual(self.fake.last("conversations_open")["users"], "U1")
        self.assertEqual(self.fake.last("chat_postMessage")["blocks"][-1]["type"], "actions")
        with mock.patch.object(config, "TG_BOT_TOKEN", "t"), mock.patch.object(config, "TG_CHAT_ID", "42"), \
             mock.patch("jobbot.telegram.send", side_effect=RuntimeError("tg down")):
            notify.broadcast("只有 Slack 成功也不算失敗")


class ScoringTest(unittest.TestCase):
    def test_disabled_without_key(self):
        self.assertFalse(scoring.enabled())
        self.assertEqual(scoring.score_jobs([job()], db.connect()), (0, ""))

    def test_scores_parsed_and_cached(self):
        Path(os.environ["PROFILE_PATH"]).write_text("profile", encoding="utf-8")
        jobs = [job(source_id="s1"), job(source_id="s2", description="desc")]
        calls = []

        class FakeMessages:
            def create(self, **kw):
                calls.append(kw)
                payload = json.loads(kw["messages"][0]["content"])
                res = [{"id": x["id"], "score": 8.0 if x["id"].endswith("2") else 4.5, "reason": "理由"}
                       for x in payload["jobs"]]
                return SimpleNamespace(stop_reason="end_turn", usage=SimpleNamespace(cache_read_input_tokens=0),
                                       content=[SimpleNamespace(type="text", text=json.dumps({"results": res}))])

        import anthropic
        conn = db.connect()
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "k"}), \
             mock.patch.object(anthropic, "Anthropic", lambda: SimpleNamespace(messages=FakeMessages())):
            n, err = scoring.score_jobs(jobs, conn)
            self.assertEqual((n, err), (2, ""))
            self.assertEqual([j.score for j in jobs], [4.5, 8.0])
            self.assertEqual(jobs[1].basis, "內文")
            kw = calls[0]
            self.assertEqual(kw["model"], config.CLAUDE_MODEL)
            self.assertEqual(kw["output_config"]["format"]["type"], "json_schema")
            self.assertIn("cache_control", kw["system"][0])
            again = [job(source_id="s1")]
            scoring.score_jobs(again, conn)  # 走快取
            self.assertEqual(len(calls), 1)
            self.assertEqual(again[0].score, 4.5)
            richer = [job(source_id="s1", description="now with description")]
            scoring.score_jobs(richer, conn)  # 先前僅依標題、現在有內文 → 重評
            self.assertEqual(len(calls), 2)
            self.assertEqual(richer[0].basis, "內文")
        Path(os.environ["PROFILE_PATH"]).unlink()


class BotTest(unittest.TestCase):
    def setUp(self):
        from jobbot import bot
        self.bot_mod = bot
        self.sent = []
        self.p = mock.patch.object(bot.telegram, "send", lambda t, c=None, **k: self.sent.append(t))
        self.p.start()
        self.b = bot.Bot()

    def tearDown(self):
        self.p.stop()

    def test_label(self):
        self.b.handle("42", "/label main 🎯 主線・海外支付")
        self.b.handle("42", "/label oops x")
        s = db.load_settings(self.b.conn)
        self.assertEqual(s["labels"], {"main": "🎯 主線・海外支付", "backup": "🏠 備案線・台灣"})
        self.assertIn("用法", self.sent[-1])
        msgs = summary.build([job(line="main", score=8)], s, {}, [])
        self.assertIn("━━ 🎯 主線・海外支付（1）━━", msgs[0])
        [m] = summary.build_ats([job(line="backup", source="ats", score=8)], [], [], s)
        self.assertIn("━━ 🏠 備案線・台灣（1）━━", m)

    def test_parse_money(self):
        pm = self.bot_mod.parse_money
        self.assertEqual(pm("150萬"), 1500000)
        self.assertEqual(pm("1.5m"), 1500000)
        self.assertEqual(pm("80k"), 80000)
        self.assertIsNone(pm("abc"))

    def test_commands(self):
        h = lambda t: self.b.handle("42", t)  # noqa: E731
        h('/kw main add "digital assets" AND custody, stablecoin')
        h("/kw main del stablecoin")
        h("/kw backup add 資深產品經理")
        h("/salary backup 160萬")
        h("/region add Malaysia")
        h("/exclude add 範例銀行, 測試金控")
        h("/score 6.5")
        h("/time 8:30")
        s = db.load_settings(self.b.conn)
        self.assertEqual(s["main"]["keywords"], ['"digital assets" AND custody'])
        self.assertEqual(s["backup"]["keywords"], ["資深產品經理"])
        self.assertEqual(s["backup"]["salary_min_year_twd"], 1600000)
        self.assertIn("Malaysia", s["main"]["regions"])
        self.assertEqual((s["exclude"], s["score_min"], s["time"]), (["範例銀行", "測試金控"], 6.5, "08:30"))
        h("/settings")
        self.assertIn("備案線", self.sent[-1])

    def test_watch_and_applied(self):
        with mock.patch.object(self.bot_mod, "fetch_board", return_value=[job()] * 3):
            self.b.handle("42", "/watch add https://jobs.lever.co/certik CertiK")
        self.assertIn("目前共 3 個職缺", self.sent[-1])
        s = db.load_settings(self.b.conn)
        self.assertEqual(s["watch"][-1], {"ats": "lever", "slug": "certik", "name": "CertiK"})
        self.b.handle("42", "/applied https://jobs.lever.co/certik/abc CertiK Lead PM")
        self.assertEqual(db.list_applied(self.b.conn)[0][2], "CertiK Lead PM")

    def test_job_buttons(self):
        j1 = job(source_id="kb1", line="main", score=8, title="Head of Custody", company="Kbco",
                 url="https://example.com/kb1")
        j2 = job(source_id="kb2", line="main", score=7.5, title="PM", company="Other")
        [m] = summary.build([j1, j2], db.load_settings(self.b.conn), {}, [])
        self.assertIn("1. <b>Head of Custody</b>", m)
        grid = m.kb["inline_keyboard"][0]
        self.assertEqual([b["text"] for b in grid], ["1", "2"])
        self.assertTrue(all(len(b["callback_data"].encode()) <= 64 for b in grid))
        db.add_history(self.b.conn, [j1, j2])
        calls = []
        fake = lambda method, **k: calls.append((method, k)) or {}  # noqa: E731
        msg = {"chat": {"id": 42}, "message_id": 5, "reply_markup": m.kb}

        def tap(data):
            self.b.handle_callback({"id": "x", "data": data, "message": msg})
            for method, k in calls:
                if method == "editMessageReplyMarkup":
                    msg["reply_markup"] = k["reply_markup"]
            return calls[-2][1].get("text", "") if calls[-1][0] == "editMessageReplyMarkup" else calls[-1][1].get("text", "")

        jid = db.job_id(j1.uid)
        with mock.patch.object(self.bot_mod.telegram, "call", fake), \
             mock.patch.object(self.bot_mod, "find_board", return_value=None):
            self.assertIn("Head of Custody", tap(grid[0]["callback_data"]))  # 展開
            rows = msg["reply_markup"]["inline_keyboard"]
            self.assertEqual(rows[0][0]["text"], "▶1")
            self.assertEqual(len(rows), 4)
            tap(f"j:a:{jid}")  # 已投遞
            self.assertIn("https://example.com/kb1", [r[0] for r in db.list_applied(self.b.conn)])
            self.assertEqual(msg["reply_markup"]["inline_keyboard"], [[
                {"text": "1✅", "callback_data": f"j:o:1:{jid}"},
                {"text": "2", "callback_data": f"j:o:2:{db.job_id(j2.uid)}"}]])
            tap(f"j:a:{jid}")  # 再點：取消
            self.assertNotIn("https://example.com/kb1", [r[0] for r in db.list_applied(self.b.conn)])
            tap(f"j:x:{jid}")
            tap(f"j:i:{jid}")
            self.assertIn("找不到", tap("j:o:9:deadbeef00"))
        s = db.load_settings(self.b.conn)
        self.assertIn("Kbco", s["exclude"])
        self.assertIn("Kbco", s["interests"]["companies"])
        self.assertEqual(db.statuses(self.b.conn, [jid]), {jid: "interest"})
        db.add_history(self.b.conn, [j1])  # 再推送一次：狀態保留
        self.assertEqual(db.statuses(self.b.conn, [jid]), {jid: "interest"})

    def test_multiline_commands(self):
        s = self.b.s
        old_score = s.get("score_min")
        s["exclude"] = []
        self.b.save(s)
        sent = []
        fake_send = lambda t, c=None, **k: sent.append(t)  # noqa: E731
        with mock.patch.object(self.bot_mod.telegram, "send", fake_send):
            self.b.handle("42", "/exclude add 外包公司A\n\n/exclude add 外包公司B\n/score 7")
            self.assertEqual(self.b.s["exclude"], ["外包公司A", "外包公司B"])
            self.assertEqual(self.b.s["score_min"], 7)
            self.assertEqual(len(sent), 3)
            # 有一行不是 / 開頭：照舊當成一則指令（換行當清單分隔）
            self.b.handle("42", "/exclude add 外包公司C\n外包公司D")
            self.assertIn("外包公司D", self.b.s["exclude"])
            # /profile set 不拆
            with mock.patch.object(self.b, "cmd_profile") as prof:
                self.b.handle("42", "/profile set\n/kw 不該執行")
                prof.assert_called_once()
            sent.clear()
            self.b.handle("42", "\n".join(["/settings"] * 22))
            self.assertEqual(len(sent), 21)
            self.assertIn("最多執行 20 行", sent[-1])
            # 某一行程式出錯：回報是哪一行，其他行照常執行
            sent.clear()
            with mock.patch.object(self.b, "cmd_stats", side_effect=RuntimeError("boom")):
                self.b.handle("42", "/exclude add 外包公司E\n/stats\n/exclude add 外包公司F")
            self.assertIn("外包公司F", self.b.s["exclude"])
            self.assertTrue(any("第 2 行執行失敗" in t and "/stats" in t for t in sent))
        s = self.b.s
        s["exclude"] = []
        s["score_min"] = old_score
        self.b.save(s)

    def test_watch_add_rejects_newlines(self):
        before = list(self.b.s["watch"])
        sent = []
        with mock.patch.object(self.bot_mod.telegram, "send", lambda t, c=None, **k: sent.append(t)), \
             mock.patch.object(self.bot_mod, "fetch_board") as fetch:
            # 第二行漏了斜線：整則當成 /watch add，名稱混進下一行
            self.b.handle("42", "/watch add https://jobs.lever.co/acme Acme\nregion add Laos")
            fetch.assert_not_called()
        self.assertIn("一次只接受一行", sent[-1])
        self.assertEqual(self.b.s["watch"], before)

    def test_single_line_cmds(self):
        labels = dict(self.b.s["labels"])
        sent = []
        with mock.patch.object(self.bot_mod.telegram, "send", lambda t, c=None, **k: sent.append(t)), \
             mock.patch.object(self.b, "start_run") as run:
            for text in ("/label main 新標題\nregion add Laos", "/applied https://x/1\nregion add Laos",
                         "/salary unknown off\nregion add Laos", "/now force\nregion add Laos"):
                self.b.handle("42", text)
                self.assertIn("一次只接受一行", sent[-1], text)
            run.assert_not_called()
        self.assertEqual(self.b.s["labels"], labels)
        self.assertIsNone(self.conn_applied("https://x/1"))
        # watch filter 是清單，換行照舊當多項
        self.b.handle("42", "/watch filter add zzq1\nzzq2")
        self.assertTrue({"zzq1", "zzq2"} <= set(self.b.s["watch_filter"]))
        self.b.handle("42", "/watch filter del zzq1, zzq2")

    def conn_applied(self, url):
        return self.b.conn.execute("SELECT 1 FROM applied WHERE url LIKE ?", (url + "%",)).fetchone()

    def test_known_cmds_cover_dispatch(self):
        import inspect
        import re as _re
        src = inspect.getsource(self.bot_mod.Bot._handle_one)
        used = set()
        for grp in _re.findall(r"if cmd (?:==|in) (\([^)]*\)|\"[a-z_]+\")", src):
            used |= set(_re.findall(r'"([a-z_]+)"', grp))
        used |= set(self.bot_mod.LIST_SETTINGS)
        used |= {c for c, _ in self.bot_mod.COMMANDS}
        self.assertEqual(used - self.bot_mod.KNOWN_CMDS, set())

    def test_top(self):
        conn = self.b.conn
        conn.execute("DELETE FROM history")
        db.add_history(conn, [job(source_id=f"tp{i}", title=f"Top Role {i}", company=f"Co{i}", line="main",
                                  score=s) for i, s in enumerate([6.5, 9.2, 7.5, 7.0, 8.1, 7.4] + [7.8] * 6)])
        self.addCleanup(lambda: (conn.execute("DELETE FROM history"), conn.commit()))
        sent, calls = [], []
        fake_send = lambda t, c=None, **k: sent.append((t, k.get("reply_markup")))  # noqa: E731
        fake_call = lambda method, **k: calls.append((method, k)) or {}  # noqa: E731
        with mock.patch.object(self.bot_mod.telegram, "send", fake_send), \
             mock.patch.object(self.bot_mod.telegram, "call", fake_call):
            self.b.handle("42", "/top 7.5")
            text, kb = sent[-1]
            self.assertIn("7.5 分以上", text)
            self.assertIn("共 9 筆（第 1／2 頁）", text)
            self.assertLess(text.index("Top Role 1"), text.index("Top Role 4"))  # 9.2 在 8.1 前
            self.assertNotIn("Top Role 3", text)  # 7.0 不列
            self.assertNotIn("Top Role 5", text)  # 7.4 不列
            nav = kb["inline_keyboard"][-1]
            msg = {"chat": {"id": 42}, "message_id": 3, "reply_markup": kb}
            self.b.handle_callback({"id": "1", "data": nav[0]["callback_data"], "message": msg})
            self.assertIn("Top Role 2", calls[-1][1]["text"])  # 7.5 在最後一頁
            self.b.handle("42", "/top 7")
            self.assertIn("共 11 筆", sent[-1][0])  # 6.5 不列
            self.b.handle("42", "/top 9.5")
            self.assertIn("沒有 9.5 分以上", sent[-1][0])
            self.b.handle("42", "/top abc")
            self.assertIn("用法", sent[-1][0])
            self.b.handle("42", "/top")
            self.assertIn("分以上", sent[-1][0])

    def test_paged_queries(self):
        from jobbot import pending
        conn = self.b.conn
        conn.execute("DELETE FROM history")
        conn.execute("DELETE FROM low_jobs")
        db.add_history(conn, [job(source_id=f"pg{i}", title=f"Custody PM {i}", company=f"Co{i}", line="main",
                                  score=8, description="tokenization desk") for i in range(10)])
        db.add_low(conn, [job(source_id="lowx", title="Junior Analyst", company="Lowco", score=3.5)])
        conn.execute("UPDATE low_jobs SET reason='年資不符' WHERE uid='104:lowx'")
        conn.commit()
        sent, calls = [], []
        fake_send = lambda t, c=None, **k: sent.append((t, k.get("reply_markup")))  # noqa: E731
        fake_call = lambda method, **k: calls.append((method, k)) or {}  # noqa: E731
        with mock.patch.object(self.bot_mod.telegram, "send", fake_send), \
             mock.patch.object(self.bot_mod.telegram, "call", fake_call):
            self.b.handle("42", "/search tokenization")  # 搜內文
            text, kb = sent[-1]
            self.assertIn("共 10 筆（第 1／2 頁）", text)
            self.assertIn("8. ", text)
            self.assertNotIn("9. ", text)
            nav = kb["inline_keyboard"][-1]
            self.assertEqual(nav[0]["text"], "下一頁 ▶")
            msg = {"chat": {"id": 42}, "message_id": 3, "reply_markup": kb}
            self.b.handle_callback({"id": "1", "data": nav[0]["callback_data"], "message": msg})
            edit = calls[-1][1]
            self.assertIn("9. ", edit["text"])
            self.assertIn("tokenization", db.kv_get(conn, "page_query").values())
            self.assertEqual(edit["reply_markup"]["inline_keyboard"][-1][0]["text"], "◀ 上一頁")
            msg["reply_markup"] = edit["reply_markup"]  # 第二頁的職缺按鈕：翻頁按鈕要保留
            first = edit["reply_markup"]["inline_keyboard"][0][0]
            self.b.handle_callback({"id": "2", "data": first["callback_data"], "message": msg})
            kb2 = calls[-1][1]["reply_markup"]["inline_keyboard"]
            self.assertEqual(kb2[0][0]["text"], "▶9")
            self.assertEqual(kb2[-1][0]["text"], "◀ 上一頁")
            self.b.handle("42", "/low")
            self.assertIn("Junior Analyst", sent[-1][0])
            self.assertIn("年資不符", sent[-1][0])
            self.b.handle("42", "/low 不存在")
            self.assertIn("找不到", sent[-1][0])
            db.kv_set(conn, pending.KEY, {"linkedin:q1": {"ts": time.time() - 2 * 86400, "job": {
                "source": "linkedin", "source_id": "q1", "title": "Stablecoin Lead", "company": "Qco", "url": "https://q"}}})
            db.put_score(conn, "linkedin:q1", 6.5, "r", "標題")
            self.b.handle("42", "/queue")
            self.assertIn("⭐6.5", sent[-1][0])
            self.assertIn("已等 2 天 · 缺內文", sent[-1][0])
            db.kv_set(conn, pending.KEY, {})
            conn.execute("DELETE FROM scores WHERE uid='linkedin:q1'")
            conn.commit()

    def test_applied_progress(self):
        conn = self.b.conn
        conn.execute("DELETE FROM applied")
        conn.commit()
        db.add_applied(conn, "https://a/1", "", "Acme｜Head of Custody")
        db.add_applied(conn, "https://a/2", "", "Beta｜PM")
        sent, calls = [], []
        fake_send = lambda t, c=None, **k: sent.append((t, k.get("reply_markup"))) or {"message_id": 77}  # noqa: E731
        fake_call = lambda method, **k: calls.append((method, k)) or {}  # noqa: E731
        with mock.patch.object(self.bot_mod.telegram, "send", fake_send), \
             mock.patch.object(self.bot_mod.telegram, "call", fake_call):
            self.b.handle("42", "/applied")
            text, kb = sent[-1]
            self.assertIn("進行中 2 筆", text)
            msg = {"chat": {"id": 42}, "message_id": 5, "reply_markup": kb}
            tap = lambda data: self.b.handle_callback({"id": "x", "data": data, "message": msg})  # noqa: E731
            aid = db.job_id("https://a/1")
            opened = [b for b in kb["inline_keyboard"][0] if aid in b["callback_data"]][0]
            tap(opened["callback_data"])
            self.assertIn("Head of Custody", calls[-2][1]["text"])  # 提示
            tap(f"ap:s:i:{aid}:a:0")  # 改成面試中
            self.assertEqual(db.applied_by_aid(conn, aid)[4], "interview")
            self.assertIn("🗣️ 1", calls[-1][1]["text"])
            tap(f"ap:m::{aid}:a:0")  # 加備註：回覆 bot 的訊息
            self.assertTrue(sent[-1][1]["force_reply"])
            self.b.process_update({"message": {"chat": {"id": 42}, "text": "一面約週五",
                                               "reply_to_message": {"message_id": 77}}})
            self.assertTrue(db.applied_by_aid(conn, aid)[6].endswith("一面約週五"))
            self.assertIn("已加入備註", sent[-1][0])
            tap(f"ap:s:r:{aid}:a:0")  # 未錄取 → 從進行中消失
            self.assertNotIn("Head of Custody", calls[-1][1]["text"])
            self.assertIn("已結束 1", calls[-1][1]["text"])
            self.b.handle("42", "/applied all")
            self.assertIn("❌ <a", sent[-1][0])
            tap(f"ap:d::{aid}:A:0")
            self.assertEqual(calls[-1][1]["reply_markup"]["inline_keyboard"][-2][0]["text"], "⚠️ 確定刪除")
            tap(f"ap:D::{aid}:A:0")
            self.assertIsNone(db.applied_by_aid(conn, aid))
        db.add_applied(conn, "https://a/2", "", "")  # 再記一次：保留名稱與進度
        self.assertEqual(db.list_progress(conn)[0][2], "Beta｜PM")
        conn.execute("DELETE FROM applied")
        conn.commit()

    def test_old_applied_table_migrated(self):
        conn = db.connect()
        conn.execute("DROP TABLE applied")
        conn.execute("CREATE TABLE applied (url TEXT PRIMARY KEY, mkey TEXT, note TEXT, ts INTEGER NOT NULL)")
        conn.execute("INSERT INTO applied VALUES('https://old', '', 'Old', 100)")
        conn.commit()
        conn = db.connect()
        self.assertEqual(db.list_progress(conn)[0][1:], ("https://old", "Old", 100, "applied", 100, None))

    def test_stats_and_export(self):
        import csv as _csv
        import io as _io
        conn = self.b.conn
        conn.execute("DELETE FROM history")
        conn.execute("DELETE FROM applied")
        conn.execute("DELETE FROM low_jobs")
        conn.commit()
        self.addCleanup(lambda: (conn.execute("DELETE FROM applied"), conn.commit()))
        db.add_history(conn, [job(source_id="st1", source="linkedin", title="Head of Custody", company="Acme",
                                  line="main", score=8.6, description="內文, 含逗號\n換行"),
                              job(source_id="st2", title="PM", company="Acme", line="backup", score=7.2)])
        conn.execute("UPDATE history SET ts=ts-8*86400 WHERE uid='104:st2'")  # 上週
        db.set_status(conn, db.job_id("linkedin:st1"), "applied")
        db.add_applied(conn, "https://x/1", "", "Acme｜Head")
        db.set_progress(conn, "https://x/1", status="interview")
        sent, docs = [], []
        with mock.patch.object(self.bot_mod.telegram, "send", lambda t, c=None, **k: sent.append(t)), \
             mock.patch.object(self.bot_mod.telegram, "send_document",
                               lambda name, data, cap="", c=None: docs.append((name, data, cap))):
            self.b.handle("42", "/stats")
            t = sent[-1]
            self.assertIn("推送 2 筆（主線 1、備案線 1）", t)
            self.assertIn("LinkedIn 1", t)
            self.assertIn("8–9 1 · 7–8 1", t)
            self.assertIn("✅ 已投 1", t)
            self.assertIn("Acme（2）", t)
            self.assertIn("每週推送", t)
            self.assertIn("🗣️ 面試中 1", t)
            self.assertIn("100%", t)
            self.b.handle("42", "/stats 5")
            self.assertIn("推送 1 筆", sent[-1])
            self.b.handle("42", "/stats abc")
            self.assertIn("用法", sent[-1])
            self.b.handle("42", "/export")
            self.assertEqual(len(docs), 2)  # 低分沒資料就略過
            self.assertIn("低分沒推送：沒有資料", sent[-1])
            name, data, cap = docs[0]
            self.assertTrue(name.startswith("history-") and data.startswith("\ufeff".encode()))
            rows = list(_csv.reader(_io.StringIO(data.decode("utf-8-sig"))))
            self.assertEqual(rows[0][:4], ["推送時間", "線", "來源", "職稱"])
            first = [r for r in rows[1:] if r[3] == "Head of Custody"][0]
            self.assertEqual((first[1], first[2], first[9], first[10]), ("主線", "LinkedIn", "已投遞", "內文, 含逗號\n換行"))
            self.assertIn("（2 筆）", cap)
            self.assertIn("面試中", docs[1][1].decode("utf-8-sig"))
            self.b.handle("42", "/export nope")
            self.assertIn("用法", sent[-1])

    def test_low_rescue(self):
        conn = self.b.conn
        conn.execute("DELETE FROM low_jobs")
        conn.commit()
        db.add_low(conn, [job(source_id="lr1", title="Ops Lead", company="Lowco", score=5.5),
                          job(source="linkedin", source_id="999", title="Custody PM", company="Li", score=6.0)])
        sent, calls = [], []
        fake_send = lambda t, c=None, **k: sent.append((t, k.get("reply_markup"))) or {}  # noqa: E731
        fake_call = lambda method, **k: calls.append((method, k)) or {}  # noqa: E731
        with mock.patch.object(self.bot_mod.telegram, "send", fake_send), \
             mock.patch.object(self.bot_mod.telegram, "call", fake_call), \
             mock.patch.object(self.bot_mod.scoring, "enabled", lambda: True):
            self.b.handle("42", "/low")
            text, kb = sent[-1]
            msg = {"chat": {"id": 42}, "message_id": 8, "reply_markup": kb}
            tap = lambda d: self.b.handle_callback({"id": "x", "data": d, "message": msg})  # noqa: E731
            btns = {b["callback_data"].split(":")[3]: b["callback_data"] for row in kb["inline_keyboard"] for b in row}
            li, plain = db.job_id("linkedin:999"), db.job_id("104:lr1")
            tap(btns[plain])  # 展開非 LinkedIn：只有推送
            texts = [b["text"] for row in calls[-1][1]["reply_markup"]["inline_keyboard"] for b in row]
            self.assertIn("📤 推送", texts)
            self.assertNotIn("🔄 補內文重評", texts)
            tap(btns[li])
            texts = [b["text"] for row in calls[-1][1]["reply_markup"]["inline_keyboard"] for b in row]
            self.assertIn("🔄 補內文重評", texts)
            tap(f"lo:p::{plain}:0:")  # 推送
            self.assertIn("手動推送", sent[-1][0])
            self.assertIn("Ops Lead", sent[-1][0])
            self.assertEqual(sent[-1][1]["inline_keyboard"][0][0]["callback_data"], f"j:o:1:{plain}")
            self.assertIsNone(db.low_by_lid(conn, plain))
            self.assertEqual(db.history_job(conn, plain)[1], "Ops Lead")
            self.assertNotIn("Ops Lead", calls[-1][1]["text"])  # 清單重新整理

            def fake_enrich(jobs, limit=None):
                jobs[0].description = "full description"
                return 1, ""

            def fake_score(jobs, c):
                jobs[0].score, jobs[0].reason, jobs[0].basis = 7.4, "內文符合", "內文"
                return 1, ""

            with mock.patch.object(self.bot_mod.linkedin_detail, "enrich", fake_enrich), \
                 mock.patch.object(self.bot_mod.scoring, "score_jobs", fake_score):
                self.b.rescore_low("linkedin:999", TgChat(42))  # 直接跑背景工作的內容
            self.assertIn("6.0 → 7.4（達到門檻", sent[-1][0])
            self.assertEqual(db.low_by_lid(conn, li)[8], 7.4)
            with mock.patch.object(self.bot_mod.linkedin_detail, "enrich", lambda jobs, limit=None: (0, "429")):
                self.b.rescore_low("linkedin:999", TgChat(42))
            self.assertIn("抓不到 LinkedIn 內文", sent[-1][0])
            res = {"chat": {"id": 42}, "message_id": 9}
            self.b.handle_callback({"id": "y", "data": f"lo:p::{li}::", "message": res})  # 結果訊息上的推送
            self.assertIn("Custody PM", sent[-1][0])
            self.assertEqual(calls[-1][0], "editMessageReplyMarkup")

    def test_add_interested(self):
        b = self.bot_mod
        with mock.patch.object(b, "find_board", return_value=("greenhouse", "acme", 5)), \
             mock.patch.object(b.telegram, "call", return_value={}):
            self.b.handle("42", "/add_interested 方向 tokenized deposits, RWA")
            self.b.handle("42", "/add_interested Acme")
            self.assertIn("企業還是方向", self.sent[-1])
            key = list(db.kv_get(self.b.conn, "interest_pending").keys())[-1]
            cq = {"id": "1", "data": f"int:c:{key}", "message": {"chat": {"id": 42}, "message_id": 9}}
            self.b.handle_callback(cq)
            self.assertIn("加入官網監看", self.sent[-1])
            wkey = list(db.kv_get(self.b.conn, "watch_suggest").keys())[-1]
            self.b.handle_callback({"id": "2", "data": f"iw:{wkey}", "message": cq["message"]})
            self.b.handle_callback(cq)  # 按第二次：已失效
            self.assertIn("失效", self.sent[-1])
        s = db.load_settings(self.b.conn)
        self.assertEqual(s["interests"], {"companies": ["Acme"], "topics": ["tokenized deposits", "RWA"]})
        self.assertIn({"ats": "greenhouse", "slug": "acme", "name": "Acme"}, s["watch"])
        self.b.handle("42", "/interested del RWA")
        self.assertNotIn("RWA", db.load_settings(self.b.conn)["interests"]["topics"])

    def test_profile_commands(self):
        prof = Path(os.environ["PROFILE_PATH"])
        bak = prof.with_suffix(".md.bak")
        for f in (prof, bak):
            f.unlink(missing_ok=True)
        h = lambda t: self.b.handle("42", t)  # noqa: E731
        h("/profile")
        self.assertIn("還沒有評分規則", self.sent[-1])
        db.put_score(self.b.conn, "x:1", 5, "r", "內文")
        h("/profile set\n# 規則 v1\n- 只要數位資產相關的 <產品> 職")
        self.assertIn("已更新", self.sent[-1])
        self.assertIn("清除 1 筆", self.sent[-1])
        self.assertEqual(prof.read_text(encoding="utf-8"), "# 規則 v1\n- 只要數位資產相關的 <產品> 職\n")
        h("/profile")
        self.assertIn("&lt;產品&gt;", self.sent[-1])  # HTML 已跳脫
        with mock.patch.object(self.bot_mod.telegram, "download", return_value="\ufeff# 規則 v2 從檔案上傳，內容需要超過二十個字才會更新".encode()):
            self.b.process_update({"update_id": 2, "message": {
                "chat": {"id": 42}, "document": {"file_id": "f", "file_name": "profile.md"}}})
        self.assertEqual(prof.read_text(encoding="utf-8"), "# 規則 v2 從檔案上傳，內容需要超過二十個字才會更新\n")
        h("/profile undo")
        self.assertIn("v1", prof.read_text(encoding="utf-8"))
        h("/profile set 太短")
        self.assertIn("太短", self.sent[-1])
        self.b.handle_document(TgChat("42"), {"file_id": "f", "file_name": "photo.jpg"})
        self.assertIn("只接受", self.sent[-1])
        for f in (prof, bak):
            f.unlink(missing_ok=True)

    def test_history_command(self):
        db.add_history(self.b.conn, [job(source_id="hx", title="Tokenization <Lead>", company="Acme",
                                         line="main", score=7.8, url="https://a/b")])
        self.b.handle("42", "/history tokeniz")
        self.assertIn("Tokenization &lt;Lead&gt;", self.sent[-1])
        self.assertIn("⭐7.8", self.sent[-1])
        self.b.handle("42", "/history 沒有這個")
        self.assertIn("找不到", self.sent[-1])

    def test_stranger_document_ignored(self):
        with mock.patch.object(self.bot_mod.telegram, "download") as dl:
            self.b.process_update({"update_id": 3, "message": {
                "chat": {"id": 7}, "document": {"file_id": "f", "file_name": "evil.md"}}})
        dl.assert_not_called()
        self.assertEqual(self.sent, [])

    def test_ignores_strangers(self):
        self.b.process_update({"update_id": 1, "message": {"text": "/kw main add hack", "chat": {"id": 7}}})
        self.assertEqual(self.sent, [])


class RedactTest(unittest.TestCase):
    TOKEN = "123456789:AAH" + "x" * 32

    def test_connection_error_hides_token(self):
        import io
        import logging
        import requests
        from jobbot import logsetup, telegram
        err = requests.ConnectionError(f"HTTPSConnectionPool: Max retries exceeded with url: /bot{self.TOKEN}/getUpdates")
        with mock.patch.object(config, "TG_BOT_TOKEN", self.TOKEN), \
             mock.patch.object(telegram.requests, "request", side_effect=err):
            with self.assertRaises(RuntimeError) as cm:
                telegram.call("getUpdates")
        msg = str(cm.exception)
        self.assertNotIn(self.TOKEN, msg)
        self.assertNotIn("AAHxxxx", msg)
        self.assertIn("***", msg)
        self.assertIsNone(cm.exception.__cause__)
        self.assertTrue(cm.exception.__suppress_context__)
        # 日誌輸出（含 traceback）也遮
        buf = io.StringIO()
        h = logging.StreamHandler(buf)
        h.setFormatter(logsetup.RedactingFormatter("%(message)s"))
        lg = logging.getLogger("redact-test")
        lg.addHandler(h)
        lg.propagate = False
        try:
            raise ValueError(f"https://api.telegram.org/bot{self.TOKEN}/x")
        except ValueError:
            lg.exception("失敗 %s", self.TOKEN)
        out = buf.getvalue()
        self.assertNotIn(self.TOKEN, out)
        self.assertIn("失敗 ***", out)
        self.assertIn("bot***/x", out)

    def test_redact_patterns(self):
        from jobbot.logsetup import redact
        for secret in ("xoxb-1111-2222-abcdefghij", "xapp-1-A111-222-abcdef0123", "sk-ant-api03-abcdefghijklmnop"):
            self.assertEqual(redact(f"k={secret} end"), "k=*** end")
        self.assertEqual(redact("一般訊息 12345"), "一般訊息 12345")


if __name__ == "__main__":
    unittest.main()
