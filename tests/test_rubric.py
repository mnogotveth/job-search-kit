"""Тесты рубрики баллов v1 (scripts/rubric.py). Запуск из корня: python3 -m unittest"""
import contextlib
import io
import json
import pathlib
import sys
import tempfile
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "scripts"))
import rubric  # noqa: E402

W, T = dict(rubric.DEFAULT_WEIGHTS), dict(rubric.DEFAULT_THRESHOLDS)


def rec(skills, level, fmt, salary, domain, caps=None, **kw):
    out = {"file": "inbox/2026-12-14/x.md",
           "axes": {"skills": skills, "level": level, "format": fmt, "salary": salary, "domain": domain}}
    if caps is not None:
        out["caps"] = caps
    out.update(kw)
    return out


class RubricExamples(unittest.TestCase):
    """Четыре примера из текста рубрики"""

    def test_middle_django_remote(self):
        r = rubric.compute(rec(10, 10, 10, None, 8), W, T)
        self.assertEqual(r["base"], 9.78)
        self.assertEqual(r["score"], 9)
        self.assertEqual(r["verdict"], "откликаться")
        self.assertFalse(r["capped"])

    def test_office_moscow_kafka_must(self):
        r = rubric.compute(rec(8, 10, 4, None, 6), W, T)
        self.assertEqual(r["base"], 7.33)
        self.assertEqual(r["score"], 7)
        self.assertEqual(r["verdict"], "откликаться")

    def test_senior_python_go(self):
        r = rubric.compute(rec(4, 6, 4, None, 6), W, T)
        self.assertEqual(r["base"], 4.67)
        self.assertEqual(r["cap"], 6)
        self.assertEqual(r["cap_by"], "skills")
        self.assertEqual(r["score"], 4)
        self.assertEqual(r["verdict"], "мимо")

    def test_qa_wrong_role(self):
        r = rubric.compute(rec(8, 10, 10, None, 6, caps=["wrong_role"]), W, T)
        self.assertLessEqual(r["score"], 2)
        self.assertEqual(r["verdict"], "мимо")
        self.assertEqual(r["cap_by"], "wrong_role")
        self.assertTrue(r["capped"])


class Flags(unittest.TestCase):
    def test_no_text(self):
        r = rubric.compute(rec(10, 10, 10, 10, 10, caps=["no_text"]), W, T)
        self.assertEqual((r["score"], r["cap"], r["cap_by"], r["verdict"]), (6, 6, "no_text", "можно"))

    def test_hard_requirement(self):
        r = rubric.compute(rec(10, 10, 10, 10, 10, caps=["hard_requirement"]), W, T)
        self.assertEqual((r["score"], r["cap"], r["verdict"]), (4, 4, "мимо"))

    def test_wrong_role_never_maybe(self):
        # даже при пороге «можно» 0 вердикт остаётся «мимо»
        r = rubric.compute(rec(10, 10, 10, 10, 10, caps=["wrong_role"]), W, {"go": 7, "maybe": 0})
        self.assertEqual((r["score"], r["verdict"]), (2, "мимо"))

    def test_suspicious(self):
        r = rubric.compute(rec(10, 10, 10, 10, 10, caps=["suspicious"]), W, T)
        self.assertEqual((r["score"], r["verdict"]), (2, "подозрительно"))

    def test_suspicious_beats_stop(self):
        r = rubric.compute(rec(10, 10, 10, 10, 10, caps=["stop", "suspicious"]), W, T)
        self.assertEqual((r["score"], r["verdict"], r["cap_by"]), (0, "подозрительно", "stop"))

    def test_stop(self):
        r = rubric.compute(rec(10, 10, 10, 10, 10, caps=["stop"]), W, T)
        self.assertEqual((r["score"], r["cap"], r["verdict"]), (0, 0, "мимо"))

    def test_lowest_flag_wins(self):
        r = rubric.compute(rec(10, 10, 10, 10, 10, caps=["no_text", "hard_requirement"]), W, T)
        self.assertEqual((r["cap"], r["cap_by"]), (4, "hard_requirement"))

    def test_flag_beats_equal_skills_cap(self):
        r = rubric.compute(rec(2, 10, 10, 10, 10, caps=["hard_requirement"]), W, T)
        self.assertEqual((r["cap"], r["cap_by"]), (4, "hard_requirement"))

    def test_skills_plus_two(self):
        r = rubric.compute(rec(2, 10, 10, 10, 10), W, T)
        self.assertEqual(r["base"], 6.8)
        self.assertEqual((r["cap"], r["cap_by"], r["score"], r["verdict"]), (4, "skills", 4, "мимо"))
        self.assertTrue(r["capped"])

    def test_caps_as_string_and_case(self):
        r = rubric.compute(rec(10, 10, 10, 10, 10, caps=" Stop "), W, T)
        self.assertEqual(r["score"], 0)

    def test_unknown_flag_is_noted(self):
        r = rubric.compute(rec(10, 10, 10, 10, 10, caps=["boss_said_ten"]), W, T)
        self.assertEqual(r["score"], 10)
        self.assertTrue(any("boss_said_ten" in n for n in r["notes"]))
        self.assertFalse(r["capped"])

    def test_no_flags_empty(self):
        r = rubric.compute(rec(10, 10, 10, 10, 10, caps=[]), W, T)
        self.assertEqual((r["score"], r["verdict"], r["flags"]), (10, "откликаться", []))


class Axes(unittest.TestCase):
    def test_normalize(self):
        cases = {0: 0, 2: 2, 10: 10, 7: 6, 9.9: 8, 1: 0, 11: 10, -1: 0, "8": 8, "6,5": 6, 3.0: 2, 8.0: 8}
        for value, want in cases.items():
            self.assertEqual(rubric.normalize_axis(value)[0], want, value)
        self.assertEqual(rubric.normalize_axis(8), (8, ""))
        self.assertIn("не по шкале", rubric.normalize_axis(7)[1])
        for bad in ("abc", True, [], {}, float("nan")):
            value, note = rubric.normalize_axis(bad)
            self.assertIsNone(value)
            self.assertTrue(note)
        for empty in (None, "", "null"):
            self.assertEqual(rubric.normalize_axis(empty), (None, ""))

    def test_fixed_axes_noted_and_used(self):
        r = rubric.compute(rec(9, 7, 10, None, 6), W, T)
        self.assertEqual(r["axes"]["skills"], 8)
        self.assertEqual(r["axes"]["level"], 6)
        self.assertEqual(len(r["notes"]), 2)

    def test_salary_null_not_penalized(self):
        with_null = rubric.compute(rec(8, 8, 8, None, 8), W, T)
        self.assertEqual(with_null["base"], 8.0)
        low = rubric.compute(rec(8, 8, 8, 0, 8), W, T)
        self.assertLess(low["base"], 8.0)
        self.assertEqual(with_null["notes"], [])

    def test_missing_axis_gets_unknown_value(self):
        # пропущенная ось не выпадает из базы (это завышало балл), а берётся как для неизвестного
        r = rubric.compute({"axes": {"skills": 10, "level": 10, "format": 10}}, W, T)
        self.assertEqual(r["axes"]["domain"], 6)
        self.assertEqual(r["base"], 9.56)  # (400+200+200+60)/90
        self.assertTrue(any("домен" in n and "неизвестного" in n for n in r["notes"]))
        self.assertEqual(r["confidence"], "низкая")

    def test_null_and_broken_axes_not_salary(self):
        r = rubric.compute(rec(10, None, 10, None, 10), W, T)
        self.assertEqual(r["axes"]["level"], 8)
        self.assertTrue(any("опыт и грейд" in n and "null бывает только у зарплаты" in n for n in r["notes"]))
        self.assertEqual(r["base"], 9.56)  # (400+160+200+100)/90, а не 10
        r = rubric.compute({"axes": {"skills": "8", "level": "десять", "format": 7.9, "domain": True}}, W, T)
        self.assertEqual((r["axes"]["level"], r["axes"]["format"], r["axes"]["domain"]), (8, 6, 6))
        self.assertEqual(r["base"], 7.33)  # (320+160+120+60)/90
        self.assertEqual(r["score"], 7)
        self.assertEqual(len(r["notes"]), 3)
        self.assertEqual(r["confidence"], "низкая")

    def test_missing_skills_caps_at_four(self):
        r = rubric.compute({"axes": {"level": 10, "format": 10, "salary": 10, "domain": 10}}, W, T)
        self.assertEqual((r["cap"], r["cap_by"], r["score"], r["verdict"]), (4, "no_skills", 4, "мимо"))
        self.assertEqual(r["confidence"], "низкая")

    def test_no_axes_at_all(self):
        for axes in ({}, {"skills": None, "level": "x", "salary": None}):
            r = rubric.compute({"axes": axes}, W, T)
            self.assertEqual((r["score"], r["verdict"]), (0, "мимо"))
            self.assertIn("нет ни одной оси", r["notes"])

    def test_zero_axis_means_flag(self):
        # формат 0 и домен 0 это стоп-фактор, опыт 0 это невыполнимое требование, даже без флага в caps
        r = rubric.compute(rec(10, 10, 0, None, 6), W, T)
        self.assertEqual((r["score"], r["verdict"], r["cap_by"]), (0, "мимо", "stop"))
        self.assertIn("stop", r["flags"])
        self.assertTrue(any("формат и город 0" in n for n in r["notes"]))
        r = rubric.compute(rec(10, 10, 10, None, 0), W, T)
        self.assertEqual((r["score"], r["verdict"]), (0, "мимо"))
        r = rubric.compute(rec(10, 0, 10, 10, 8), W, T)
        self.assertEqual((r["score"], r["verdict"], r["cap_by"]), (4, "мимо", "hard_requirement"))
        r = rubric.compute(rec(4, 0, 10, 10, 6), W, T)  # senior из демо: было 5 «можно»
        self.assertEqual((r["score"], r["verdict"]), (4, "мимо"))
        r = rubric.compute(rec(10, 10, 0, None, 6, caps=["stop"]), W, T)
        self.assertFalse(any("добавлен" in n for n in r["notes"]))  # флаг уже стоит, заметки нет

    def test_caps_dict_and_bad_type(self):
        r = rubric.compute(rec(10, 10, 10, None, 10, caps={"stop": True, "no_text": False}), W, T)
        self.assertEqual((r["flags"], r["verdict"]), (["stop"], "мимо"))
        r = rubric.compute(rec(10, 10, 10, None, 10, caps=5), W, T)
        self.assertIn("caps не список, флаги не учтены", r["notes"])

    def test_no_text_lowers_confidence(self):
        r = rubric.compute(rec(10, 10, 10, None, 10, caps=["no_text"], confidence="высокая"), W, T)
        self.assertEqual(r["confidence"], "низкая")
        r = rubric.compute(rec(10, 10, 10, None, 10, confidence="высокая"), W, T)
        self.assertEqual(r["confidence"], "высокая")

    def test_capped_only_when_cut(self):
        # флаг no_text при базе 5 итог не срезал: «Ограничено» не показываем, флаг идёт отдельной строкой
        r = rubric.compute(rec(6, 4, 4, None, 6, caps=["no_text"]), W, T)
        self.assertFalse(r["capped"])
        self.assertEqual(rubric.flag_lines({}, r), [("no_text", 6, rubric.CAP_TEXT["no_text"])])
        # навыки + 2 ниже потолка флага: флаг виден отдельно, с причиной агента
        row = rec(0, 10, 10, 10, 10, caps=["hard_requirement"], cap_reason="нужен допуск")
        r = rubric.compute(row, W, T)
        self.assertEqual((r["cap_by"], r["capped"]), ("skills", True))
        self.assertEqual(rubric.flag_lines(row, r), [("hard_requirement", 4, "нужен допуск")])
        self.assertIn("навыки 0 из 10", rubric.cap_reason(row, r))

    def test_floor_not_round(self):
        # 7,9 не округляется до 8
        r = rubric.compute(rec(8, 8, 8, None, 6), W, T)
        self.assertEqual(r["base"], 7.78)
        self.assertEqual(r["score"], 7)

    def test_exact_threshold(self):
        r = rubric.compute(rec(6, 8, 8, None, 6), W, T)  # (240+160+160+60)/90 = 6.89
        self.assertEqual((r["score"], r["verdict"]), (6, "можно"))
        r = rubric.compute(rec(6, 6, 4, None, 2), W, T)  # (240+120+80+20)/90 = 5.11
        self.assertEqual((r["score"], r["verdict"]), (5, "можно"))
        r = rubric.compute(rec(4, 6, 4, None, 2), W, T)
        self.assertEqual(r["verdict"], "мимо")


class Weights(unittest.TestCase):
    def test_defaults_without_section(self):
        self.assertEqual(rubric.parse_weights(""), (W, T))
        self.assertEqual(rubric.parse_weights("# Правила\n\n## Что ищу\n\n- Навыки: 99\n"), (W, T))

    def test_example_rules_files(self):
        root = pathlib.Path(__file__).resolve().parent.parent
        for path in ("examples/profile/rules.md", "examples/demo/profile/rules.md"):
            self.assertEqual(rubric.parse_weights((root / path).read_text(encoding="utf-8")), (W, T), path)

    def test_custom(self):
        text = ("## Что ищу\n\n- Зарплата: от 1\n\n## Веса оценки\n\nПояснение: тут текст.\n\n"
                "- Навыки: 50\n- **Опыт и грейд**: 10\n- Формат и город — 30\n- Зарплата: 0\n- домен: 5,5\n"
                "- Откликаться от: 8\n- Можно от: 6\n\n## Факты\n\n- Навыки: 1\n")
        w, t = rubric.parse_weights(text)
        self.assertEqual(w, {"skills": 50, "level": 10, "format": 30, "salary": 0, "domain": 5.5})
        self.assertEqual(t, {"go": 8, "maybe": 6})

    def test_partial_and_bad_values(self):
        w, t = rubric.parse_weights("## Веса оценки\n- Навыки: много\n- Домен: 30\n- Откликаться от: 15\n")
        self.assertEqual(w["skills"], 40)
        self.assertEqual(w["domain"], 30)
        self.assertEqual(t["go"], 7)

    def test_zero_sum_falls_back(self):
        text = "## Веса оценки\n" + "".join(f"- {k}: 0\n" for k in ("Навыки", "Опыт и грейд", "Формат и город", "Зарплата", "Домен"))
        self.assertEqual(rubric.parse_weights(text)[0], W)

    def test_maybe_not_above_go(self):
        _, t = rubric.parse_weights("## Веса оценки\n- Откликаться от: 6\n- Можно от: 8\n")
        self.assertEqual(t, {"go": 6, "maybe": 6})

    def test_weights_change_result(self):
        r = rec(10, 10, 4, None, 6)
        self.assertEqual(rubric.compute(r, W, T)["base"], 8.22)
        w = dict(W, format=0)
        self.assertEqual(rubric.compute(r, w, T)["base"], 9.43)

    def test_thresholds_change_verdict(self):
        r = rec(8, 8, 8, None, 6)  # итог 7
        self.assertEqual(rubric.compute(r, W, {"go": 8, "maybe": 5})["verdict"], "можно")
        self.assertEqual(rubric.compute(r, W, {"go": 7, "maybe": 5})["verdict"], "откликаться")

    def test_all_used_weights_zero(self):
        w = {"skills": 0, "level": 0, "format": 0, "salary": 10, "domain": 0}
        r = rubric.compute(rec(8, 8, 8, None, 8), w, T)
        self.assertEqual(r["base"], 8.0)
        self.assertTrue(any("простое среднее" in n for n in r["notes"]))

    def test_warnings(self):
        warn = []
        w, t = rubric.parse_weights("## Веса оценки\n- Навыки: -10\n- Домен: 1e3\n- Формат: 5000\n- Ерунда: 3\n", warn)
        self.assertEqual((w["skills"], w["domain"], w["format"]), (0, 10, 20))
        self.assertEqual(len(warn), 4)
        self.assertTrue(any("отрицательный" in x for x in warn))
        self.assertTrue(any("не число" in x for x in warn))
        self.assertTrue(any("больше 1000" in x for x in warn))
        self.assertTrue(any("не разобрана" in x for x in warn))
        warn = []
        rubric.parse_weights("## Веса оценки\n- Откликаться от: 6\n- Можно от: 8\n", warn)
        self.assertEqual(len(warn), 1)
        warn = []
        self.assertEqual(rubric.parse_weights(pathlib.Path(__file__).resolve().parent.parent.joinpath(
            "examples/profile/rules.md").read_text(encoding="utf-8"), warn), (W, T))
        self.assertEqual(warn, [])

    def test_loose_syntax(self):
        text = "## Веса оценки (мои)\nНавыки: 60\n- Откликаться от 8\n- Навыки - 10\n"
        w, t = rubric.parse_weights(text)
        self.assertEqual((w["skills"], t["go"]), (60, 8))
        w, _ = rubric.parse_weights("### Веса оценки\n- Домен - 30\n- Зарплата: - -5\n")
        self.assertEqual((w["domain"], w["salary"]), (30, 0))


class ApplyAndTop(unittest.TestCase):
    def test_apply_fields_and_idempotent(self):
        r = rec(10, 10, 10, None, 8, caps=[], why="w")
        rubric.apply(r, W, T)
        for k in ("score", "verdict", "base", "cap", "cap_by", "weights", "rubric"):
            self.assertIn(k, r)
        self.assertEqual(r["rubric"], "v1")
        first = json.dumps(r, ensure_ascii=False)
        rubric.apply(r, W, T)
        self.assertEqual(json.dumps(r, ensure_ascii=False), first)

    def test_apply_keeps_raw_axes(self):
        r = rec(7, 10, 10, None, 8)
        rubric.apply(r, W, T)
        self.assertEqual(r["axes"]["skills"], 7)
        self.assertTrue(r["rubric_notes"])
        snap = json.dumps(r, ensure_ascii=False)
        rubric.apply(r, W, T)
        self.assertEqual(json.dumps(r, ensure_ascii=False), snap)

    def test_apply_overrides_agent_score(self):
        r = rec(4, 6, 4, None, 6, score=9, verdict="откликаться")
        rubric.apply(r, W, T)
        self.assertEqual((r["score"], r["verdict"]), (4, "мимо"))

    def test_old_record_untouched(self):
        old = {"file": "inbox/d/a.md", "score": 8.6, "verdict": "откликаться", "why": "x"}
        snap = dict(old)
        self.assertEqual(rubric.apply(old, W, T), snap)

    def test_top_order_and_limit(self):
        rows = [dict(file=f"inbox/d/{i}.md", verdict="откликаться", score=7 + i % 3, base=7 + i / 10) for i in range(10)]
        rows.append({"file": "inbox/d/m.md", "verdict": "можно", "score": 9})
        rows += [{"file": f"inbox/d/z{i}.md", "verdict": "брать", "score": i} for i in range(7)]
        top, free = rubric.top_lists(rows)
        self.assertEqual(len(top), 8)
        self.assertEqual(top[:3], ["inbox/d/8.md", "inbox/d/5.md", "inbox/d/2.md"])
        self.assertNotIn("inbox/d/m.md", top)
        self.assertEqual(free, [f"inbox/d/z{i}.md" for i in (6, 5, 4, 3, 2)])

    def test_top_skips_duplicates_and_applied(self):
        rows = [dict(rec(10, 10, 10, None, 8), file="a", flags=[]),
                dict(rec(10, 10, 10, None, 8), file="b", flags=["дубль inbox/D/a.md"]),
                dict(rec(10, 10, 10, None, 8), file="c", flags=["Уже откликался"]),
                {"file": "k", "verdict": "брать", "score": 8, "flags": "дубль k2"}]
        for r in rows:
            rubric.apply(r, W, T)
        self.assertEqual(rubric.top_lists(rows), (["a"], []))

    def test_top_keeps_best_when_all_copies_flagged(self):
        # агент помечает дублем каждую копию: одна лучшая всё равно идёт в TOP
        rows = [dict(rec(8, 10, 10, None, 6), file="inbox/D/hh-1.md", flags=["дубль inbox/D/hirehi-2.md"]),
                dict(rec(10, 10, 10, None, 8), file="inbox/D/hirehi-2.md", flags=["дубль hh-1, tg-x-3.md"]),
                dict(rec(10, 10, 10, None, 8), file="inbox/D/tg-x-3.md", flags=["Дубль hh-1"]),
                # уже откликались: пропуск остаётся, даже если вторая копия тоже дубль
                dict(rec(10, 10, 10, None, 8), file="inbox/D/c-1.md", flags=["дубль c-2", "уже откликался"]),
                dict(rec(10, 10, 10, None, 8), file="inbox/D/c-2.md", flags=["дубль c-1"]),
                # дубль вакансии вне файла оценки: пропуск как раньше
                dict(rec(10, 10, 10, None, 8), file="inbox/D/e-1.md", flags=["дубль hh-10"])]
        for r in rows:
            rubric.apply(r, W, T)
        self.assertEqual(rubric.top_lists(rows), (["inbox/D/hirehi-2.md"], []))

    def test_top_mixed_day_ignores_old_records(self):
        # в день со старыми записями без осей TOP рубрики берёт только записи с осями и заказы «брать»
        rows = [{"file": "old", "verdict": "откликаться", "score": 9},
                rubric.apply(dict(rec(10, 10, 10, None, 8), file="new"), W, T),
                {"file": "k", "verdict": "брать", "score": 8}]
        self.assertEqual(rubric.top_lists(rows), (["new"], ["k"]))
        self.assertEqual(rubric.top_lists(rows[:1]), (["old"], []))  # совсем старый файл как раньше

    def test_top_ties_by_base(self):
        rows = [{"file": "a", "verdict": "откликаться", "score": 9, "base": 9.1},
                {"file": "b", "verdict": "откликаться", "score": 9, "base": 9.8}]
        self.assertEqual(rubric.top_lists(rows)[0], ["b", "a"])


class Markdown(unittest.TestCase):
    def setUp(self):
        self.rows = [rubric.apply(rec(10, 10, 10, None, 8, why="хорошо | очень"), W, T),
                     rubric.apply(dict(rec(0, 10, 10, 10, 6), file="inbox/2026-12-14/y.md", why="go"), W, T),
                     {"file": "inbox/2026-12-14/k.md", "score": 8, "verdict": "брать", "why": "заказ"}]
        self.index = {"inbox/2026-12-14/x.md": {"title": "Python", "company": "Ромашка", "url": "https://example.com/x"}}

    def test_markers_replaced_and_rest_kept(self):
        md = ("# Оценка\n\nвступление\n\n<!-- rubric:table -->\nстарое\n<!-- /rubric:table -->\n\n"
              "### Разбор\n- Файл: inbox/2026-12-14/x.md\n\nTOP: [\"old\"]\n\n## Заказы\n\nTOP_FREELANCE: []\n")
        out = rubric.update_md(md, self.rows, self.index)
        self.assertNotIn("старое", out)
        self.assertIn('TOP: ["old"]', out)  # строки агента в старом файле не трогаем
        self.assertIn("### Разбор\n- Файл: inbox/2026-12-14/x.md", out)
        self.assertIn("| 9 | откликаться | Python | Ромашка |", out)
        self.assertIn("хорошо / очень", out)
        self.assertNotIn("заказ |", out)
        self.assertTrue(out.endswith('<!-- rubric:top -->\nTOP: ["inbox/2026-12-14/x.md"]\n'
                                     'TOP_FREELANCE: ["inbox/2026-12-14/k.md"]\n<!-- /rubric:top -->\n'))
        self.assertEqual(out.count("<!-- rubric:top -->"), 1)
        self.assertEqual(rubric.update_md(out, self.rows, self.index), out)

    def test_no_markers_inserts_after_heading(self):
        out = rubric.update_md("# Оценка\n\n### Разбор\n", self.rows, self.index)
        self.assertTrue(out.startswith("# Оценка\n\n<!-- rubric:table -->"))
        self.assertIn("### Разбор", out)
        self.assertEqual(rubric.update_md(out, self.rows, self.index), out)

    def test_empty_md(self):
        out = rubric.update_md("", self.rows, self.index, "Оценка вакансий 2026-12-14")
        self.assertTrue(out.startswith("# Оценка вакансий 2026-12-14\n"))

    def test_table_cells(self):
        table = rubric.table_md(self.rows, self.index)
        self.assertIn("10/10/10/-/8", table)
        self.assertIn("откликаться 1, можно 0, мимо 1", table)
        self.assertIn("inbox/2026-12-14/y.md", table)  # нет в index: ссылка = файл


class Files(unittest.TestCase):
    def test_update_files_cli(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            (root / "digest").mkdir()
            (root / "profile").mkdir()
            (root / "inbox" / "2026-12-14").mkdir(parents=True)
            (root / "profile" / "rules.md").write_text("## Веса оценки\n- Откликаться от: 9\n", encoding="utf-8")
            (root / "inbox" / "2026-12-14" / "index.json").write_text(json.dumps(
                [{"file": "inbox/2026-12-14/x.md", "title": "Роль X", "url": "https://example.com/x"}]), encoding="utf-8")
            data = [rec(8, 10, 10, None, 8), {"file": "inbox/2026-12-14/old.md", "score": 7, "verdict": "откликаться"},
                    {"file": "inbox/2026-12-14/k.md", "score": 8, "verdict": "брать"}]
            js = root / "digest" / "2026-12-14-scores.json"
            md = root / "digest" / "2026-12-14-scores.md"
            js.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                rc = rubric.main([str(js), "--md", str(md)])
            self.assertEqual(rc, 0)
            res = json.loads(js.read_text(encoding="utf-8"))
            self.assertEqual((res[0]["score"], res[0]["verdict"]), (8, "можно"))  # порог 9 из rules.md
            self.assertEqual(res[1], data[1])
            self.assertIn('TOP: []', out.getvalue())  # 8 «можно» по порогу 9, старая запись в TOP рубрики не идёт
            self.assertIn('TOP_FREELANCE: ["inbox/2026-12-14/k.md"]', out.getvalue())
            self.assertIn("Роль X", md.read_text(encoding="utf-8"))
            before = (js.read_text(encoding="utf-8"), md.read_text(encoding="utf-8"))
            with contextlib.redirect_stdout(io.StringIO()):
                rubric.main([str(js), "--md", str(md), "--rules", str(root / "profile" / "rules.md")])
            self.assertEqual((js.read_text(encoding="utf-8"), md.read_text(encoding="utf-8")), before)
            self.assertEqual(sorted(p.name for p in (root / "digest").iterdir()), [js.name, md.name])

    def test_old_file_not_rewritten(self):
        with tempfile.TemporaryDirectory() as tmp:
            js = pathlib.Path(tmp) / "2026-12-05-scores.json"
            md = pathlib.Path(tmp) / "2026-12-05-scores.md"
            raw = '[{"file": "inbox/2026-12-05/a.md", "score": 8.6, "verdict": "откликаться"}]'
            js.write_text(raw, encoding="utf-8")
            md.write_text("# старое\nTOP: []\n", encoding="utf-8")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(rubric.main([str(js), "--md", str(md)]), 0)
            self.assertEqual(js.read_text(encoding="utf-8"), raw)
            self.assertEqual(md.read_text(encoding="utf-8"), "# старое\nTOP: []\n")
            self.assertIn('TOP: ["inbox/2026-12-05/a.md"]', out.getvalue())

    def test_orders_only_md_updated(self):
        # день нового формата, где только заказы: TOP_FREELANCE всё равно попадает в md
        with tempfile.TemporaryDirectory() as tmp:
            js = pathlib.Path(tmp) / "2026-12-14-scores.json"
            md = pathlib.Path(tmp) / "2026-12-14-scores.md"
            raw = '[{"file": "inbox/2026-12-14/kwork-1.md", "score": 8, "verdict": "брать"}]'
            js.write_text(raw, encoding="utf-8")
            md.write_text("# Оценка\n\n<!-- rubric:table -->\n<!-- /rubric:table -->\n", encoding="utf-8")
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(rubric.main([str(js), "--md", str(md)]), 0)
            self.assertEqual(js.read_text(encoding="utf-8"), raw)
            self.assertIn('TOP_FREELANCE: ["inbox/2026-12-14/kwork-1.md"]', md.read_text(encoding="utf-8"))

    def test_legacy_top_kept_after_one_score(self):
        # старый день: TOP выбрал агент; оценка одной вакансии кнопкой его не затирает
        with tempfile.TemporaryDirectory() as tmp:
            js = pathlib.Path(tmp) / "2026-12-05-scores.json"
            md = pathlib.Path(tmp) / "2026-12-05-scores.md"
            legacy = "# Оценка\n\n| 9 | откликаться | a |\n\nTOP: [\"inbox/2026-12-05/a.md\", \"inbox/2026-12-05/b.md\"]\nTOP_FREELANCE: []\n"
            md.write_text(legacy, encoding="utf-8")
            data = [{"file": "inbox/2026-12-05/c.md", "score": 9, "verdict": "откликаться"},
                    dict(rec(10, 10, 10, None, 8), file="inbox/2026-12-05/n.md")]
            js.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            with contextlib.redirect_stdout(io.StringIO()):
                rubric.main([str(js), "--md", str(md)])
            text = md.read_text(encoding="utf-8")
            self.assertIn('TOP: ["inbox/2026-12-05/a.md", "inbox/2026-12-05/b.md"]', text)
            self.assertIn('<!-- rubric:top -->\nTOP: ["inbox/2026-12-05/n.md"]', text)
            self.assertNotIn("c.md", text.split("<!-- rubric:top -->")[1])

    def test_bad_input(self):
        with tempfile.TemporaryDirectory() as tmp:
            js = pathlib.Path(tmp) / "2026-12-14-scores.json"
            js.write_text("{}", encoding="utf-8")
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(rubric.main([str(js)]), 1)
                self.assertEqual(rubric.main([str(js) + ".nope"]), 1)


if __name__ == "__main__":
    unittest.main()
