"""Тесты черновика письма по шаблону (режим «без ИИ»): scripts/lettertpl.py и /api/letter/template.
Данные вымышленные, сеть не нужна. Запуск: python3 -m unittest"""
import json
import pathlib
import re
import shutil
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import lettertpl  # noqa: E402
import web  # noqa: E402

RULES = """# Правила профиля

## Кто я

Иван Пример, Python-разработчик (Backend), middle, больше 4 лет коммерческой разработки. Казань.

## Контакты и подпись

Telegram: @username, e-mail: name@example.com. Подпись: Иван Пример.

## Что ищу

- Сильные стороны (плюс к баллу): Python, Django, PostgreSQL, Redis, Celery.
"""

RESUME = """# Иван Пример

## Опыт

### ООО «Пример», Python-разработчик

- Перевёл отчёты на PostgreSQL и ускорил выгрузку с 30 до 3 секунд.
- Сервис заказов на **Django** и DRF: API для партнёров.
- Очереди на Celery и Redis для фоновых задач.
- Ускорил сборку отчётов: кэш в Redis, время ответа 200 мс.
- Писал документацию.
* Сервис заказов на **Django** и DRF: API для партнёров.

## Навыки

Python, Django, DRF, PostgreSQL, Redis, Celery, Docker.
"""

VACANCY = """# Python-разработчик (Django)

- Тип: вакансия
- Источник: hh
- Ссылка: https://example.com/vacancy/1
- Компания: ООО «Ромашка»
- Зарплата: не указана

## Текст вакансии

Ищем разработчика: Python, Django, PostgreSQL, Redis, Kafka.
"""


class TplCase(unittest.TestCase):
    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp(prefix="prichal-tpl-"))
        (self.tmp / "profile").mkdir()
        (self.tmp / "profile" / "rules.md").write_text(RULES, encoding="utf-8")
        (self.tmp / "profile" / "resume-short.md").write_text(RESUME, encoding="utf-8")
        day = self.tmp / "inbox" / "2026-12-14"
        day.mkdir(parents=True)
        (day / "hh-1.md").write_text(VACANCY, encoding="utf-8")
        (day / "index.json").write_text(json.dumps([{"source": "hh", "id": "1", "title": "Python-разработчик (Django)",
                                                     "file": "inbox/2026-12-14/hh-1.md", "url": "https://example.com/vacancy/1"}]),
                                        encoding="utf-8")
        web.set_root(self.tmp)
        web._CACHE.clear()

    def tearDown(self):
        web.set_root(web.CODE_ROOT)
        web._CACHE.clear()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def build(self, template=None):
        if template is not None:
            (self.tmp / "profile" / "letter-template.md").write_text(template, encoding="utf-8")
        match, _ = web.word_match(self.tmp / "inbox/2026-12-14/hh-1.md", web.profile_skills())
        return lettertpl.build(self.tmp, web.CODE_ROOT, "inbox/2026-12-14/hh-1.md", match, web.profile_skills(),
                               dict(web.TECH_RE), web.parse_rules())


class TestTemplate(TplCase):
    def test_placeholders(self):
        letter, facts, hints, values = self.build()
        self.assertTrue((self.tmp / "profile" / "letter-template.md").exists())  # создан из примера
        self.assertIn("«Python-разработчик (Django)» в ООО «Ромашка»", letter)
        self.assertIn("Меня зовут Иван Пример, я Python-разработчик (Backend), больше 4 лет коммерческой разработки.", letter)
        line = next(ln for ln in letter.splitlines() if ln.startswith("По стеку"))
        self.assertEqual(set(line.split(": ", 1)[1].rstrip(".").split(", ")), {"Python", "Django", "PostgreSQL", "Redis"})
        self.assertIn("Контакты: Telegram: @username, e-mail: name@example.com", letter)
        self.assertTrue(letter.rstrip().endswith("Иван Пример"))
        self.assertNotRegex(letter, r"\{[а-я]+\}")
        self.assertNotRegex(letter, "[—–]")
        self.assertEqual(hints, [])

    def test_facts_verbatim(self):
        letter, facts, hints, _ = self.build()
        self.assertTrue(1 <= len(facts) <= 3)
        resume = RESUME.splitlines()
        for f in facts:
            self.assertIn("- " + f["quote"], resume)  # дословная строка резюме
            self.assertIn(f["line"], letter)
        quotes = [f["quote"] for f in facts]
        self.assertEqual(len(quotes), len(set(quotes)))
        # сначала строки с цифрами
        self.assertTrue(any(ch.isdigit() for ch in quotes[0]))
        self.assertNotIn("Писал документацию.", quotes)
        # разметка из резюме в письмо не попадает, а цитата остаётся дословной
        dj = [f for f in facts if "Django" in f["quote"]]
        if dj:
            self.assertIn("**Django**", dj[0]["quote"])
            self.assertNotIn("**", letter)

    def test_missing_data(self):
        (self.tmp / "profile" / "rules.md").write_text("## Кто я\n\nИван Пример, разработчик.\n\n## Контакты и подпись\n\nне указаны.\n",
                                                       encoding="utf-8")
        (self.tmp / "profile" / "resume-short.md").write_text("# Иван\n\nБез пунктов.\n", encoding="utf-8")
        (self.tmp / "inbox/2026-12-14/hh-1.md").write_text(VACANCY.replace("- Компания: ООО «Ромашка»", "- Компания: не указана"),
                                                          encoding="utf-8")
        web._CACHE.clear()
        letter, facts, hints, _ = self.build()
        self.assertEqual(facts, [])
        self.assertIn("Пишу по вакансии «Python-разработчик (Django)».", letter)  # «в {компания}» убрано аккуратно
        self.assertIn("Меня зовут Иван Пример, я разработчик.", letter)
        self.assertNotIn("Контакты:", letter)
        self.assertNotIn("Из опыта", letter)  # подводка к пустым фактам тоже убрана
        self.assertNotRegex(letter, r"\{|\s,|,\s*\.|\n{3,}")
        text = " ".join(hints)
        for word in ("стаж", "Контакты и подпись", "строк-пунктов", "компания"):
            self.assertIn(word, text)

    def test_fill_rules(self):
        tpl = "А {имя} и {роль}.\nПодводка:\n{факты}\nСтек: {совпало}.\nЯ из {компания}, {стаж}.\n"
        out = lettertpl.fill(tpl, {"имя": "Иван", "роль": "", "факты": "", "совпало": "", "компания": "", "стаж": ""})
        self.assertEqual(out, "А Иван.\n")
        out = lettertpl.fill("Пишу в {компания} по вакансии «{должность}».", {"компания": "", "должность": "Dev"})
        self.assertEqual(out, "Пишу по вакансии «Dev».\n")

    def test_write_and_facts_json(self):
        letter, facts, hints, _ = self.build()
        rel, data = lettertpl.write(self.tmp, "2026-12-15", "hh-1", "вакансия", letter, facts, hints, {})
        self.assertEqual(rel, "letters/2026-12-15/hh-1.txt")
        saved = json.loads((self.tmp / "letters/2026-12-15/hh-1.facts.json").read_text())
        self.assertEqual(saved["generator"], "template")
        self.assertEqual(len(saved["claims"]), len(facts))
        for c in saved["claims"]:
            self.assertEqual(c["status"], "confirmed")
            self.assertTrue(c["source"].startswith("profile/resume-short.md"))
            self.assertIn(c["quote"], RESUME)
            self.assertIn(c["text"], letter)
        rel2, _ = lettertpl.write(self.tmp, "2026-12-15", "hh-1", "вакансия", letter, facts, hints, {})
        self.assertEqual(rel2, "letters/2026-12-15/hh-1-v2.txt")
        rel3, _ = lettertpl.write(self.tmp, "2026-12-15", "kwork-5", "заказ", letter, facts, hints, {})
        self.assertEqual(rel3, "letters/2026-12-15/zakaz-kwork-5.txt")

    def test_style_check(self):
        letter, _, _, _ = self.build("Здравствуйте — это {имя}. Ключевой опыт: {совпало}.\n**{подпись}**\n")
        self.assertNotIn("—", letter)  # тире код меняет сам
        self.assertNotIn("**", letter)
        _, data = lettertpl.write(self.tmp, "2026-12-15", "hh-1", "вакансия", letter, [], [], {})
        self.assertTrue(any("ключевой" in s for s in data["style"]))

    def test_endpoint(self):
        r = web.template_letter({"file": "inbox/2026-12-14/hh-1.md"})
        self.assertTrue(r["letter"].startswith("letters/"))
        self.assertTrue((self.tmp / r["letter"]).exists())
        d = web.letter_detail(r["letter"])
        self.assertEqual(d["facts"]["generator"], "template")
        for bad in ("../../etc/passwd", "profile/rules.md", "inbox/2026-12-14/nope.md", ""):
            with self.assertRaises(ValueError, msg=bad):
                web.template_letter({"file": bad})

    def test_template_save(self):
        st = web.template_state()
        self.assertFalse(st["exists"])
        self.assertIn("{факты}", st["text"])
        r = web.save_template({"text": "Привет, {имя}! {непонятно}"})
        self.assertEqual(r["unknown"], ["непонятно"])
        self.assertTrue(r["exists"])
        for bad in ("", "   ", 5, "x" * 20001):
            with self.assertRaises(ValueError):
                web.save_template({"text": bad})


    def test_template_letter_not_facts(self):
        # заготовки шаблона не подтверждают сами себя: шаблона нет в корпусе проверки фактов
        self.build("Привет! Я делал highload на Kafka. {имя}\n")
        corpus = dict(lettertpl.aitasks.profile_corpus(self.tmp))
        self.assertIn("profile/resume-short.md", corpus)
        self.assertNotIn("profile/letter-template.md", corpus)
        self.assertEqual(lettertpl.aitasks.find_quote(list(corpus.items()), "Я делал highload на Kafka"), "")


class TestStackMatch(TplCase):
    """{совпало} только из строки стека резюме и выбранных фактов, не из rules.md и не из любого упоминания"""

    def test_mentions_are_not_experience(self):
        (self.tmp / "profile" / "rules.md").write_text(RULES + "- Пробелы: Kafka, Go.\n- Стек мечты: Kafka.\n", encoding="utf-8")
        (self.tmp / "profile" / "resume-short.md").write_text(
            RESUME + "\n## Прочее\n\nНа прошлой работе спорил с командой про Kafka.\n", encoding="utf-8")
        web._CACHE.clear()
        match, _ = web.word_match(self.tmp / "inbox/2026-12-14/hh-1.md", web.profile_skills())
        self.assertIn("Kafka", match)  # балл «по словам» его видит
        letter, facts, hints, values = self.build()
        line = next(ln for ln in letter.splitlines() if ln.startswith("По стеку"))
        self.assertNotIn("Kafka", line)
        self.assertEqual(set(values["совпало"].split(", ")), {"Python", "Django", "PostgreSQL", "Redis"})
        rel, data = lettertpl.write(self.tmp, "2026-12-15", "hh-1", "вакансия", letter, facts, hints, {}, values=values)
        claim = data["claims"][0]
        self.assertEqual(claim["text"], values["совпало"])
        self.assertIn(claim["text"], letter)
        self.assertEqual(claim["status"], "confirmed")
        self.assertEqual(claim["quote"], "Python, Django, DRF, PostgreSQL, Redis, Celery, Docker.")
        self.assertTrue(claim["source"].startswith("profile/resume-short.md · Навыки"))

    def test_stack_line_forms(self):
        texts = [("profile/resume-short.md", "# Я\n\n- **Стек**: Python, FastAPI.\nНавыки: Docker\nИзучаю: Kafka\n"
                  "## Technical skills\n\n- Redis\n- Пробелы: Go\n## Опыт\n\n- Писал на Celery.\n")]
        tech = dict(web.TECH_RE)
        self.assertEqual(set(lettertpl.stack_skills(texts, tech)), {"Python", "FastAPI", "Docker", "Redis"})

    def test_numbered_stack_sections(self):
        # «## 2. Ключевые навыки» с тегами по строке (в том числе внутри ```), «## 4. Стек по группам» со строками «Группа: a, b»
        text = ("# Резюме\n\n## 1. Желаемая должность\n\nPython-разработчик\n\n## 2. Ключевые навыки (теги)\n\n```\nPython\n"
                "Django REST Framework\nFastAPI\n```\n\nКаждый тег встречается в тексте опыта ниже, а остальные технологии "
                "стоят в строках про стек у мест работы, поэтому поиск находит их по описанию опыта.\n\n"
                "## 3. О себе\n\nРаботал с Celery и Kafka в одном проекте.\n\n## 4. Стек по группам\n\n"
                "Базы данных: PostgreSQL, SQL\nИнфраструктура: Docker, Linux (systemd)\nЯзык и фреймворки: Python, Django, DRF\n"
                "\n## 5. Опыт\n\n- Писал на Redis.\n")
        lines = [ln for _, ln in lettertpl.stack_lines([("profile/resume-short.md", text)])]
        self.assertIn("Python", lines)
        self.assertIn("FastAPI", lines)
        self.assertIn("Базы данных: PostgreSQL, SQL", lines)
        self.assertIn("Инфраструктура: Docker, Linux (systemd)", lines)
        self.assertFalse(any("`" in ln or "Каждый тег" in ln or "Kafka" in ln for ln in lines))  # ограды и абзац не стек
        skills = set(lettertpl.stack_skills([("profile/resume-short.md", text)], dict(web.TECH_RE)))
        self.assertTrue({"Python", "FastAPI", "PostgreSQL", "Docker", "Django"} <= skills)
        self.assertFalse({"Celery", "Kafka", "Redis"} & skills)

    def test_not_stack_markers(self):
        tech = {"Python": re.compile(r"\bPython\b"), "Django": re.compile(r"\bDjango\b"), "Rust": re.compile(r"\bRust\b"),
                "Kafka": re.compile(r"\bKafka\b"), "ML": re.compile(r"Machine Learning"), "Basic": re.compile(r"HTTP Basic Auth")}
        text = ("# Я\n\nСтек: Python, Django; изучаю Rust\nНавыки: Machine Learning, HTTP Basic Auth\n"
                "Стек: Python (хочу Kafka)\n- Пробелы: Kafka\n")
        lines = [ln for _, ln in lettertpl.stack_lines([("r.md", text)])]
        self.assertIn("Стек: Python, Django", lines)  # кусок до маркера дословный
        self.assertIn("Навыки: Machine Learning, HTTP Basic Auth", lines)
        self.assertNotIn("Стек: Python", lines)  # «Python (хочу Kafka)» один элемент с маркером: выкинут целиком
        self.assertEqual(set(lettertpl.stack_skills([("r.md", text)], tech)), {"Python", "Django", "ML", "Basic"})
        self.assertEqual(lettertpl._cut_not_stack("Пробелы: Go"), "")
        self.assertEqual(lettertpl._cut_not_stack("Не работал с Kafka"), "")
        self.assertEqual(lettertpl._cut_not_stack("Python, Django, хочу Go"), "Python, Django")

    def test_not_stack_items(self):
        cut = lettertpl._cut_not_stack
        # элемент с маркером выкидывается целиком, остальные остаются
        self.assertEqual(cut("Стек: Python, Go (изучаю), Django"), "Стек: Python, Django")
        self.assertEqual(cut("Python; Kafka: не работал; Django"), "Python; Django")
        self.assertEqual(cut("Навыки: Python, Kubernetes (хочу освоить)"), "Навыки: Python")
        self.assertEqual(cut("Python, Rust (осваиваю), Docker"), "Python, Docker")
        self.assertEqual(cut("Python, Kafka (learning)"), "Python")
        self.assertEqual(cut("Python, Kafka: learning"), "Python")
        self.assertEqual(cut("Docker, Linux (systemd, bash)"), "Docker, Linux (systemd, bash)")
        # маркер в префиксе или сразу после «Стек:» относится ко всей строке
        self.assertEqual(cut("Изучаю: Kafka, Go"), "")
        self.assertEqual(cut("Стек: изучаю Kafka, Go"), "")
        self.assertEqual(cut("Learning: Kafka, Go"), "")
        self.assertEqual(cut("Стек: Go (изучаю)"), "")
        # не маркеры
        self.assertEqual(cut("Навыки: Machine Learning, HTTP Basic Auth"), "Навыки: Machine Learning, HTTP Basic Auth")
        tech = {s: re.compile(r"\b%s\b" % s) for s in ("Python", "Django", "Go", "Kafka", "Kubernetes")}
        text = "# Я\n\nСтек: Python, Go (изучаю), Kafka: не работал, Kubernetes (хочу освоить), Django\n"
        self.assertEqual(set(lettertpl.stack_skills([("r.md", text)], tech)), {"Python", "Django"})

    def test_stack_section_closed_by_headings(self):
        tech = {s: re.compile(r"\b%s\b" % s) for s in ("Python", "Django", "Kafka", "Go", "RabbitMQ", "Redis")}
        text = "## Навыки\n- Python, Django\n### Изучаю\n- Kafka, Go\n### Пробелы\nRabbitMQ\n"
        self.assertEqual(set(lettertpl.stack_skills([("r.md", text)], tech)), {"Python", "Django"})
        for head in ("### Хочу", "### Планирую", "### Не работал", "### Gaps", "### Learning", "## Навыки, которые изучаю",
                     "### Backend", "#### Прочее", "# Опыт"):
            text = "## Навыки\n- Python, Django\n" + head + "\n- Kafka, Go\n"
            self.assertEqual(set(lettertpl.stack_skills([("r.md", text)], tech)), {"Python", "Django"}, head)
        # подзаголовок про стек раздел продолжает
        text = "## Навыки\n- Python\n### Стек бэкенда\n- Django, Redis\n## Опыт\n- Kafka, Go\n"
        self.assertEqual(set(lettertpl.stack_skills([("r.md", text)], tech)), {"Python", "Django", "Redis"})

    def test_facts_only_skills_unconfirmed(self):
        (self.tmp / "profile" / "resume-short.md").write_text(
            "# Я\n\n## Навыки\n\nPython, Django\n\n## Опыт\n\n- Очереди на Celery и Redis для фоновых задач.\n", encoding="utf-8")
        web._CACHE.clear()
        letter, facts, hints, values = self.build()
        self.assertEqual(values["совпало"], "Python, Django, Redis")  # сначала навыки из строк стека
        _, data = lettertpl.write(self.tmp, "2026-12-15", "hh-1", "вакансия", letter, facts, hints, {}, values=values)
        stack = [c for c in data["claims"] if c["text"] in ("Python, Django", "Redis")]
        self.assertEqual(len(stack), 2)
        self.assertEqual(stack[0], {"text": "Python, Django", "status": "confirmed", "quote": "Python, Django",
                                    "source": stack[0]["source"]})
        self.assertTrue(stack[0]["source"].startswith("profile/resume-short.md · Навыки"))
        self.assertEqual(stack[1]["status"], "unconfirmed")
        self.assertEqual(stack[1]["quote"], "")
        self.assertIn("строк-фактов", stack[1]["note"])
        for c in stack:
            self.assertIn(c["text"], letter)

    def test_no_stack_line(self):
        (self.tmp / "profile" / "resume-short.md").write_text(RESUME.split("## Навыки")[0], encoding="utf-8")
        letter, facts, hints, values = self.build()
        # остаются только навыки из выбранных строк-фактов
        from_facts = {s for f in facts for s in f["skills"]}
        self.assertTrue(values["совпало"])
        self.assertTrue(set(values["совпало"].split(", ")) <= from_facts)
        self.assertTrue(any("строки стека" in h for h in hints))
        _, data = lettertpl.write(self.tmp, "2026-12-15", "hh-1", "вакансия", letter, facts, hints, {}, values=values)
        claim = data["claims"][0]
        self.assertEqual(claim["status"], "unconfirmed")
        self.assertIn("строки стека", claim["note"])

    def test_write_without_values(self):
        # старый вызов write() без values не падает, утверждения про стек просто нет
        letter, facts, hints, _ = self.build()
        _, data = lettertpl.write(self.tmp, "2026-12-15", "hh-1", "вакансия", letter, facts, hints, {})
        self.assertEqual(len(data["claims"]), len(facts))


class TestFactFilters(TplCase):
    def test_numbers_whitelist(self):
        rules = RULES + "\n## Цифры\n\n- с 30 до 3 секунд;\n- 4 210 запросов, с 12 до 1,5 секунды.\n"
        (self.tmp / "profile" / "rules.md").write_text(rules, encoding="utf-8")
        letter, facts, hints, _ = self.build()
        quotes = [f["quote"] for f in facts]
        self.assertIn("Перевёл отчёты на PostgreSQL и ускорил выгрузку с 30 до 3 секунд.", quotes)
        self.assertNotIn("Ускорил сборку отчётов: кэш в Redis, время ответа 200 мс.", quotes)  # 200 нет в «Цифрах»
        self.assertNotIn("200", letter)
        self.assertTrue(any("Цифры" in h for h in hints))
        allowed = lettertpl.allowed_numbers(rules)
        self.assertEqual(lettertpl.fact_problem("Отчёты: 4210 запросов, с 12 до 1.5 секунды на Django", allowed, []), "")
        self.assertEqual(lettertpl.fact_problem("Отчёты: 4 210 запросов, с 12 до 1,5 секунды на Django", allowed, []), "")
        self.assertEqual(lettertpl.fact_problem("Убрал N+1 и перенёс файлы в S3 на Django", allowed, []), "")
        self.assertIn("Цифры", lettertpl.fact_problem("Сделал 15 интеграций на Django", allowed, []))
        # без раздела «Цифры» числа не проверяются
        self.assertIsNone(lettertpl.allowed_numbers(RULES))
        self.assertEqual(lettertpl.fact_problem("Сделал 15 интеграций на Django", None, []), "")

    def test_versions_are_not_numbers(self):
        allowed = lettertpl.allowed_numbers("## Цифры\n\n- с 12 до 1,5 секунды.\n")
        for line in ("Бот на aiogram 3 и Django 5, ускорил с 12 до 1,5 секунды", "Перевёл сервис на Python 3.11 и SQLAlchemy 2.0",
                     "Модели на Pydantic 2, Django 4.2 LTS"):
            self.assertEqual(lettertpl.fact_problem(line, allowed, []), "", line)
        self.assertEqual(lettertpl.numbers("Python 3.11, Django 5, aiogram 3"), [])
        # метрика после латинского слова и большие числа версией не считаются
        self.assertIn("Цифры", lettertpl.fact_problem("Кэш в Redis 10 мс на Django", allowed, []))
        self.assertIn("Цифры", lettertpl.fact_problem("Ускорил API 2 раза на Django", allowed, []))
        self.assertIn("Цифры", lettertpl.fact_problem("Обработал Django 500 заказов", allowed, []))

    def test_version_only_for_known_tech(self):
        allowed = lettertpl.allowed_numbers("## Цифры\n\n- с 12 до 1,5 секунды.\n")
        for line in ("Подключил 40 партнёров к API на Django", "API 15 банков на Django", "Celery 30 воркеров на Django",
                     "Сервис Foobar 7 на Django", "Сделал Redis 3 кластера на Django"):
            self.assertIn("Цифры", lettertpl.fact_problem(line, allowed, []), line)
        for line in ("Бот на aiogram 3 и Django 5", "Сервис на Foobar 2.0 и Django", "Перевёл на Python 3.11",
                     "Django 4.2 LTS и Pydantic 2"):
            self.assertEqual(lettertpl.fact_problem(line, allowed, []), "", line)
        self.assertEqual(lettertpl.numbers("API 15 банков, Celery 30 воркеров"), ["15", "30"])
        self.assertEqual(lettertpl.numbers("Django 5, aiogram 3 и Foobar 2.0"), [])

    def test_long_line_shortened(self):
        first = "Перевёл отчёты ООО «Ромашка» на Django и PostgreSQL, выгрузка ускорилась с 30 до 3 секунд."
        long_line = first + " " + "Дальше подробное описание задачи и всех её этапов по шагам. " * 5
        self.assertGreater(len(long_line), lettertpl.MAX_FACT_LEN)
        (self.tmp / "profile" / "resume-short.md").write_text("# Я\n\n- " + long_line.strip() + "\n", encoding="utf-8")
        letter, facts, hints, _ = self.build()
        self.assertEqual(len(facts), 1)
        q = facts[0]["quote"]
        self.assertTrue(long_line.startswith(q))  # дословное начало строки
        self.assertLessEqual(len(q), lettertpl.MAX_FACT_LEN)
        self.assertTrue(q.startswith(first) and q.endswith("."))  # целые предложения
        self.assertIn(facts[0]["line"], letter)
        _, data = lettertpl.write(self.tmp, "2026-12-15", "hh-1", "вакансия", letter, facts, hints, {})
        self.assertEqual(data["claims"][0]["status"], "confirmed")  # обрезанная цитата находится в резюме

    def test_shorten_word_boundary(self):
        # первое предложение длиннее лимита: режем по последней запятой, повисший предлог убираем
        line = "Сделал сервис заказов на Django, " + ", ".join("модуль номер %s для партнёров" % w for w in "абвгдежзиклмнопр") + " и ещё"
        q = lettertpl.shorten(line)
        self.assertTrue(line.startswith(q))
        self.assertLessEqual(len(q), lettertpl.MAX_FACT_LEN)
        self.assertRegex(q, r"партнёров$")
        words = "Сделал " + "очень длинную штуку без точек и запятых " * 10
        q = lettertpl.shorten(words)
        self.assertTrue(words.startswith(q))
        self.assertLessEqual(len(q), lettertpl.MAX_FACT_LEN)
        self.assertFalse(re.search(r"\s(?:и|без)$", q))
        # обрыв внутри скобок: режем перед скобкой
        paren = "Сервис отчётов на Django и PostgreSQL для отдела продаж " + "(" + "очень длинное пояснение " * 15 + ")"
        self.assertEqual(lettertpl.shorten(paren), "Сервис отчётов на Django и PostgreSQL для отдела продаж")
        self.assertEqual(lettertpl.shorten("Коротко."), "Коротко.")

    def test_shorten_keeps_numbers(self):
        pad = "Сделал сервис заказов на Django для отдела продаж и склада"
        # граница попала внутрь «4 210»: отступаем к запятой
        line = pad + ", " + "x" * 150 + " 4 210 запросов в минуту на пике нагрузки"
        q = lettertpl.shorten(line, line.index("210") + 1)
        self.assertTrue(line.startswith(q))
        self.assertNotRegex(q, r"\d$")
        self.assertEqual(q, pad)
        # «с 30» без «до 3»: отступаем к запятой перед ним
        line = pad + ", ускорил выгрузку отчётов с 30 до 3 секунд и ещё много всего про очереди"
        q = lettertpl.shorten(line, line.index(" до 3") + 1)
        self.assertEqual(q, pad)
        # отступать некуда: строку не берём
        line = "Ускорил выгрузку отчётов на Django и PostgreSQL с 30 до 3 секунд и ещё много всего"
        self.assertEqual(lettertpl.shorten(line, line.index(" до 3") + 1), "")
        line = "Обработал на Django 4 210 запросов в секунду и ещё много всего про очереди"
        self.assertEqual(lettertpl.shorten(line, line.index("210") + 1), "")
        # «с 30 до 3» целиком остаётся
        line = "Ускорил выгрузку с 30 до 3 секунд на Django и PostgreSQL, " + "дальше подробности про отчёты " * 10
        self.assertTrue(lettertpl.shorten(line).startswith("Ускорил выгрузку с 30 до 3 секунд"))

    def test_uncuttable_line_skipped(self):
        # граница обрезки (MAX_FACT_LEN) попадает между «с 30» и «до 3», запятых нет
        start = "Ускорил выгрузку отчётов на Django"
        while len(start + " с 30") < lettertpl.MAX_FACT_LEN - 2:
            start += " а"
        line = start + " с 30 до 3 секунд и переписал всё про очереди и кэш"
        (self.tmp / "profile" / "resume-short.md").write_text("# Я\n\n- " + line.strip() + "\n", encoding="utf-8")
        letter, facts, hints, _ = self.build()
        self.assertEqual(facts, [])
        self.assertNotIn("30", letter)
        text = " ".join(hints)
        self.assertIn("длинная строка", text)
        self.assertNotIn("«Цифры»", text)

    def test_long_resume_only_if_needed(self):
        long_resume = "# Подробно\n\n- Redis, Django, PostgreSQL и Python: ускорил API отчётов втрое.\n"
        (self.tmp / "profile" / "resume-long.md").write_text(long_resume, encoding="utf-8")
        _, facts, _, _ = self.build()
        self.assertEqual(len(facts), 3)
        self.assertTrue(all(f["file"] == "profile/resume-short.md" for f in facts))  # из короткого хватило трёх
        (self.tmp / "profile" / "resume-short.md").write_text("# Я\n\n- Сервис заказов на Django и DRF: API для партнёров.\n",
                                                             encoding="utf-8")
        _, facts, _, _ = self.build()
        self.assertEqual([f["file"] for f in facts], ["profile/resume-short.md", "profile/resume-long.md"])

    def test_notes_skipped(self):
        (self.tmp / "profile" / "resume-short.md").write_text(
            "# Я\n\n- LinkedIn Headline: Python Backend Engineer, Django, PostgreSQL, Redis\n"
            "- Второе резюме под Django и Redis не делать, пока нет боевого кейса.\n"
            "- Summary: Python и Django, PostgreSQL\n- TODO дописать кейс про Redis и Django\n"
            "- Telegram: @username, бот на Python\n- В письмах про PostgreSQL не писать подробно.\n"
            "- Вариант для PDF: Django, Redis, PostgreSQL.\n- Сервис заказов на Django и DRF: API для партнёров.\n", encoding="utf-8")
        letter, facts, hints, _ = self.build()
        self.assertEqual([f["quote"] for f in facts], ["Сервис заказов на Django и DRF: API для партнёров."])
        self.assertTrue(any("заметка" in h for h in hints))
        for ok in ("Перевёл сервис на Django и настроил Celery.", "Celery: событийный движок рассылок на Django.",
                   "Сделал вход через Telegram Mini App на Django."):
            self.assertEqual(lettertpl.note_problem(ok), "", ok)

    def test_all_filtered_hint(self):
        (self.tmp / "profile" / "rules.md").write_text(RULES + "\n## Цифры\n\n- с 12 до 1,5 секунды.\n", encoding="utf-8")
        (self.tmp / "profile" / "resume-short.md").write_text(
            "# Я\n\n- Ускорил выгрузку на PostgreSQL с 30 до 3 секунд.\n- Сделал 15 интеграций на Django.\n", encoding="utf-8")
        letter, facts, hints, _ = self.build()
        self.assertEqual(facts, [])
        text = " ".join(hints)
        self.assertIn("отсеяны фильтрами", text)
        self.assertIn("Цифры", text)
        self.assertNotIn("нет строк-пунктов", text)
        self.assertEqual(sum("Пропущено" in h or "пропущено" in h for h in hints), 1)
        self.assertNotIn("«NDA»", text)  # отсеяно только по цифрам: про NDA не советуем

    def test_only_notes_hint(self):
        (self.tmp / "profile" / "resume-short.md").write_text(
            "# Я\n\n- TODO дописать кейс про Redis и Django\n- Summary: Python и Django, PostgreSQL\n", encoding="utf-8")
        letter, facts, hints, _ = self.build()
        self.assertEqual(facts, [])
        text = " ".join(hints)
        self.assertIn("отсеяны фильтрами", text)
        self.assertIn("заметка", text)
        self.assertNotIn("Цифры", text)
        self.assertNotIn("NDA", text)
        self.assertIn("допишите достижения", text)

    def test_meta_bullets_skipped(self):
        (self.tmp / "profile" / "resume-short.md").write_text(
            "# Я\n\n- Должность: Python-разработчик (Django).\n- Стек: Python, Django, PostgreSQL, Redis.\n"
            "- Сервис заказов на Django и DRF: API для партнёров.\n", encoding="utf-8")
        _, facts, _, _ = self.build()
        self.assertEqual([f["quote"] for f in facts], ["Сервис заказов на Django и DRF: API для партнёров."])

    def test_nda(self):
        rules = RULES + ("\n## NDA\n\nВ письмах нет: сумм денег, названий контрагентов и провайдеров (PayFox, Zorro и т.п.), "
                         "номеров задач SD и PR, клиента «Ромашка Плюс». Название Acme Exchange упоминать можно.\n")
        names = lettertpl.nda_names(rules)
        self.assertEqual(set(names), {"PayFox", "Zorro", "Ромашка Плюс"})
        (self.tmp / "profile" / "rules.md").write_text(rules, encoding="utf-8")
        (self.tmp / "profile" / "resume-short.md").write_text(
            RESUME + "\n## Ещё\n\n- Интеграция с Zorro на Django и Celery: выплаты партнёрам.\n"
            "- Перенёс PayFox на очереди Celery и Redis.\n- Отчёты для «Ромашка плюс» на Django и PostgreSQL.\n"
            "- Acme Exchange: CRM на Django и PostgreSQL, 50 PR.\n", encoding="utf-8")
        letter, facts, hints, values = self.build()
        for word in ("Zorro", "PayFox", "Ромашка плюс"):
            self.assertNotIn(word, letter)
        self.assertTrue(any("NDA" in h for h in hints))
        self.assertEqual(lettertpl.fact_problem("Acme Exchange: CRM на Django и PostgreSQL, 50 PR.", None, names), "")
        # в .facts.json строка, не прошедшая фильтр, не confirmed (даже если её передали в write)
        bad = {"line": "Интеграция с Zorro на Django и Celery: выплаты партнёрам.",
               "quote": "Интеграция с Zorro на Django и Celery: выплаты партнёрам.", "file": "profile/resume-short.md", "skills": ["Django"]}
        _, data = lettertpl.write(self.tmp, "2026-12-15", "hh-1", "вакансия", letter, facts + [bad], hints, {}, values=values)
        last = data["claims"][-1]
        self.assertEqual(last["status"], "unconfirmed")
        self.assertIn("NDA", last["note"])
        self.assertTrue(all(c["status"] == "confirmed" for c in data["claims"][:-1]))

    def test_nda_permission_scope(self):
        def names(text):
            return set(lettertpl.nda_names("## NDA\n\n" + text + "\n"))
        self.assertEqual(names("Названия провайдеров (PayFox, Zorro) упоминать не разрешено."), {"PayFox", "Zorro"})
        self.assertEqual(names("Не упоминать без разрешения: PayFox, Zorro."), {"PayFox", "Zorro"})
        self.assertEqual(names("Нельзя называть провайдеров (PayFox, Zorro), а Acme Corp можно."), {"PayFox", "Zorro"})
        self.assertEqual(names("Название Acme Corp упоминать можно."), set())
        self.assertEqual(names("Можно: Acme, Beta. Нельзя: PayFox."), {"PayFox"})
        # если название есть и в запрете, запрет важнее
        self.assertEqual(names("Нет: PayFox. Название PayFox в шапке можно."), {"PayFox"})
        # «можно» с отрицанием или оговоркой в той же части это запрет
        self.assertEqual(names("Названия (PayFox, Zorro) можно не указывать."), {"PayFox", "Zorro"})
        self.assertEqual(names("Названия PayFox и Zorro упоминать не всегда можно."), {"PayFox", "Zorro"})
        self.assertEqual(names("PayFox: только если разрешено письменно."), {"PayFox"})
        self.assertEqual(names("PayFox упоминать можно только с согласия заказчика"), {"PayFox"})
        self.assertEqual(names("Название Acme Corp разрешено, а PayFox без разрешения нельзя."), {"PayFox"})


class TestStazh(unittest.TestCase):
    def who(self, line, facts=""):
        return "## Кто я\n\n" + line + "\n" + ("\n## Факты\n\n" + facts + "\n" if facts else "")

    def test_forms(self):
        self.assertEqual(lettertpl.find_stazh(self.who("Иван, Python-разработчик. Стаж коммерческой разработки: «больше 4 лет».")),
                         "больше 4 лет")
        self.assertEqual(lettertpl.find_stazh(self.who("Иван, разработчик, опыт 3 года (Django, FastAPI). Казань.")), "3 года")
        self.assertEqual(lettertpl.find_stazh(self.who("Иван, разработчик, в разработке с 2021 года. Казань.")), "")
        self.assertEqual(lettertpl.find_stazh(self.who("Иван, больше 4 лет коммерческой разработки. Казань.")),
                         "больше 4 лет коммерческой разработки")
        # форма «Стаж: «X»» из «Факты» важнее «N лет» в «Кто я»
        self.assertEqual(lettertpl.find_stazh(self.who("Иван, в разработке с 2021 года.",
                                                       "- Стаж коммерческой разработки: «около 3 лет».")), "около 3 лет")
        self.assertEqual(lettertpl.find_stazh(self.who("Иван.", "- Стаж: 2021 года.")), "")

    def test_age_is_not_stazh(self):
        self.assertEqual(lettertpl.find_stazh(self.who("Мне 27 лет, люблю горы.")), "")
        self.assertEqual(lettertpl.find_stazh(self.who("Иван, 27 лет, Python-разработчик. Казань.")), "")
        self.assertEqual(lettertpl.find_stazh(self.who("Мне 27 лет, работаю разработчиком 3 года.")), "3 года")
        self.assertEqual(lettertpl.find_stazh(self.who("Иван, 5 лет в разработке. Казань.")), "5 лет в разработке")
        self.assertEqual(lettertpl.find_stazh(self.who("Иван, опыт 4,5 года на Django.")), "4,5 года на Django")

    def test_stazh_context_words(self):
        self.assertEqual(lettertpl.find_stazh(self.who("Иван, Python-разработчик 5 лет.")), "5 лет")
        self.assertEqual(lettertpl.find_stazh(self.who("Иван, backend-разработчик, 6 лет в IT.")), "6 лет")
        self.assertEqual(lettertpl.find_stazh(self.who("Иван, 6 лет в ИТ.")), "6 лет")
        self.assertEqual(lettertpl.find_stazh(self.who("Иван, 3 года пишу на Python.")), "3 года")
        self.assertEqual(lettertpl.find_stazh(self.who("Иван, 2 года работал с Django.")), "2 года")
        self.assertEqual(lettertpl.find_stazh(self.who("Мне 27 лет, люблю горы.")), "")

    def test_stazh_word_whole(self):
        self.assertEqual(lettertpl.find_stazh(self.who("Иван.", "- Стажировка в 2021: «3 месяца».")), "")
        self.assertEqual(lettertpl.find_stazh(self.who("Иван.", "- О стажировках: «2 года назад».")), "")
        self.assertEqual(lettertpl.find_stazh(self.who("Иван.", "- Стаж работы: «около 2 лет».")), "около 2 лет")

    def test_balance(self):
        self.assertEqual(lettertpl.balance("больше 4 лет»"), "больше 4 лет")
        self.assertEqual(lettertpl.balance("3 года (Django"), "3 года Django")
        self.assertEqual(lettertpl.balance("«около 3 лет» (middle)"), "«около 3 лет» (middle)")

    def test_in_letter(self):
        rules = RULES.replace("middle, больше 4 лет коммерческой разработки", "middle. Стаж коммерческой разработки: «больше 4 лет»")
        letter = lettertpl.fill("Я {роль}, {стаж}.", lettertpl.profile_data(rules, {"role_only": "разработчик"}))
        self.assertEqual(letter, "Я разработчик, больше 4 лет.\n")

if __name__ == "__main__":
    unittest.main()


class TestFinalHeuristics(unittest.TestCase):
    def test_marker_opening_list_drops_rest(self):
        cut = lettertpl._cut_not_stack
        self.assertEqual(cut("Стек: Python; изучаю: Kafka, Go"), "Стек: Python")
        self.assertEqual(cut("Стек: Python, Django. Изучаю Kafka, Go"), "Стек: Python")
        self.assertEqual(cut("Навыки: Python, Django, планирую Go, Rust"), "Навыки: Python, Django")
        self.assertEqual(cut("Сейчас изучаю Kafka, Go"), "")
        self.assertEqual(cut("Стек: Python, Kubernetes (хочу освоить), Django"), "Стек: Python, Django")
        self.assertEqual(cut("Стек: Python, Go (изучаю), Django"), "Стек: Python, Django")

    def test_shorten_keeps_metric_whole(self):
        for q in ("Ускорил выгрузку отчётов для отдела продаж, переписав тяжёлые запросы к базе с 12 до 1,5 секунды "
                  "и убрав лишние обращения к внешнему сервису, который отвечал медленно",
                  "Сократил число подключений к базе данных с ~410 до ~30 в минуту, перенастроив пул соединений "
                  "в воркерах и убрав лишние переподключения после каждого запроса"):
            for lim in range(40, len(q)):
                out = lettertpl.shorten(q, lim)
                self.assertTrue(q.startswith(out))
                if re.search(r"(?<![а-яё])с\s*[~≈]?\s*\d", out):
                    self.assertRegex(out, r"до\s*[~≈]?\s*\d", (lim, out))
                self.assertNotRegex(out, r"(?<![а-яё])до\s*$")

    def test_nda_hedged_permission_is_prohibition(self):
        for sent in ("Zorro упоминать можно, но не в письмах.", "PayFox можно упоминать только в устной беседе.",
                     "PayFox: можно лишь при согласовании."):
            names = lettertpl.nda_names("## NDA\n\n" + sent + "\n")
            self.assertTrue(set(names) & {"Zorro", "PayFox"}, sent)
        self.assertEqual(lettertpl.nda_names("## NDA\n\nНазвание Acme Corp упоминать можно.\n"), [])

