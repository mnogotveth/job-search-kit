"""Тесты склейки копий: правила сравнения, выбор главной, чистка inbox/, сбор и интерфейс.
Вакансии вымышленные, сеть не нужна. Запуск: python3 -m unittest"""
import contextlib
import io
import json
import pathlib
import shutil
import sys
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import dedup  # noqa: E402
import fetch  # noqa: E402
import web  # noqa: E402


def text(tag, n=100):
    """Связный текст из n уникальных для tag слов"""
    return " ".join(f"{tag}{i}" for i in range(n))


def item(source, id_, title="Python-разработчик", company="Ромашка", **kw):
    return {"source": source, "id": str(id_), "title": title, "company": company, "salary": "не указана",
            "url": f"https://{source}.example.com/{id_}", "kind": "вакансия", **kw}


def doc(source, id_, body, date="2026-12-20", known=False, **kw):
    return dedup.Doc({**item(source, id_, **kw), "file": f"inbox/{date}/{source}-{id_}.md"}, body, date, known)


def ids(groups):
    return sorted(sorted(f"{d.source}-{d.item['id']}" for d in g) for g in groups)


class TestRules(unittest.TestCase):
    def test_cross_platform(self):
        # hirehi переписывает название, но текст тот же
        a, b = doc("hh", 1, text("a")), doc("hirehi", 2, text("a", 90), title="python для складов")
        other = doc("habr", 3, text("b"))
        self.assertEqual(ids(dedup.find_groups([a, b, other])), [["hh-1", "hirehi-2"]])

    def test_half_text_needs_company(self):
        a, b = text("a", 60) + " " + text("b", 40), text("a", 60) + " " + text("c", 40)
        same = [doc("hh", 1, a, company="ПАО «Сбербанк»"), doc("hirehi", 2, b, company="Сбер")]
        alien = [doc("hh", 1, a, company="Ромашка"), doc("hirehi", 2, b, company="Василёк")]
        self.assertEqual(len(dedup.find_groups(same)), 1)
        self.assertEqual(dedup.find_groups(alien), [])

    def test_same_platform_template(self):
        # одна компания, один шаблон, разные вакансии: различает название
        common = text("a", 180)
        a = doc("hirehi", 1, common + " " + text("x", 20), title="Backend – PayPal Integration")
        b = doc("hirehi", 2, common + " " + text("y", 20), title="Backend – Stripe Integration")
        repost = doc("hirehi", 3, common + " " + text("z", 20), title="Backend – Stripe integration")
        self.assertEqual(ids(dedup.find_groups([a, b, repost])), [["hirehi-2", "hirehi-3"]])
        # копия с другой площадки не склеивает их через себя
        bridge = doc("hh", 4, common + " " + text("y", 20), title="Backend")
        self.assertEqual(ids(dedup.find_groups([a, b, bridge])), [["hh-4", "hirehi-2"]])

    def test_same_platform_other_company(self):
        body = text("a", 80)
        a = doc("tg-x", 1, body + " " + text("b", 10), company="", title="Python")
        b = doc("tg-x", 2, body + " " + text("c", 10), company="", title="Python")
        self.assertEqual(len(dedup.find_groups([a, b])), 1)
        a = doc("tg-x", 1, body + " " + text("b", 10), company="Ромашка", title="Python")
        b = doc("tg-x", 2, body + " " + text("c", 10), company="Василёк", title="Python")
        self.assertEqual(dedup.find_groups([a, b]), [])

    def test_teaser(self):
        full = doc("persmarket", 1, text("a"), title="Middle Python Developer", company="Romashka Digital")
        post = "Middle Python Developer | Смотреть вакансию\n\nФормат: удалённо\nКомпания: Romashka Digital\nСвязаться с HR"
        teaser = doc("tg-x", 2, post, title="💼 Middle Python Developer | Смотреть вакансию", company="")
        slash = doc("tg-y", 3, "Откликнуться", title="Middle Python Developer / Romashka Digital", company="")
        self.assertEqual(ids(dedup.find_groups([full, teaser, slash])), [["persmarket-1", "tg-x-2", "tg-y-3"]])
        # две вакансии с таким названием: чей анонс, не узнать
        twin = doc("persmarket", 4, text("b"), title="Middle Python Developer", company="Romashka Digital")
        self.assertEqual(dedup.find_groups([full, twin, teaser]), [])
        # старая вакансия с тем же названием
        old = doc("persmarket", 1, text("a"), date="2026-11-20", title="Middle Python Developer", company="Romashka Digital")
        self.assertEqual(dedup.find_groups([old, teaser]), [])

    def test_teaser_company_in_text(self):
        full = doc("persmarket", 1, text("a"), company="ООО «Яндекс»")
        about = doc("tg-x", 2, "Стек: Python\n\nЯндекс — крупная компания", company="")
        client = doc("tg-x", 3, "Стек: Python\n\nВ нашей студии 140 человек, сотрудничаем с Яндекс", company="")
        self.assertEqual(len(dedup.find_groups([full, about])), 1)
        self.assertEqual(dedup.find_groups([full, client]), [])

    def test_digest_and_kind(self):
        a = doc("tg-x", 1, text("a", 80) + " " + text("b", 20), title="Подборка Python-вакансий", company="")
        b = doc("tg-x", 2, text("a", 80) + " " + text("c", 20), title="Подборка Python-вакансий", company="")
        self.assertEqual(dedup.find_groups([a, b]), [])
        order = doc("flru", 3, text("a"), kind="заказ")
        self.assertEqual(dedup.find_groups([doc("hh", 1, text("a")), order]), [])

    def test_removed_copy_still_guards(self):
        # PayPal уже склеена с главной и убрана: Stripe с той же площадки к главной не приклеится
        common = text("a", 180)
        copies = [{"source": "hirehi", "id": "1", "title": "Backend – PayPal Integration"}]
        main = doc("hh", 4, common + " " + text("x", 20), title="Backend", known=True, copies=copies)
        stripe = doc("hirehi", 2, common + " " + text("y", 20), title="Backend – Stripe Integration")
        repost = doc("hirehi", 3, common + " " + text("x", 20), title="Backend – PayPal integration")
        self.assertEqual(ids(dedup.find_groups([main, stripe, repost])), [["hh-4", "hirehi-3"]])
        # два анонса одного канала с одним названием и компанией: вакансии могут быть разные
        copies = [{"source": "tg-x", "id": "5", "title": "Python-разработчик / Ромашка"}]
        main = doc("hh", 4, common, known=True, copies=copies)
        post = doc("tg-x", 6, "Модернизация legacy", title="Python-разработчик / Ромашка", company="")
        self.assertEqual(dedup.find_groups([main, post]), [])

    def test_known_not_merged(self):
        a, b = doc("hh", 1, text("a"), known=True), doc("hirehi", 2, text("a"), known=True)
        self.assertEqual(dedup.find_groups([a, b]), [])
        new = doc("habr", 3, text("a"))
        self.assertEqual(len(dedup.find_groups([a, b, new])), 1)


class TestMain(unittest.TestCase):
    order = dedup.rank_order({})

    def test_rank(self):
        self.assertEqual(dedup.rank_order({"source_rank": ["hirehi", "tg-good"]})[:3], ["hirehi", "tg-good", "hh"])
        self.assertEqual(dedup.rank_order({"source_rank": "hh"}), list(dedup.DEFAULT_RANK))
        order = ["tg-good", "hh", "telegram"]
        self.assertEqual([dedup.rank(s, order) for s in ("tg-good", "hh", "tg-any", "неведомый")], [0, 1, 2, 3])
        self.assertEqual([dedup.dedup_days(c) for c in ({}, {"dedup_days": 0}, {"dedup_days": "x"})], [30, 0, 30])

    def test_pick(self):
        hh, hirehi = doc("hh", 1, text("a", 90)), doc("hirehi", 2, text("a"))
        self.assertIs(dedup.pick_main([hirehi, hh], self.order), hh)
        self.assertIs(dedup.pick_main([hirehi, hh], ["hirehi", "hh"]), hirehi)
        # огрызок с лучшей площадки полную вакансию не вытесняет
        stub = doc("hh", 1, text("a", 45))
        self.assertIs(dedup.pick_main([hirehi, stub], self.order), hirehi)
        # по вакансии есть письмо или отклик
        self.assertIs(dedup.pick_main([hirehi, hh], self.order, {hirehi.item["file"]}), hirehi)
        # вакансия уже была в ленте
        known = doc("jobtoo", 3, text("a", 45), known=True)
        self.assertIs(dedup.pick_main([hh, known], self.order), known)

    def test_attach(self):
        tg = doc("tg-x", 1, text("a"), title="#middle #удаленка", company="", salary="см. текст")
        pm = doc("persmarket", 2, text("a"), title="Python", company="Ромашка", salary="до 240000 RUB")
        hh = doc("hh", 3, text("a"), title="Питонист", company="Кадры", salary="не указана")
        dedup.attach(tg, [pm, hh], self.order)
        self.assertEqual([c["source"] for c in tg.item["copies"]], ["hh", "persmarket"])
        self.assertEqual((tg.item["title"], tg.item["company"], tg.item["salary"]), ("Питонист", "Кадры", "до 240000 RUB"))
        dedup.attach(tg, [pm], self.order)  # повтор ничего не удваивает
        self.assertEqual(len(tg.item["copies"]), 2)


class DataCase(unittest.TestCase):
    """Временная папка данных"""

    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp(prefix="dedup-test-")).resolve()

    def tearDown(self):
        fetch.ROOT = fetch.CODE_ROOT
        web.set_root(web.CODE_ROOT)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def put(self, date, *rows):
        folder = self.tmp / "inbox" / date
        folder.mkdir(parents=True, exist_ok=True)
        index = []
        for it, body in rows:
            it = {**it, "file": f"inbox/{date}/{it['source']}-{it['id']}.md"}
            (self.tmp / it["file"]).write_text(fetch.render(it, body), encoding="utf-8")
            index.append(it)
        (folder / "index.json").write_text(json.dumps(index, ensure_ascii=False), encoding="utf-8")

    def index(self, date):
        return json.loads((self.tmp / "inbox" / date / "index.json").read_text(encoding="utf-8"))

    def write(self, name, body):
        path = self.tmp / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")


class TestClean(DataCase):
    def clean(self, *args):
        out = io.StringIO()
        with mock.patch.object(sys, "argv", ["dedup.py", "--root", str(self.tmp), *args]), contextlib.redirect_stdout(out):
            dedup.main()
        return out.getvalue()

    def fill(self):
        self.put("2026-12-19", (item("hirehi", 1), text("a")), (item("habr", 5), text("b")))
        self.put("2026-12-20", (item("hh", 2), text("a")), (item("persmarket", 3), text("a")))
        self.write("state/ui.json", json.dumps({"inbox/2026-12-19/hirehi-1.md": {"seen": True, "hidden": True}}))

    def test_show_changes_nothing(self):
        self.fill()
        before = {p: p.read_bytes() for p in self.tmp.rglob("*") if p.is_file()}
        self.assertIn("лишних 2", self.clean())
        self.assertEqual({p: p.read_bytes() for p in self.tmp.rglob("*") if p.is_file()}, before)

    def test_apply(self):
        self.fill()
        self.clean("--apply")
        self.assertEqual([i["id"] for i in self.index("2026-12-19")], ["5"])
        [main] = self.index("2026-12-20")
        self.assertEqual((main["source"], [c["source"] for c in main["copies"]]), ("hh", ["persmarket", "hirehi"]))
        self.assertEqual(sorted(p.name for p in (self.tmp / "inbox").glob("*/*.md")), ["habr-5.md", "hh-2.md"])
        ui = json.loads((self.tmp / "state" / "ui.json").read_text(encoding="utf-8"))
        self.assertEqual(ui, {"inbox/2026-12-20/hh-2.md": {"seen": True, "hidden": True}})
        # всё убранное лежит в копии: файлы вакансий, прежние index.json и ui.json
        [keep] = (self.tmp / "state" / "dups").iterdir()
        self.assertEqual(sorted(p.relative_to(keep).as_posix() for p in keep.rglob("*") if p.is_file()),
                         ["2026-12-19/hirehi-1.md", "2026-12-19/index.json", "2026-12-20/index.json",
                          "2026-12-20/persmarket-3.md", "ui.json"])
        self.assertIn("лишних 0", self.clean())

    def test_letter_and_application_survive(self):
        self.fill()
        self.write("letters/2026-12-20/persmarket-3.txt", "Здравствуйте")
        self.write("letters/2026-12-20/hirehi-1-short.txt", "Привет")
        self.write("tracker.csv", ",".join(web.HEADER) + "\n2026-12-20,Ромашка,Python,hirehi,https://hirehi.example.com/1,,откликнулся,,,,,\n")
        self.clean("--apply")
        # главная та, по которой уже есть письмо или отклик; из таких лучшая площадка
        [main] = self.index("2026-12-20")
        self.assertEqual(main["source"], "persmarket")
        web.set_root(self.tmp)
        row = next(i for i in web.all_items() if i["source"] == "persmarket")
        self.assertEqual(row["status"], "откликнулся")
        self.assertEqual(sorted(row["letters"]), ["letters/2026-12-20/hirehi-1-short.txt", "letters/2026-12-20/persmarket-3.txt"])
        self.assertEqual({c["source"] for c in row["copies"]}, {"hh", "hirehi"})
        # кнопка «Открыть»: пока не откликнулись, лучшая площадка, после отклика та, что в трекере
        self.assertEqual(row["open"], {"source": "hirehi", "url": "https://hirehi.example.com/1"})
        self.assertEqual(web.best_link(main, dedup.rank_order({}))["source"], "hh")
        self.assertEqual(web.best_link(main, ["hirehi", "hh"])["source"], "hirehi")
        [app] = web.applications()
        self.assertEqual((app["file"], len(app["letters"])), ("inbox/2026-12-20/persmarket-3.md", 2))
        # статус из карточки главной меняет ту же строку, а не заводит вторую
        web.update_app({"url": "https://persmarket.example.com/3", "status": "отказ"})
        _, rows = web.read_tracker()
        self.assertEqual([r[6] for r in rows], ["отказ"])


class TestTop(unittest.TestCase):
    def test_removed_copies(self):
        axes = {"skills": 10, "level": 10, "format": 10, "salary": None, "domain": 8}
        rows = {"a": {"file": "a", "axes": axes, "flags": ["дубль b"]}, "b": {"file": "b", "axes": axes, "flags": ["дубль a"]},
                "c": {"file": "c", "axes": axes, "flags": ["уже откликался"]}}
        index = [{"file": "a", "copies": [{"source": "x", "id": "1"}]}, {"file": "c", "copies": [{"source": "x", "id": "2"}]}]
        self.assertEqual(web.day_top(rows, set(), index), {"a"})


class TestFetchCopies(DataCase):
    def run_fetch(self, found, *args, date="2026-12-20", **cfg):
        self.write("config.json", json.dumps({"include": "python", "exclude": "(?!)", "fake": {}, **cfg}))
        out = io.StringIO()
        with mock.patch.object(sys, "argv", ["fetch.py", "--root", str(self.tmp), "--date", date, *args]), \
                mock.patch.object(fetch, "SOURCES", {"fake": (lambda c, log: [dict(i) for i in found], None)}), \
                mock.patch.object(fetch, "DETAILS", {}), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            fetch.main()
        return json.loads(out.getvalue().strip().splitlines()[-1])

    def seen(self):
        return json.loads((self.tmp / "state" / "seen.json").read_text(encoding="utf-8"))

    def test_in_run(self):
        found = [item("hirehi", 1, text=text("a"), salary="100 000 ₽"), item("hh", 2, text=text("a")), item("hh", 3, text=text("b"))]
        res = self.run_fetch(found)
        self.assertEqual((res["new"], res["skipped"]["copies"]), (2, 1))
        rows = {i["id"]: i for i in self.index("2026-12-20")}
        self.assertEqual(sorted(rows), ["2", "3"])
        self.assertEqual([c["url"] for c in rows["2"]["copies"]], ["https://hirehi.example.com/1"])
        self.assertIn("- Зарплата: 100 000 ₽", (self.tmp / rows["2"]["file"]).read_text(encoding="utf-8"))
        self.assertFalse((self.tmp / "inbox/2026-12-20/hirehi-1.md").exists())
        self.assertEqual(self.seen()["hirehi:1"]["of"], "inbox/2026-12-20/hh-2.md")
        self.assertEqual(self.run_fetch(found)["new"], 0)  # копия помечена виденной и второй раз не приходит

    def test_other_day(self):
        self.run_fetch([item("hirehi", 1, text=text("a"))], date="2026-12-18")
        # та же вакансия на площадке лучше: в ленте уже была, поэтому только ссылка
        res = self.run_fetch([item("hh", 2, text=text("a")), item("hh", 3, text=text("b"))])
        self.assertEqual((res["new"], res["skipped"]["copies"]), (1, 1))
        [old] = self.index("2026-12-18")
        self.assertEqual([c["source"] for c in old["copies"]], ["hh"])
        self.assertEqual([i["id"] for i in self.index("2026-12-20")], ["3"])

    def test_same_day_second_run(self):
        self.run_fetch([item("hirehi", 1, text=text("a")), item("hh", 3, text=text("b"))])
        res = self.run_fetch([item("habr", 2, text=text("a"))])
        self.assertEqual(res["new"], 0)
        rows = {i["id"]: i for i in self.index("2026-12-20")}
        self.assertEqual(sorted(rows), ["1", "3"])
        self.assertEqual([c["source"] for c in rows["1"]["copies"]], ["habr"])

    def test_window_off_and_dry_run(self):
        found = [item("hirehi", 1, text=text("a")), item("hh", 2, text=text("a"))]
        self.assertEqual(self.run_fetch(found, "--dry-run")["skipped"]["copies"], 1)
        self.assertFalse((self.tmp / "inbox").exists())
        self.assertEqual(self.run_fetch(found, dedup_days=0)["new"], 2)

    def test_old_window(self):
        self.run_fetch([item("hirehi", 1, text=text("a"))], date="2026-11-01")
        self.assertEqual(self.run_fetch([item("hh", 2, text=text("a"))])["new"], 1)


if __name__ == "__main__":
    unittest.main()
