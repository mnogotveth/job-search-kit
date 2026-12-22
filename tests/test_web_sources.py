"""Тесты правок редактора источников и фоновых задач в web.py и srcedit.py: команда сбора одной секции,
сохранение секции с неизвестным сборщиком, общий exclude у секции со своим include, свои записи сервера
во время задачи ИИ, перебор JOBS из разных потоков, «Проверить на собранных» у своих сайтов и лент.
Сеть не нужна. Запуск: python3 -m unittest tests.test_web_sources"""
import json
import os
import pathlib
import shutil
import sys
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import lettertpl  # noqa: E402
import srcedit  # noqa: E402
import web  # noqa: E402

DAY = "2026-12-14"


class TmpRoot(unittest.TestCase):
    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp(prefix="prichal-test-"))
        web.set_root(self.tmp)
        web._BACKED.clear()
        web.OWN_WRITES.clear()
        self.jobs = dict(web.JOBS)

    def tearDown(self):
        web.JOBS.clear()
        web.JOBS.update(self.jobs)
        web.OWN_WRITES.clear()
        web.set_root(web.CODE_ROOT)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write_cfg(self, cfg):
        (self.tmp / "config.json").write_text(json.dumps(cfg, ensure_ascii=False, indent=1), encoding="utf-8")

    def cfg(self):
        return json.loads((self.tmp / "config.json").read_text(encoding="utf-8"))


class FakeThread:
    """Вместо потока: запоминаем аргументы, ничего не запускаем"""
    calls = []

    def __init__(self, target=None, args=(), daemon=None):
        FakeThread.calls.append((target, args))

    def start(self):
        pass


class TestFetchCommand(TmpRoot):
    def test_section_flag(self):
        # «Собрать сейчас»: ровно эта секция (--section), а не все секции того же сборщика (--only)
        self.write_cfg({"include": "", "exclude": "(?!)", "site_example_com": {"use": "jsonld", "pages": ["https://example.com/jobs"]}})
        FakeThread.calls = []
        with mock.patch.object(web.threading, "Thread", FakeThread):
            job = web.start_fetch({"key": "site_example_com"})
        self.assertEqual(job["target"], "site_example_com")
        target, args = FakeThread.calls[-1]
        self.assertIs(target, web.run_fetch)
        cmd = args[1]
        self.assertEqual(cmd[1:], [str(web.CODE_ROOT / "scripts" / "fetch.py"), "--section", "site_example_com", "--root", str(web.ROOT)])
        self.assertNotIn("--only", cmd)
        self.assertEqual(web.fetch_cmd("hh")[2:4], ["--section", "hh"])


class TestFetchResult(TmpRoot):
    """Итог сбора одной секции: мёртвый источник это ошибка, а не «Новых: 0»"""

    def result(self, summary, code=0):
        script = f"import sys; print({json.dumps(summary)!r}); sys.exit({code})"
        job = {"id": "t-1", "action": "fetch", "target": "x", "status": "running", "step": "", "result": "", "log": "state/jobs/t-1.log"}
        web.run_fetch(job, [sys.executable, "-c", script])
        return job["status"], job["result"]

    def test_messages(self):
        status, text = self.result({"new": 0, "failed": ["x"], "errors": {"x": "x: ошибка sitemap: нет сертификата"}})
        self.assertEqual(status, "error")
        self.assertIn("нет сертификата", text)
        status, text = self.result({"new": 2, "failed": [], "errors": {"x": "x: ошибка стр. 2"}})
        self.assertEqual(status, "done")
        self.assertIn("Сработало не всё", text)
        self.assertIn("не отдал", self.result({"new": 0, "failed": [], "errors": {}, "empty": ["x"]})[1])
        self.assertEqual(self.result({"new": 3, "failed": [], "errors": {}, "empty": []}), ("done", "Новых: 3."))
        self.assertIn("другой сбор", self.result({}, web.common.FETCH_BUSY)[1])


class TestClaudeRights(TmpRoot):
    """Права claude -p: резюме по симлинку читается, state/ с ключами закрыт, отказы видны в задаче"""

    def cmd(self):
        with mock.patch.object(web, "claude_status", lambda: {"path": "claude"}):
            cmd = web.claude_cmd("задание", ["letters/2026-12-14/**"])
        return {flag: cmd[cmd.index(flag) + 1].split(",") for flag in ("--allowedTools", "--disallowedTools", "--tools")}

    def test_profile_links(self):
        outside = pathlib.Path(os.path.realpath(tempfile.mkdtemp(prefix="resume-")))
        self.addCleanup(shutil.rmtree, outside, True)
        (self.tmp / "profile").mkdir()
        (self.tmp / "profile" / "rules.md").write_text("правила", encoding="utf-8")
        for name, target in (("resume-short.md", "резюме.md"), ("bad.md", "a),Edit(b.md"), ("key.pem", "key.pem")):
            (outside / target).write_text("текст", encoding="utf-8")
            (self.tmp / "profile" / name).symlink_to(outside / target)
        (self.tmp / "profile" / "gone.md").symlink_to(outside / "нет.md")
        allowed = self.cmd()["--allowedTools"]
        # только .md и .txt с безопасным именем; битая ссылка и имя со скобкой и запятой в права не попадают
        self.assertEqual(allowed, ["Read(./**)", "Grep(./**)", "Glob(./**)", f"Read(/{outside}/резюме.md)",
                                   "Edit(./letters/2026-12-14/**)"])

    def test_state_closed(self):
        self.assertIn("Read(./state/**)", self.cmd()["--disallowedTools"])

    def test_denied_in_job(self):
        job = {"status": "running", "result": ""}
        path = str(web.ROOT / "profile" / "resume-short.md")
        event = {"type": "result", "subtype": "success", "result": "Письмо написано", "permission_denials": [
            {"tool_name": "Read", "tool_input": {"file_path": path}},
            {"tool_name": "Grep", "tool_input": {"pattern": ".", "path": "profile/resume-short.md"}}, "мусор", {"tool_input": None}]}
        web.track_event(job, json.dumps(event))
        self.assertEqual(job["denied"], ["profile/resume-short.md"])
        web.track_event(job, json.dumps({"type": "result", "subtype": "success", "result": "ок"}))
        self.assertEqual(job["denied"], [])


class TestUnknownUse(TmpRoot):
    def test_existing_section_with_unknown_collector(self):
        old = {"use": "mycollector", "url": "https://example.com", "n": 1}
        self.assertNotIn("mycollector", srcedit.SOURCES)
        # интерфейс шлёт use всегда: у существующей секции с тем же use сохраняем через общие проверки JSON
        out = srcedit.validate_section("my_src", {"use": "mycollector", "url": "https://example.com", "n": 2, "enabled": False}, old)
        self.assertEqual(out["n"], 2)
        self.assertIs(out["enabled"], False)
        with self.assertRaises(srcedit.Invalid):
            srcedit.validate_section("my_src", {"use": "mycollector", "url": "ftp://example.com"}, old)
        # смена use и новая секция с неизвестным сборщиком по-прежнему не проходят
        with self.assertRaisesRegex(srcedit.Invalid, "менять нельзя"):
            srcedit.validate_section("my_src", {"use": "othercollector"}, old)
        with self.assertRaisesRegex(srcedit.Invalid, "нет такого сборщика"):
            srcedit.validate_section("my_src", {"use": "mycollector"}, None)
        with self.assertRaisesRegex(srcedit.Invalid, "нет такого сборщика"):
            srcedit.validate_section("my_src", {"use": "mycollector"}, {})

    def test_save_through_web(self):
        self.write_cfg({"include": "", "exclude": "(?!)", "my_src": {"use": "mycollector", "n": 1}})
        web.save_sources({"key": "my_src", "section": {"use": "mycollector", "n": 5}})
        self.assertEqual(self.cfg()["my_src"], {"use": "mycollector", "n": 5})


class TestInheritedExclude(TmpRoot):
    def test_shown_like_fetch_and_not_saved(self):
        self.write_cfg({"include": "python", "exclude": r"\bqa\b|senior",
                        "telegram": {"channels": ["job_python"], "filter_include": "django"}})
        st = web.sources_state()
        sec = next(s for s in st["sections"] if s["key"] == "telegram")
        # fetch.py и check_source берут общий exclude, его и показываем
        self.assertEqual(sec["filters"]["exclude"]["regex"], r"\bqa\b|senior")
        self.assertEqual(sec["filters"]["include"]["regex"], "django")
        self.assertEqual(sec["filters"]["inherited"], ["exclude"])
        # сохранение без правки фильтров (фронт шлёт только изменённые): своим exclude секции он не становится
        web.save_sources({"key": "telegram", "section": {"channels": ["job_python", "python_jobs"], "filter_include": "django"}})
        self.assertNotIn("filter_exclude", self.cfg()["telegram"])
        # свой exclude показывается свой
        web.save_sources({"key": "telegram", "section": {"channels": ["job_python"], "filter_include": "django", "filter_exclude": "go"}})
        sec = next(s for s in web.sources_state()["sections"] if s["key"] == "telegram")
        self.assertEqual(sec["filters"]["exclude"]["regex"], "go")
        self.assertEqual(sec["filters"]["inherited"], [])


class TestOwnWrites(TmpRoot):
    def job(self):
        return {"id": "t-1", "action": "score", "target": f"inbox/{DAY}/", "date": DAY, "result": ""}

    def bump(self, path):
        st = path.stat()
        os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))

    def test_server_writes_not_flagged(self):
        self.write_cfg({"include": "", "exclude": "(?!)", "telegram": {"channels": []}})
        (self.tmp / "profile").mkdir()
        (self.tmp / "profile" / "rules.md").write_text("# Правила\n", encoding="utf-8")
        before, guard_before = web.snapshot(), web.guard_snapshot()
        # во время задачи владелец сохранил источники и шаблон письма, шаблон ещё и создался сам
        web.save_sources({"key": "telegram", "section": {"channels": ["job_python"]}})
        web.save_template({"text": "Здравствуйте! {имя}"})
        job = self.job()
        web.finish_job(job, before, guard_before)
        self.assertEqual(job["outside"], [])

    def test_template_autocreate_registered(self):
        before, guard_before = web.snapshot(), web.guard_snapshot()
        path = self.tmp / lettertpl.TEMPLATE_REL
        _, created = lettertpl.template_text(self.tmp, web.CODE_ROOT, create=True)
        self.assertTrue(created)
        job = self.job()
        web.finish_job(job, before, guard_before)
        self.assertEqual(job["outside"], [lettertpl.TEMPLATE_REL])  # без регистрации это тревога
        web.note_own_write(path)
        job = self.job()
        web.finish_job(job, before, guard_before)
        self.assertEqual(job["outside"], [])

    def test_foreign_changes_still_flagged(self):
        self.write_cfg({"include": "", "exclude": "(?!)", "telegram": {"channels": []}})
        (self.tmp / "profile").mkdir()
        rules = self.tmp / "profile" / "rules.md"
        rules.write_text("# Правила\n", encoding="utf-8")
        before, guard_before = web.snapshot(), web.guard_snapshot()
        web.save_sources({"key": "telegram", "section": {"channels": ["job_python"]}})
        # после нашей записи файл поменял кто-то ещё: тревога остаётся
        self.bump(self.tmp / "config.json")
        rules.write_text("# Правила, чужая правка\n", encoding="utf-8")
        self.bump(rules)
        job = self.job()
        web.finish_job(job, before, guard_before)
        self.assertEqual(job["outside"], ["config.json", "profile/rules.md"])

    def test_outside_root_ignored(self):
        other = pathlib.Path(tempfile.mkdtemp(prefix="prichal-other-"))
        try:
            (other / "x.txt").write_text("x", encoding="utf-8")
            web.note_own_write(other / "x.txt")
            web.note_own_write(self.tmp / "нет-такого")
            self.assertEqual(web.OWN_WRITES, {})
        finally:
            shutil.rmtree(other, ignore_errors=True)


class GuardCase(TmpRoot):
    """Задача ИИ «идёт»: снимок охраняемых файлов зарегистрирован через guard_begin"""

    def setUp(self):
        super().setUp()
        web.RUNNING_GUARDS.clear()
        web.TAMPERED.clear()
        web._CACHE.clear()

    def tearDown(self):
        web.RUNNING_GUARDS.clear()
        web.TAMPERED.clear()
        web._CACHE.clear()
        super().tearDown()

    def job(self, job_id="t-2"):
        return {"id": job_id, "action": "score", "target": f"inbox/{DAY}/", "date": DAY, "result": ""}

    def foreign_edit(self, path, text):
        # другой размер и mtime заведомо позже: как правка агента
        st = path.stat() if path.exists() else None
        path.write_text(text, encoding="utf-8")
        if st:
            os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 7_000_000_000))


class TestTamperedBeforeOwnWrite(GuardCase):
    """Чужая правка охраняемого файла во время задачи не прячется за последующей записью сервера"""

    def test_foreign_section_then_set_source(self):
        self.write_cfg({"include": "", "exclude": "(?!)", "telegram": {"channels": []}})
        job = self.job()
        before, guard_before = web.guard_begin(job)
        cfg = self.cfg()
        cfg["evil"] = {"use": "rss", "feeds": ["https://example.com/feed"]}
        self.foreign_edit(self.tmp / "config.json", json.dumps(cfg, ensure_ascii=False, indent=1))
        web.set_source({"key": "telegram", "enabled": False})
        self.assertIn("evil", self.cfg())  # сервер чужую секцию не выкидывает, но и не прячет
        web.finish_job(job, before, guard_before)
        self.assertEqual(job["outside"], ["config.json"])
        self.assertEqual(web.RUNNING_GUARDS, {})
        self.assertEqual(web.TAMPERED, {})

    def test_server_edit_alone_not_flagged(self):
        self.write_cfg({"include": "", "exclude": "(?!)", "telegram": {"channels": []}})
        job = self.job()
        before, guard_before = web.guard_begin(job)
        web.set_source({"key": "telegram", "enabled": False})
        web.set_source({"key": "telegram", "enabled": True})  # и вторая своя запись подряд
        web.finish_job(job, before, guard_before)
        self.assertEqual(job["outside"], [])

    def test_other_job_not_flagged(self):
        # задача, начатая уже после чужой правки, за неё не отвечает
        self.write_cfg({"include": "", "exclude": "(?!)", "telegram": {"channels": []}})
        first = self.job("t-a")
        b1, g1 = web.guard_begin(first)
        self.foreign_edit(self.tmp / "config.json", json.dumps({"include": "", "exclude": "(?!)", "telegram": {"channels": ["x"]}}))
        second = self.job("t-b")
        b2, g2 = web.guard_begin(second)
        web.set_source({"key": "telegram", "enabled": False})
        web.finish_job(second, b2, g2)
        web.finish_job(first, b1, g1)
        self.assertEqual(second["outside"], [])
        self.assertEqual(first["outside"], ["config.json"])

    def test_backup_of_tampered_source_flagged(self):
        (self.tmp / "profile").mkdir()
        tpl = self.tmp / lettertpl.TEMPLATE_REL
        tpl.write_text("Здравствуйте! {имя}\n", encoding="utf-8")
        job = self.job()
        before, guard_before = web.guard_begin(job)
        self.foreign_edit(tpl, "Здравствуйте! {имя} и ещё строка от агента\n")
        out = web.save_template({"text": "Добрый день! {имя}"})
        self.assertTrue(out["backup"])
        web.finish_job(job, before, guard_before)
        self.assertEqual(job["outside"], sorted([lettertpl.TEMPLATE_REL, out["backup"]]))

    def test_backup_of_clean_source_not_flagged(self):
        (self.tmp / "profile").mkdir()
        (self.tmp / lettertpl.TEMPLATE_REL).write_text("Здравствуйте! {имя}\n", encoding="utf-8")
        job = self.job()
        before, guard_before = web.guard_begin(job)
        out = web.save_template({"text": "Добрый день! {имя}"})
        self.assertTrue(out["backup"])
        web.finish_job(job, before, guard_before)
        self.assertEqual(job["outside"], [])

    def test_resume_symlink_replaced_not_flagged(self):
        (self.tmp / "profile").mkdir()
        real = self.tmp / "elsewhere.md"
        real.write_text("# Иван Пример\n\nСтарое резюме, достаточно длинное для проверки.\n", encoding="utf-8")
        (self.tmp / "profile" / "resume-short.md").symlink_to(real)
        job = self.job()
        before, guard_before = web.guard_begin(job)
        web.save_resume({"text": "# Иван Пример\n\nНовое резюме, Python и Django, ООО «Ромашка».\n"})
        web.finish_job(job, before, guard_before)
        self.assertEqual(job["outside"], [])


TPL_RULES = """# Правила профиля

## Кто я

Иван Пример, Python-разработчик (Backend), больше 4 лет коммерческой разработки. Казань.

## Контакты и подпись

Telegram: @username, e-mail: name@example.com. Подпись: Иван Пример.

## Что ищу

- Сильные стороны (плюс к баллу): Python, Django, PostgreSQL, Redis.
"""

TPL_RESUME = """# Иван Пример

## Опыт

### ООО «Ромашка», Python-разработчик

- Сервис заказов на Django и DRF для PayFox: ускорил отчёт с 12 до 1,5 секунды.

## Навыки

Python, Django, DRF, PostgreSQL, Redis.
"""

TPL_VACANCY = """# Python-разработчик (Django)

- Тип: вакансия
- Источник: hh
- Компания: ООО «Ромашка»

## Текст вакансии

Ищем разработчика: Python, Django, PostgreSQL, Kafka.
"""


class TestTemplateLetter(GuardCase):
    """web.template_letter: шаблон создаётся сам и не даёт тревоги, утверждение про {совпало} попадает в .facts.json"""

    def setUp(self):
        super().setUp()
        (self.tmp / "profile").mkdir()
        (self.tmp / "profile" / "rules.md").write_text(TPL_RULES, encoding="utf-8")
        (self.tmp / "profile" / "resume-short.md").write_text(TPL_RESUME, encoding="utf-8")
        day = self.tmp / "inbox" / DAY
        day.mkdir(parents=True)
        (day / "hh-1.md").write_text(TPL_VACANCY, encoding="utf-8")
        (day / "index.json").write_text(json.dumps([{"source": "hh", "id": "1", "title": "Python-разработчик (Django)",
                                                     "file": f"inbox/{DAY}/hh-1.md", "section": "hh"}]), encoding="utf-8")

    def letter(self):
        return web.template_letter({"file": f"inbox/{DAY}/hh-1.md"})

    def test_autocreated_template_not_flagged(self):
        job = self.job()
        before, guard_before = web.guard_begin(job)
        self.letter()
        self.assertTrue((self.tmp / lettertpl.TEMPLATE_REL).is_file())
        web.finish_job(job, before, guard_before)
        self.assertEqual(job["outside"], [])

    def test_template_made_by_agent_still_flagged(self):
        job = self.job()
        before, guard_before = web.guard_begin(job)
        # шаблон появился до вызова не от сервера: регистрировать его нельзя
        (self.tmp / lettertpl.TEMPLATE_REL).write_text("Здравствуйте! {имя}. Стек: {совпало}.\n", encoding="utf-8")
        self.letter()
        web.finish_job(job, before, guard_before)
        self.assertEqual(job["outside"], [lettertpl.TEMPLATE_REL])

    def test_matched_claim_in_facts(self):
        out = self.letter()
        letter = (self.tmp / out["letter"]).read_text(encoding="utf-8")
        facts_file = self.tmp / out["letter"].replace(".txt", ".facts.json")
        data = json.loads(facts_file.read_text(encoding="utf-8"))
        claim = next(c for c in data["claims"] if set(c["text"].split(", ")) == {"Python", "Django", "PostgreSQL"})
        self.assertIn(claim["text"], letter)
        self.assertEqual(claim["status"], "confirmed")
        self.assertTrue(claim["source"].startswith("profile/resume-short.md"))
        self.assertEqual(claim["quote"], "Python, Django, DRF, PostgreSQL, Redis.")


class Meddler(dict):
    """Задача, при чтении которой другой поток добавляет новую: так ловим перебор живого словаря"""

    def __getitem__(self, k):
        if not self.get("_done"):
            dict.__setitem__(self, "_done", True)
            web.JOBS["added-" + str(len(web.JOBS))] = {"id": "x", "action": "letter", "status": "done", "target": ""}
        return dict.__getitem__(self, k)


class TestJobsIteration(TmpRoot):
    def test_fetch_state_and_start_fetch(self):
        web.JOBS.clear()
        web.JOBS["a"] = Meddler(id="a", action="letter", status="done", target="")
        st = web.fetch_state()  # без копии: RuntimeError dictionary changed size during iteration
        self.assertEqual(st["running"], "")
        self.write_cfg({"include": "", "exclude": "(?!)", "rss_example_com": {"use": "rss", "feeds": ["https://example.com/feed"]}})
        web.JOBS.clear()
        web.JOBS["a"] = Meddler(id="a", action="letter", status="done", target="")
        FakeThread.calls = []
        with mock.patch.object(web.threading, "Thread", FakeThread), mock.patch.object(web, "fetch_state",
                                                                                     return_value={"enabled": True, "reason": "", "running": ""}):
            job = web.start_fetch({"key": "rss_example_com"})
        self.assertEqual(job["status"], "running")


class TestFilterTestSources(TmpRoot):
    def setUp(self):
        super().setUp()
        day = self.tmp / "inbox" / DAY
        day.mkdir(parents=True)
        (day / "index.json").write_text(json.dumps([
            {"source": "site-example.com", "id": "1", "title": "Python-разработчик", "section": "site_example_com"},
            {"source": "rss-feeds.example.org", "id": "2", "title": "Django developer", "section": "rss_example_org"},
            {"source": "hh", "id": "3", "title": "Python backend", "section": "hh"},
        ]), encoding="utf-8")
        (self.tmp / "state").mkdir()
        seen = {
            "site-example.com:9": {"date": DAY, "status": "filtered", "title": "Senior Python"},
            "site-jobs.example.com:8": {"date": DAY, "status": "filtered", "title": "Python lead"},
            "rss-feeds.example.org:7": {"date": DAY, "status": "filtered", "title": "Python dev"},
            "hh:6": {"date": DAY, "status": "filtered", "title": "Go developer"},
        }
        (self.tmp / "state" / "seen.json").write_text(json.dumps(seen), encoding="utf-8")
        self.cfg_data = {
            "include": "python|go", "exclude": "(?!)",
            "hh": {"queries": []},
            "site_example_com": {"use": "jsonld", "pages": ["https://www.example.com/jobs", "https://jobs.example.com/"],
                                 "filter_include": "python"},
            # лента по ссылке example.org, а после переадресации источник rss-feeds.example.org: имя знает index.json
            "rss_example_org": {"use": "rss", "feeds": ["https://example.org/rss"], "filter_include": "django|python"},
        }

    def test_section_names(self):
        self.assertEqual(srcedit.section_sources("site_example_com", self.cfg_data["site_example_com"]),
                         {"site-example.com", "site-jobs.example.com"})
        self.assertEqual(srcedit.section_sources("rss_example_org", self.cfg_data["rss_example_org"]), {"rss-example.org"})
        self.assertEqual(srcedit.section_sources("hh_msk", {"use": "hh"}), {"hh"})
        self.assertEqual(srcedit.section_sources("tg", {"use": "telegram", "channels": ["job_python"]}), {"tg-job_python"})

    def test_site_section(self):
        r = srcedit.filter_test(self.tmp, self.cfg_data, "python", "(?!)", "site_example_com")
        self.assertEqual((r["total"], r["filtered"], r["filtered_back"]), (1, 2, 2))

    def test_rss_redirect_by_index(self):
        r = srcedit.filter_test(self.tmp, self.cfg_data, "python", "(?!)", "rss_example_org")
        self.assertEqual((r["total"], r["filtered"], r["filtered_back"]), (1, 1, 1))

    def test_global_skips_own_filter_sources(self):
        others = srcedit.own_filter_sources(self.cfg_data)
        self.assertIn("site-example.com", others)
        self.assertNotIn("site_example_com", others)
        r = srcedit.filter_test(self.tmp, self.cfg_data, "python|go", "(?!)")
        # общий фильтр: только hh, отсеянные своих сайтов и лент к нему не относятся
        self.assertEqual((r["total"], r["filtered"], r["filtered_back"]), (1, 1, 1))

    def test_shared_collector_stays_global(self):
        cfg = {"hh": {"queries": []}, "hh_msk": {"use": "hh", "filter_include": "python"}}
        self.assertNotIn("hh", srcedit.own_filter_sources(cfg))
        self.assertIn("hh", srcedit.own_filter_sources({"hh_msk": {"use": "hh", "filter_include": "python"}}))

    def test_shared_source_by_section(self):
        # hh и hh_moscow собирает один сборщик: в index.json источник hh у обеих, различает только секция
        day = self.tmp / "inbox" / DAY
        (day / "index.json").write_text(json.dumps([
            {"source": "hh", "id": "1", "title": "Python backend", "section": "hh"},
            {"source": "hh", "id": "2", "title": "Python Москва", "section": "hh_moscow"},
            {"source": "site-example.com", "id": "3", "title": "Python A", "section": "site_a"},
            {"source": "site-example.com", "id": "4", "title": "Python B", "section": "site_b"},
        ]), encoding="utf-8")
        cfg = {"include": "python", "exclude": "(?!)", "hh": {"queries": []},
               "hh_moscow": {"use": "hh", "filter_include": "python"},
               "site_a": {"use": "jsonld", "pages": ["https://example.com/a"], "filter_include": "python"},
               "site_b": {"use": "jsonld", "pages": ["https://example.com/b"]}}
        for key in ("hh", "hh_moscow", "site_a", "site_b"):
            r = srcedit.filter_test(self.tmp, cfg, "python", "(?!)", key)
            self.assertEqual(r["total"], 1, key)
        # общий фильтр: hh и site_b (без своего filter_include), чужие секции на том же имени не в счёт
        r = srcedit.filter_test(self.tmp, cfg, "python", "(?!)")
        self.assertEqual(r["total"], 2)

    def test_through_web(self):
        self.write_cfg(self.cfg_data)
        r = web.test_filter({"include": "python", "key": "site_example_com"})
        self.assertEqual(r["filtered_back"], 2)


if __name__ == "__main__":
    unittest.main()
