"""Рубрика баллов v1: итог вакансии считает код, а не агент.

Агент vacancy-scorer ставит пять осей (навыки, опыт и грейд, формат и город, зарплата, домен)
по уровням 0, 2, 4, 6, 8, 10 и флаги потолков. Здесь из них получается балл и вердикт:

    база  = сумма(вес * ось) / сумма весов, только по осям не null
    итог  = округление вниз от min(база, навыки + 2, потолки флагов)

Веса и пороги вердикта берутся из раздела «## Веса оценки» в profile/rules.md.

Запуск:
    python3 scripts/rubric.py digest/<дата>-scores.json [--rules profile/rules.md] [--md digest/<дата>-scores.md]

Дописывает в каждую запись с axes поля score, verdict, base, cap, cap_by, weights, rubric
(повторный запуск ничего не меняет), записи без axes (старые и фриланс-заказы) не трогает.
С --md вставляет таблицу между маркерами <!-- rubric:table --> и <!-- /rubric:table -->
и строки TOP в конце файла между <!-- rubric:top --> и <!-- /rubric:top -->, разборы агента
и строки TOP, написанные агентом в старых файлах, не трогает. В TOP не попадают дубли
и «уже откликался» (по полю flags); если все копии вакансии помечены дублями друг друга,
в TOP идёт лучшая из них.
Печатает строки TOP: [...] и TOP_FREELANCE: [...] для оркестратора.
Только стандартная библиотека, совместимо с Python 3.9.
"""
import argparse
import json
import math
import os
import pathlib
import re
import sys
import tempfile

RUBRIC = "v1"
AXES = ("skills", "level", "format", "salary", "domain")
AXIS_LABELS = {"skills": "Навыки", "level": "Опыт и грейд", "format": "Формат и город",
               "salary": "Зарплата", "domain": "Домен"}
DEFAULT_WEIGHTS = {"skills": 40, "level": 20, "format": 20, "salary": 10, "domain": 10}
DEFAULT_THRESHOLDS = {"go": 7, "maybe": 5}
LEVELS = (0, 2, 4, 6, 8, 10)
# флаги потолков: итог не выше этого числа
CAPS = {"no_text": 6, "hard_requirement": 4, "wrong_role": 2, "suspicious": 2, "stop": 0}
CAP_TEXT = {
    "no_text": "текст вакансии не получен или обрезан",
    "hard_requirement": "невыполнимое обязательное требование",
    "wrong_role": "не та роль",
    "suspicious": "признаки подозрительной вакансии",
    "stop": "стоп-фактор из rules.md",
    "no_skills": "нет оценки навыков",
}
NO_SKILLS_CAP = 4  # ось навыков пустая: «навыки + 2» не посчитать, без навыков не советуем (ниже «можно»)
# пустая или битая ось (кроме зарплаты и навыков): значение «для неизвестного» из рубрики
UNKNOWN_AXIS = {"level": 8, "format": 6, "domain": 6}
# ось 0 по якорям рубрики сама означает флаг: формат 0 (только чужая страна) и домен 0
# (стоп-фактор) это stop, опыт 0 (требования прямо исключают владельца) это hard_requirement
ZERO_AXIS_FLAGS = {"format": "stop", "domain": "stop", "level": "hard_requirement"}
CONFIDENCE_LEVELS = ("высокая", "средняя", "низкая")
SKIP_TOP_FLAGS = ("дубль", "уже откликался")  # пометки агента: в TOP такие записи не берём
VERDICT_GO, VERDICT_MAYBE, VERDICT_NO, VERDICT_SUS = "откликаться", "можно", "мимо", "подозрительно"
FREELANCE_GOOD = "брать"
TOP_LIMIT, TOP_FREELANCE_LIMIT = 8, 5
TABLE_START, TABLE_END = "<!-- rubric:table -->", "<!-- /rubric:table -->"
TOP_START, TOP_END = "<!-- rubric:top -->", "<!-- /rubric:top -->"

# подписи в rules.md -> ключ; сравнение без регистра, ё = е
WEIGHT_KEYS = {
    "навыки": "skills", "стек": "skills",
    "опыт и грейд": "level", "опыт": "level", "грейд": "level",
    "формат и город": "format", "формат": "format", "город": "format",
    "зарплата": "salary",
    "домен": "domain",
}
THRESHOLD_KEYS = {"откликаться от": "go", "можно от": "maybe"}


def _norm_label(s):
    s = s.lower().replace("ё", "е")
    s = re.sub(r"[`*_«»\"]", "", s)
    return " ".join(s.split()).strip(" .:-")


def _number(s):
    """Число в начале строки: «40», «7,5», «-10». «1e3», «40abc» и пустое дают None"""
    m = re.match(r"(-?\d+(?:[.,]\d+)?)(?![\w.,])", s.strip())
    return float(m.group(1).replace(",", ".")) if m else None


def rules_section(text, title):
    """Текст раздела «## <title>…» (или ###) до следующего заголовка того же или старшего уровня.
    Заголовок сравнивается по началу: «## Веса оценки (мои)» тоже подходит"""
    lines = (text or "").splitlines()
    want = _norm_label(title)
    for i, line in enumerate(lines):
        m = re.match(r"(#{2,3})\s+(.+?)\s*#*\s*$", line)
        if m and _norm_label(m.group(2)).startswith(want):
            level, out = len(m.group(1)), []
            for nxt in lines[i + 1:]:
                h = re.match(r"(#{1,6})\s", nxt)
                if h and len(h.group(1)) <= level:
                    break
                out.append(nxt)
            return "\n".join(out) + ("\n" if out else "")
    return ""


def _int_or_float(value):
    return int(value) if value == int(value) else value


def parse_weights(rules_text, warnings=None):
    """Веса осей и пороги вердикта из раздела «## Веса оценки» в rules.md.

    Строки вида «- Навыки: 40», «- Откликаться от: 7» (маркер списка и двоеточие не обязательны).
    Чего нет, берётся по умолчанию. Возвращает (weights, thresholds): weights по ключам AXES,
    thresholds {"go": откликаться от, "maybe": можно от}. Если передан список warnings, в него
    дописываются строки, которые не удалось прочитать, и что с ними сделано."""
    warn = warnings if isinstance(warnings, list) else []
    weights, thresholds = dict(DEFAULT_WEIGHTS), dict(DEFAULT_THRESHOLDS)
    section = rules_section(rules_text, "Веса оценки")
    labels = sorted(((_norm_label(k), ("w", v)) for k, v in WEIGHT_KEYS.items()), key=lambda x: -len(x[0]))
    labels += sorted(((_norm_label(k), ("t", v)) for k, v in THRESHOLD_KEYS.items()), key=lambda x: -len(x[0]))
    labels.sort(key=lambda x: -len(x[0]))
    found, tfound = {}, {}
    for raw_line in section.splitlines():
        line = raw_line.strip()
        if not line or line.startswith(("#", "<!--", "|")):
            continue
        listed = bool(re.match(r"[-*•]\s", line))
        body = re.sub(r"^[-*•]\s*", "", line)
        norm = _norm_label(body)
        hit = None
        for label, target in labels:
            if norm.startswith(label) and (len(norm) == len(label) or not norm[len(label)].isalnum()):
                hit = (label, target)
                break
        if not hit:
            if listed and re.search(r"\d", body):
                warn.append(f"строка «{line[:60]}» не разобрана: такой оси или порога нет")
            continue
        label, (kind, key) = hit
        # разделители «:», «=», тире; дефис перед цифрой это минус, его оставляем
        rest = re.sub(r"^(?:[\s:=—–]|-(?!\d))*", "", norm[len(label):])
        value = _number(rest)
        if value is None:
            if listed or rest[:1].isdigit() or rest[:1] == "-":
                warn.append(f"«{line[:60]}»: не число, взято по умолчанию")
            continue
        if kind == "t":
            if key in tfound:
                warn.append(f"«{line[:60]}»: порог указан второй раз, взят первый")
            elif 0 <= value <= 10:
                tfound[key] = _int_or_float(value)
            else:
                warn.append(f"«{line[:60]}»: порог должен быть от 0 до 10, взято {DEFAULT_THRESHOLDS[key]}")
            continue
        if key in found:
            warn.append(f"«{line[:60]}»: вес указан второй раз, взят первый")
        elif value < 0:
            found[key] = 0
            warn.append(f"«{line[:60]}»: отрицательный вес, взято 0")
        elif value > 1000:
            warn.append(f"«{line[:60]}»: вес больше 1000, взято {DEFAULT_WEIGHTS[key]}")
        else:
            found[key] = _int_or_float(value)
    weights.update(found)
    thresholds.update(tfound)
    if sum(weights.values()) <= 0:
        weights = dict(DEFAULT_WEIGHTS)
        warn.append("все веса 0, взяты веса по умолчанию")
    if thresholds["maybe"] > thresholds["go"]:
        warn.append(f"«можно от» {_fmt(thresholds['maybe'])} больше «откликаться от» {_fmt(thresholds['go'])}, "
                    f"взято {_fmt(thresholds['go'])}")
        thresholds["maybe"] = thresholds["go"]
    return weights, thresholds


def normalize_axis(value):
    """Значение оси к шкале {0,2,4,6,8,10} или None. Возвращает (значение, заметка или "").

    Не из шкалы приводится вниз к ближайшему допустимому (7 -> 6), больше 10 -> 10, меньше 0 -> 0.
    Не число -> None (ось не участвует)."""
    if value is None:
        return None, ""
    if isinstance(value, str):
        s = value.strip().lower()
        if s in ("", "null", "none", "нет", "-"):
            return None, ""
        try:
            num = float(s.replace(",", "."))
        except ValueError:
            return None, "не число, ось не учтена"
    elif isinstance(value, bool) or not isinstance(value, (int, float)):
        return None, "не число, ось не учтена"
    else:
        num = float(value)
    if math.isnan(num):
        return None, "не число, ось не учтена"
    fixed = int(math.floor(max(0.0, min(10.0, num)) / 2 + 1e-9)) * 2
    if fixed != num:
        return fixed, f"{_fmt(num)} не по шкале, взято {fixed}"
    return fixed, ""


def _fmt(x):
    if not math.isfinite(x):
        return str(x)
    return str(int(x)) if float(x) == int(x) else str(round(x, 2)).replace(".", ",")


def _flags(record, notes=None):
    caps = record.get("caps")
    if isinstance(caps, str):
        caps = [caps]
    elif isinstance(caps, dict):
        # {"stop": true}: берём ключи со значением «да»
        caps = [k for k, v in caps.items() if v is True or str(v).strip().lower() in ("true", "1", "да", "yes")]
    elif caps is not None and not isinstance(caps, list):
        if notes is not None:
            notes.append("caps не список, флаги не учтены")
        caps = []
    out, unknown = [], []
    for f in caps or []:
        key = str(f).strip().lower()
        if key in CAPS:
            if key not in out:
                out.append(key)
        elif key:
            unknown.append(key)
    return out, unknown


def compute(record, weights=None, thresholds=None):
    """Итог по осям и флагам записи. Запись не меняет.

    Возвращает словарь: score (целое 0-10), verdict, base (2 знака), cap (действующий потолок),
    cap_by ("skills", "no_skills" или флаг), capped (потолок срезал базу),
    axes (оси после приведения к шкале), notes (что пришлось исправить), flags (сработавшие
    флаги, в том числе по осям 0), confidence (уверенность агента, при подменах «низкая»)."""
    weights = dict(DEFAULT_WEIGHTS) if weights is None else weights
    thresholds = dict(DEFAULT_THRESHOLDS) if thresholds is None else thresholds
    raw = record.get("axes") if isinstance(record.get("axes"), dict) else {}
    axes, notes, guessed = {}, [], False
    for key in AXES:
        value, note = normalize_axis(raw.get(key))
        label = AXIS_LABELS[key].lower()
        if value is None and key in UNKNOWN_AXIS:
            # null по рубрике бывает только у зарплаты: пустую ось не выкидываем (это подняло бы балл),
            # а ставим значение для неизвестного
            value, guessed = UNKNOWN_AXIS[key], True
            why = note or ("нет оценки" if key not in raw else "пусто, null бывает только у зарплаты")
            notes.append(f"{label}: {why}, взято {value} как для неизвестного")
        elif value is None and key == "skills":
            guessed = True
            notes.append(f"{label}: {note or 'нет оценки'}, итог не выше {NO_SKILLS_CAP}")
        elif note:
            notes.append(f"{label}: {note}")
        axes[key] = value
    flags, unknown = _flags(record, notes)
    for f in unknown:
        notes.append(f"неизвестный флаг {f}, пропущен")
    for key, flag in ZERO_AXIS_FLAGS.items():
        if axes[key] == 0 and flag not in flags:
            flags.append(flag)
            notes.append(f"{AXIS_LABELS[key].lower()} 0: по рубрике это флаг {flag}, добавлен")
    conf = str(record.get("confidence") or "").strip().lower()
    conf = conf if conf in CONFIDENCE_LEVELS else ""
    if guessed or "no_text" in flags:
        conf = "низкая"

    used = [k for k in AXES if axes[k] is not None]
    total = sum(weights.get(k, 0) for k in used)
    if all(normalize_axis(raw.get(k))[0] is None for k in AXES):
        # агент не поставил ни одной оси: подставленные значения для неизвестного балл не дают
        used, base = [], 0.0
        notes.append("нет ни одной оси")
    elif used and total > 0:
        base = sum(weights.get(k, 0) * axes[k] for k in used) / total
    elif used:
        # у всех заполненных осей вес 0: берём простое среднее, чтобы балл не пропал
        base = sum(axes[k] for k in used) / len(used)
        notes.append("у заполненных осей вес 0, взято простое среднее")

    cands = []  # (потолок, источник); при равенстве флаг главнее «навыки + 2»
    for f in flags:
        cands.append((CAPS[f], 0, f))
    if axes["skills"] is not None:
        cands.append((axes["skills"] + 2, 1, "skills"))
    else:
        cands.append((NO_SKILLS_CAP, 1, "no_skills"))
    cap, _, cap_by = min(cands)
    cap = min(cap, 10)
    score = int(math.floor(min(base, cap) + 1e-9))
    score = max(0, min(10, score))

    if "suspicious" in flags:
        verdict = VERDICT_SUS
    elif "stop" in flags or "wrong_role" in flags:
        verdict = VERDICT_NO
    elif score >= thresholds.get("go", DEFAULT_THRESHOLDS["go"]):
        verdict = VERDICT_GO
    elif score >= thresholds.get("maybe", DEFAULT_THRESHOLDS["maybe"]):
        verdict = VERDICT_MAYBE
    else:
        verdict = VERDICT_NO
    return {
        "score": score,
        "verdict": verdict,
        "base": round(base, 2),
        "cap": cap,
        "cap_by": cap_by,
        "capped": cap < base - 1e-9,
        "axes": axes,
        "notes": notes,
        "flags": flags,
        "confidence": conf,
    }


def cap_reason(record, result):
    """Причина потолка одной фразой: от агента (cap_reason), а если её нет, по флагу или навыкам"""
    text = str(record.get("cap_reason") or "").strip()
    if text and result["cap_by"] not in ("skills", "no_skills"):
        return text
    if result["cap_by"] == "skills":
        return f"навыки {result['axes']['skills']} из 10, итог не выше {result['cap']}"
    return text or CAP_TEXT.get(result["cap_by"], result["cap_by"])


def flag_lines(record, result):
    """Флаги, которые не стали действующим потолком (балл не срезали или срезали сильнее навыки):
    [(флаг, потолок, текст)]. Текст агента (cap_reason) у первого такого флага, если потолок не его"""
    main = result["cap_by"] if result["capped"] else None
    agent = str(record.get("cap_reason") or "").strip()
    out = []
    for f in result["flags"]:
        if f == main:
            continue
        text = agent if agent and main not in CAPS else CAP_TEXT.get(f, f)
        if agent and text == agent:
            agent = ""
        out.append((f, CAPS[f], text))
    return out


def has_axes(record):
    return isinstance(record, dict) and isinstance(record.get("axes"), dict)


def apply(record, weights, thresholds):
    """Дописывает в запись с axes итог. Запись без axes возвращает как есть. Повторный вызов
    даёт тот же результат: оси агента не переписываются, исправления лежат в rubric_notes"""
    if not has_axes(record):
        return record
    res = compute(record, weights, thresholds)
    record["rubric"] = str(record.get("rubric") or RUBRIC)
    record["score"] = res["score"]
    record["verdict"] = res["verdict"]
    record["base"] = res["base"]
    record["cap"] = res["cap"]
    record["cap_by"] = res["cap_by"]
    record["weights"] = {k: weights.get(k, 0) for k in AXES}
    if res["notes"]:
        record["rubric_notes"] = res["notes"]
    else:
        record.pop("rubric_notes", None)
    return record


def _num(x, default=-1.0):
    try:
        return float(x)
    except (TypeError, ValueError):
        return default


def _flag_list(record):
    flags = record.get("flags")
    flags = [flags] if isinstance(flags, str) else flags if isinstance(flags, list) else []
    return [str(f).strip().lower().replace("ё", "е") for f in flags]


def _skip_top(record):
    """Дубль или компания, куда уже откликались: писем по ним не надо"""
    return any(f.startswith(SKIP_TOP_FLAGS) for f in _flag_list(record))


def _top_key(r):
    return (-_num(r.get("score")), -_num(r.get("base"), _num(r.get("score"))), r["file"])


def _dup_keepers(rows):
    """Агент помечает «дубль <файл>» каждую копию одной вакансии. Если в группе дублей
    (связанных такими пометками в этом же файле оценки) все копии помечены, без поправки
    в TOP не попала бы ни одна. Возвращает файлы, которые пропускаем несмотря на пометку:
    лучшую копию в таких группах. Только «дубль» без «уже откликался»."""
    stems = {}
    for r in rows:
        stem = os.path.basename(r["file"])
        stems.setdefault(stem[:-3] if stem.endswith(".md") else stem, []).append(r["file"])
    parent = {r["file"]: r["file"] for r in rows}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    dup_only = set()
    for r in rows:
        fl = _flag_list(r)
        dups = [f for f in fl if f.startswith("дубль")]
        if not dups:
            continue
        if not any(f.startswith("уже откликался") for f in fl):
            dup_only.add(r["file"])
        for f in dups:
            for stem, files in stems.items():
                if re.search(r"(?<![\w-])" + re.escape(stem.lower()) + r"(?:\.md)?(?![\w-])", f[5:]):
                    for other in files:
                        if other != r["file"]:
                            parent[find(other)] = find(r["file"])
    groups = {}
    for r in rows:
        groups.setdefault(find(r["file"]), []).append(r)
    keep = set()
    for members in groups.values():
        if len(members) > 1 and all(m["file"] in dup_only for m in members):
            keep.add(min(members, key=_top_key)["file"])
    return keep


def top_lists(records):
    """TOP: до 8 лучших «откликаться» (по score, потом base), TOP_FREELANCE: до 5 лучших «брать».
    Вакансии берутся только с осями (рубрика), старые записи без осей, только если в файле
    рубрики нет совсем. Дубли и «уже откликался» пропускаются; если все копии одной вакансии
    помечены дублями друг друга, берётся лучшая копия"""
    rows = [r for r in records if isinstance(r, dict) and isinstance(r.get("file"), str)]
    keep = _dup_keepers(rows)
    rows = [r for r in rows if r["file"] in keep or not _skip_top(r)]
    if any(has_axes(r) for r in records):
        rows = [r for r in rows if has_axes(r) or str(r.get("verdict", "")).strip().lower() == FREELANCE_GOOD]
    key = lambda r: (-_num(r.get("score")), -_num(r.get("base"), _num(r.get("score"))))  # noqa: E731
    go = sorted((r for r in rows if str(r.get("verdict", "")).strip().lower() == VERDICT_GO), key=key)
    free = sorted((r for r in rows if str(r.get("verdict", "")).strip().lower() == FREELANCE_GOOD), key=key)
    uniq = lambda xs, n: list(dict.fromkeys(r["file"] for r in xs))[:n]  # noqa: E731
    return uniq(go, TOP_LIMIT), uniq(free, TOP_FREELANCE_LIMIT)


def top_text(records):
    top, free = top_lists(records)
    return ("TOP: " + json.dumps(top, ensure_ascii=False) + "\n"
            + "TOP_FREELANCE: " + json.dumps(free, ensure_ascii=False))


# ---------- markdown ----------

def _cell(v, limit=200):
    s = " ".join(str(v if v is not None else "").split()).replace("|", "/")
    return s if len(s) <= limit else s[:limit - 1].rstrip() + "…"


def table_md(records, index=None):
    """Таблица оценённых по рубрике вакансий для scores.md, сортировка по баллу"""
    index = index or {}
    rows = [r for r in records if has_axes(r) and isinstance(r.get("file"), str)]
    rows.sort(key=lambda r: (-_num(r.get("score")), -_num(r.get("base"))))
    out = ["| Балл | Вердикт | Роль | Компания | Зарплата | Формат | Источник | Ссылка | Оси н/о/ф/з/д | Почему |",
           "|---|---|---|---|---|---|---|---|---|---|"]
    for r in rows:
        item = index.get(r["file"], {})
        axes = r.get("axes") or {}
        ax = "/".join("-" if normalize_axis(axes.get(k))[0] is None else str(normalize_axis(axes.get(k))[0]) for k in AXES)
        why = str(r.get("why") or "")
        out.append("| " + " | ".join([
            _cell(r.get("score")), _cell(r.get("verdict")),
            _cell(item.get("title") or r.get("title") or pathlib.PurePosixPath(r["file"]).stem),
            _cell(item.get("company") or r.get("company") or "не указана"),
            _cell(item.get("salary") or "не указана"),
            _cell(item.get("formats") or "не указан"),
            _cell(item.get("source") or ""),
            _cell(item.get("url") or r["file"]),
            ax, _cell(why, 300),
        ]) + " |")
    if len(out) == 2:
        out.append("| | | Нет вакансий с оценкой по рубрике | | | | | | | |")
    counts = {}
    for r in rows:
        counts[r.get("verdict")] = counts.get(r.get("verdict"), 0) + 1
    head = (f"Оценено по рубрике {RUBRIC}: {len(rows)} (" + ", ".join(
        f"{v} {counts.get(v, 0)}" for v in (VERDICT_GO, VERDICT_MAYBE, VERDICT_NO, VERDICT_SUS)) + ").")
    return head + "\n\n" + "\n".join(out)


TOP_BLOCK_RE = re.compile(re.escape(TOP_START) + r".*?" + re.escape(TOP_END) + r"\n?", re.S)


def update_md(md_text, records, index=None, title=""):
    """Вставляет или обновляет таблицу между маркерами и блок строк TOP в конце файла
    (между <!-- rubric:top --> и <!-- /rubric:top -->). Остальное не трогает, в том числе строки TOP,
    которые агент написал сам в старых файлах: это его отбор, web.py берёт их для записей без осей"""
    block = TABLE_START + "\n" + table_md(records, index) + "\n" + TABLE_END
    text = md_text or ""
    start, end = text.find(TABLE_START), text.find(TABLE_END)
    if start != -1 and end > start:
        text = text[:start] + block + text[end + len(TABLE_END):]
    elif start != -1:
        text = text[:start] + block + text[start + len(TABLE_START):]
    else:
        m = re.search(r"^# .*$\n?", text, re.M)
        if m:
            text = text[:m.end()] + "\n" + block + "\n" + text[m.end():]
        elif text.strip():
            text = block + "\n\n" + text
        else:
            text = (f"# {title}\n\n" if title else "") + block + "\n"
    text = TOP_BLOCK_RE.sub("", text).rstrip() + "\n\n" + TOP_START + "\n" + top_text(records) + "\n" + TOP_END + "\n"
    return text


# ---------- файлы ----------

def write_atomic(path, text):
    """Пишет файл через временный рядом и os.replace: при сбое старый файл цел"""
    path = pathlib.Path(path)
    fd, tmp = tempfile.mkstemp(prefix="." + path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, str(path))
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def dump_json(data):
    return json.dumps(data, ensure_ascii=False, indent=1) + "\n"


def load_index(json_path):
    """inbox/<дата>/index.json по пути digest/<дата>-scores.json: роль, компания, зарплата, ссылка"""
    json_path = pathlib.Path(json_path)
    m = re.match(r"(\d{4}-\d{2}-\d{2})-scores", json_path.name)
    if not m:
        return {}
    idx_path = json_path.resolve().parent.parent / "inbox" / m.group(1) / "index.json"
    try:
        data = json.loads(idx_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {i["file"]: i for i in data if isinstance(i, dict) and isinstance(i.get("file"), str)}


def update_files(json_path, rules_path=None, md_path=None):
    """Пересчёт scores.json (и scores.md, если задан). Возвращает (записи, сводка)"""
    json_path = pathlib.Path(json_path)
    data = json.loads(json_path.read_text(encoding="utf-8"))
    if not isinstance(data, list):
        raise ValueError(f"{json_path.name}: ожидается массив записей")
    rules_text = ""
    if rules_path is None:
        guess = json_path.resolve().parent.parent / "profile" / "rules.md"
        rules_path = guess if guess.exists() else None
    if rules_path is not None:
        rules_text = pathlib.Path(rules_path).read_text(encoding="utf-8")
    warnings = []
    weights, thresholds = parse_weights(rules_text, warnings)
    stats = {"rubric": 0, "old": 0, "fixed": 0, "warnings": warnings}
    for rec in data:
        if has_axes(rec):
            apply(rec, weights, thresholds)
            stats["rubric"] += 1
            stats["fixed"] += bool(rec.get("rubric_notes"))
        elif isinstance(rec, dict):
            stats["old"] += 1
    stats.update(weights=weights, thresholds=thresholds)
    if stats["rubric"]:
        text = dump_json(data)
        if json_path.read_text(encoding="utf-8") != text:
            write_atomic(json_path, text)
    if md_path is not None:
        md_path = pathlib.Path(md_path)
        old = md_path.read_text(encoding="utf-8") if md_path.exists() else ""
        # старый файл без осей и без маркеров рубрики не трогаем совсем, даже форматирование;
        # файл нового формата (маркер есть) обновляем, даже если в нём только заказы
        if not stats["rubric"] and TABLE_START not in old:
            return data, stats
        day = re.match(r"\d{4}-\d{2}-\d{2}", json_path.name)
        new = update_md(old, data, load_index(json_path), f"Оценка вакансий {day.group(0)}" if day else "Оценка вакансий")
        if new != old:
            write_atomic(md_path, new)
    return data, stats


def main(argv=None):
    ap = argparse.ArgumentParser(description="Пересчёт баллов по рубрике v1 в digest/<дата>-scores.json")
    ap.add_argument("scores", help="digest/<дата>-scores.json")
    ap.add_argument("--rules", help="profile/rules.md (по умолчанию profile/rules.md рядом с digest/)")
    ap.add_argument("--md", help="digest/<дата>-scores.md: обновить таблицу и строки TOP")
    args = ap.parse_args(argv)
    try:
        data, stats = update_files(args.scores, args.rules, args.md)
    except (OSError, ValueError) as exc:
        print(f"rubric.py: {exc}", file=sys.stderr)
        return 1
    for w in stats["warnings"]:
        print(f"rules.md, «Веса оценки»: {w}", file=sys.stderr)
    for rec in data:
        if has_axes(rec) and rec.get("rubric_notes"):
            print(f"{rec.get('file')}: " + "; ".join(rec["rubric_notes"]), file=sys.stderr)
    w, t = stats["weights"], stats["thresholds"]
    print(f"По рубрике: {stats['rubric']}, без осей (старые и заказы): {stats['old']}, с исправлениями: {stats['fixed']}. "
          f"Веса {'/'.join(_fmt(w[k]) for k in AXES)}, откликаться от {_fmt(t['go'])}, можно от {_fmt(t['maybe'])}.")
    print(top_text(data))
    return 0


if __name__ == "__main__":
    sys.exit(main())
