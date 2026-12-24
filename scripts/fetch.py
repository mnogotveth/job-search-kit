"""Сборщик свежих вакансий со всех источников из config.json (или config.example.json)

Источники лежат в scripts/sources/, реестр в sources/__init__.py.
Пишет новые вакансии в inbox/<дата>/ по одному md-файлу и index.json.
Уже виденные хранит в state/seen.json (прошлая копия рядом, seen.prev.json). Копии одной вакансии
с разных площадок склеивает dedup.py: в ленте одна, остальные ссылками в её поле copies. Два сбора разом не идут:
второй выходит с кодом 3. Ничего никуда не отправляет
"""
import argparse
import contextlib
import datetime as dt
import json
import pathlib
import re
import shutil
import sys
import time

try:
    import fcntl
except ImportError:  # Windows: без блокировки, остальное работает
    fcntl = None

# хелперы реэкспортируются для старых скриптов, которые берут их из fetch
import dedup
from common import FETCH_BUSY, PAUSE, get, http_url, ld_blocks, money, to_text, write_atomic  # noqa: F401
from sources import DETAILS, SOURCES

CODE_ROOT = pathlib.Path(__file__).resolve().parent.parent
ROOT = CODE_ROOT  # папка данных: config.json, inbox/, state/ (ключ --root меняет)
# id и источник идут в имя файла inbox/<дата>/<источник>-<id>.md: только буквы, цифры, _ . -
SAFE_ID = re.compile(r"[\w.-]{1,80}")
PROBE_TITLE, PROBE_TEXT = 300, 6000  # сколько знаков названия и текста поста проверяет фильтр
# сборщики ловят сетевые ошибки сами и пишут их в лог: по этим словам узнаём, что источник сработал не весь
ERROR_RE = re.compile(r"\bошибк[аи]\b|источник упал")


@contextlib.contextmanager
def state_lock(root):
    """Один сбор за раз: иначе второй прогон затёр бы seen.json первого. Отдаёт False, если сбор уже идёт.
    Блокировку держит система, и она снимается сама, даже если процесс убили"""
    if fcntl is None:
        yield True
        return
    (root / "state").mkdir(exist_ok=True)
    with (root / "state" / "fetch.lock").open("w") as fh:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            yield False
            return
        yield True


def set_aside(path, log):
    """Битый файл не затираем, а откладываем рядом как <имя>.bad-<время>"""
    target = path.with_name(f"{path.name}.bad-{dt.datetime.now():%Y%m%d-%H%M%S}")
    path.replace(target)
    log(f"{path.name} не читается, отложен как {target.name}")


def load_seen(path, log, dry_run=False):
    """Виденные вакансии. Если seen.json испорчен, берём прошлую копию seen.prev.json. Без неё останавливаемся:
    с пустым списком все старые вакансии пришли бы заново как новые"""
    if not path.exists():
        return {}
    for src in (path, path.with_name("seen.prev.json")):
        try:
            data = json.loads(src.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict):
            if src != path:
                log("беру прошлую копию seen.prev.json: часть вакансий последнего сбора может прийти ещё раз")
                if not dry_run:
                    set_aside(path, log)
            return data
    raise SystemExit("state/seen.json испорчен, и копии seen.prev.json нет. Почините файл или удалите его: "
                     "тогда все вакансии придут заново как новые.")


def save_seen(path, seen):
    path.parent.mkdir(exist_ok=True)
    if path.exists():
        shutil.copy2(path, path.with_name("seen.prev.json"))
    write_atomic(path, json.dumps(seen, ensure_ascii=False, indent=1))


def bad_item(item):
    """Почему вакансию нельзя записать (пустая строка, если можно). Данные приходят с чужих сайтов"""
    if not isinstance(item, dict):
        return "не словарь"
    for field in ("source", "id"):
        value = item.get(field)
        if isinstance(value, int) and not isinstance(value, bool):
            value = str(value)
        if not isinstance(value, str) or not SAFE_ID.fullmatch(value) or ".." in value:
            return f"странный {field}: {str(value)[:80]!r}"
    if not isinstance(item.get("title"), str):
        return "нет названия"
    if not http_url(item.get("url")):
        return f"ссылка не http(s): {str(item.get('url'))[:80]!r}"
    return ""


def too_old(published, max_days):
    match = re.match(r"\d{4}-\d{2}-\d{2}", published or "")
    if not match:
        return False
    try:
        posted = dt.date.fromisoformat(match.group(0))
    except ValueError:
        return False
    return (dt.date.today() - posted).days > max_days


def one_line(value):
    """Значение для шапки файла вакансии: одна строка. Данные с чужих сайтов, и перевод строки
    в дате или формате дописал бы в шапку свои поля («- Тип: заказ», «- Ссылка: ...»)"""
    return " ".join(str(value).split())


def render(item, text):
    item = {k: one_line(v) if isinstance(v, str) else v for k, v in item.items()}
    head = [
        f"# {item['title']}",
        "",
        f"- Тип: {item.get('kind', 'вакансия')}",
        f"- Источник: {item['source']}",
        f"- Ссылка: {item['url']}",
        f"- Компания: {item.get('company') or 'не указана'}",
        f"- Зарплата: {item.get('salary') or 'не указана'}",
        f"- Город: {item.get('city') or '-'}",
        f"- Формат: {item.get('formats') or '-'}",
        f"- Опыт: {item.get('experience') or '-'}",
        f"- Навыки: {item.get('skills') or '-'}",
        f"- Опубликовано: {item.get('published') or '-'}",
    ]
    if item.get("letter_required"):
        head.append("- Сопроводительное обязательно: да")
    return "\n".join(head) + "\n\n## Текст вакансии\n\n" + (text or "(текст не получен)") + "\n"


def merge_copies(cfg, ready, date):
    """Склейка копий: новые между собой и с вакансиями из ленты за dedup_days дней.
    Отдаёт (что писать, [(копия, главная)], {дата: index.json} с дописанными copies)"""
    window = dedup.dedup_days(cfg)
    if not window or not ready:
        return ready, [], {}
    since = (dt.date.fromisoformat(date) - dt.timedelta(days=window)).isoformat()
    days = dedup.load_days(ROOT, since)
    # заново собранный файл заменит старую запись, сам с собой его не сравниваем
    files = {item["file"] for item, _ in ready}
    known = [d for d in dedup.load_docs(ROOT, days, known=True) if d.item["file"] not in files]
    order, copied = dedup.rank_order(cfg), []
    for group in dedup.find_groups(known + [dedup.Doc(item, text, date) for item, text in ready]):
        main_doc = dedup.pick_main(group, order)
        copies = [d for d in group if d is not main_doc and not d.known]
        dedup.attach(main_doc, copies, order)
        copied += [(d, main_doc) for d in copies]
    gone = {d.item["file"] for d, _ in copied}
    return [(item, text) for item, text in ready if item["file"] not in gone], copied, days


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true", help="не трогать seen.json и inbox")
    parser.add_argument("--date", default=dt.date.today().isoformat(), help="в какую папку inbox/<дата>/ писать, по умолчанию сегодня")
    parser.add_argument("--only", default="", help="через запятую: hh,persmarket,... (по умолчанию все). "
                        "Совпадает и с ключом секции, и с именем сборщика (use)")
    parser.add_argument("--section", default="", help="через запятую: только секции с такими ключами config.json, "
                        "без совпадения по use (кнопка «Собрать сейчас только этот источник»)")
    parser.add_argument("--root", default="", help="папка данных (config.json, inbox/, state/), по умолчанию корень репозитория")
    args = parser.parse_args()
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", args.date):
        parser.error("--date в формате ГГГГ-ММ-ДД")
    global ROOT
    if args.root:
        ROOT = pathlib.Path(args.root).expanduser().resolve()
        if not ROOT.is_dir():
            parser.error(f"нет папки {args.root}")

    log = lambda msg: print(msg, file=sys.stderr)  # noqa: E731
    if args.dry_run:
        return collect(args, log)
    with state_lock(ROOT) as free:
        if not free:
            log("Уже идёт другой сбор, дождитесь его конца.")
            raise SystemExit(FETCH_BUSY)
        return collect(args, log)


def collect(args, log):
    """Сам сбор. Без --dry-run вызывается под state_lock"""
    # свой config.json лежит вне гита; пока его нет, работаем по примеру
    cfg_path = ROOT / "config.json"
    if not cfg_path.exists():
        cfg_path = CODE_ROOT / "config.example.json"
        log("config.json не найден, беру config.example.json (скопируйте его в config.json и настройте под себя)")
    cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    seen_path = ROOT / "state" / "seen.json"
    seen = load_seen(seen_path, log, args.dry_run)

    # у секции могут быть свои include/exclude (у фриланс-заказов другие слова)
    filters = {}

    only = {k.strip() for k in args.only.split(",") if k.strip()}
    known = {k for k, v in cfg.items() if isinstance(v, dict)} | {v.get("use") for v in cfg.values() if isinstance(v, dict)}
    for name in sorted(only - known):
        log(f"--only: секции {name} нет в конфиге (есть: {', '.join(sorted(k for k in known if k))})")
    # --section: точное совпадение по ключу секции. --only ловит и use, и «telegram» собрал бы ещё telegram_freelance
    sections = {k.strip() for k in args.section.split(",") if k.strip()}
    keys = {k for k, v in cfg.items() if isinstance(v, dict)}
    for name in sorted(sections - keys):
        log(f"--section: секции {name} нет в конфиге (есть: {', '.join(sorted(keys))})")
    candidates = []
    got = {}  # секция -> сколько отдал сборщик до фильтров
    errors, empty = {}, []  # секция -> сообщения об ошибках; секции, которые ответили, но ничего не отдали
    no_jobposting = []  # страницы сайтов без вакансии (jsonld): в seen, чтобы не открывать их каждый прогон
    for key, section in cfg.items():
        if not isinstance(section, dict) or section.get("enabled") is False:
            continue
        # секция может ссылаться на чужой сборщик: "telegram_freelance": {"use": "telegram", ...}
        kind_of = section.get("use", key)
        if kind_of not in SOURCES or (only and key not in only and kind_of not in only):
            continue
        if sections and key not in sections:
            continue
        fetch_source = SOURCES[kind_of][0]
        # _seen: уже виденные «источник:id», чтобы общий сборщик сайтов не открывал их страницы второй раз.
        # _no_jobposting: сюда сборщик сайтов кладёт открытые страницы без вакансии
        section = {"days": cfg.get("days", 3), **section, "_seen": seen, "_no_jobposting": no_jobposting}
        # filter_include/filter_exclude секции заменяют общие (у фриланс-бирж фильтр внутри сборщика)
        filters[key] = (
            re.compile(section.get("filter_include", cfg["include"]), re.I),
            re.compile(section.get("filter_exclude", cfg["exclude"]), re.I),
        )

        def source_log(msg, key=key):
            log(msg)
            if ERROR_RE.search(str(msg)):
                errors.setdefault(key, []).append(one_line(msg)[:300])

        found = []
        try:
            found = fetch_source(section, source_log)
        except Exception as exc:
            source_log(f"{key}: источник упал: {exc}")
        if not found and key not in errors:
            empty.append(key)
        got[key] = len(found)
        for item in found:
            why = bad_item(item)
            if why:
                log(f"{key}: пропускаю вакансию, {why}")
                continue
            item["id"] = str(item["id"])
            item["section"] = key
            item["kind"] = section.get("kind", "вакансия")
            candidates.append(item)

    for pair in no_jobposting:
        key, link = pair if isinstance(pair, (list, tuple)) and len(pair) == 2 else ("", "")
        source, _, page_id = str(key).partition(":")
        if not (SAFE_ID.fullmatch(source) and SAFE_ID.fullmatch(page_id)) or key in seen:
            continue
        if not args.dry_run:
            seen[key] = {"date": args.date, "status": "no_jobposting", "title": "", "url": str(link)[:500]}

    fresh, skipped = [], {"seen": 0, "filter": 0}
    taken = set()  # «источник:id» за этот прогон: одна вакансия из двух секций или страниц берётся один раз
    for item in candidates:
        key = f"{item['source']}:{item['id']}"
        if key in seen:
            skipped["seen"] += 1
            continue
        if key in taken:
            skipped["dup"] = skipped.get("dup", 0) + 1
            continue
        taken.add(key)
        # у постов из Telegram заголовка нет, фильтруем по тексту, у сайтов по названию.
        # Длина ограничена (пост Telegram не длиннее 4096 знаков): регулярка из фильтра не переберёт мегабайт
        probe = item.get("text", "")[:PROBE_TEXT] if item["source"].startswith("tg-") else item["title"][:PROBE_TITLE]
        include, exclude = filters[item["section"]]
        if not include.search(probe) or exclude.search(item["title"][:PROBE_TITLE]):
            skipped["filter"] += 1
            if not args.dry_run:
                seen[key] = {"date": args.date, "status": "filtered", "title": item["title"]}
            continue
        fresh.append(item)

    # лимит только на запросы деталей: посты Telegram и выдачи с полным текстом не считаются.
    # Что не влезло, в seen не пишется и придёт в следующий прогон
    budget = cfg.get("max_details", 80)
    out_dir = ROOT / "inbox" / args.date
    ready = []  # [(вакансия, текст)]: пишем после склейки копий, для неё нужны все тексты сразу
    for item in fresh:
        text = item.pop("text", "")
        detail = DETAILS.get(item["source"])
        # полный текст уже пришёл в выдаче (pers.market, wellfound): лишний запрос не нужен
        if detail and not text:
            if budget <= 0:
                skipped["over_limit"] = skipped.get("over_limit", 0) + 1
                continue
            budget -= 1
            try:
                text = detail(item) or text
            except Exception as exc:
                log(f"{item['source']} {item['id']}: детали не получены: {exc}")
            time.sleep(PAUSE)
        if too_old(item.get("published", ""), cfg.get("max_age_days", 14)):
            skipped["old"] = skipped.get("old", 0) + 1
            if not args.dry_run:
                seen[f"{item['source']}:{item['id']}"] = {
                    "date": args.date,
                    "status": "old",
                    "title": item["title"],
                }
            continue
        item["file"] = f"inbox/{args.date}/{item['source']}-{item['id']}.md"
        ready.append((item, text))

    ready, copied, days = merge_copies(cfg, ready, args.date)
    if copied:
        skipped["copies"] = len(copied)
        if not args.dry_run:
            for doc, main_doc in copied:
                seen[f"{doc.source}:{doc.item['id']}"] = {"date": args.date, "status": "copy", "title": doc.item["title"],
                                                          "of": main_doc.item["file"]}
    index = []
    for item, text in ready:
        name = item["file"].rsplit("/", 1)[-1]
        if not args.dry_run:
            # одна кривая вакансия не должна ронять прогон до записи seen.json и index.json
            try:
                out_dir.mkdir(parents=True, exist_ok=True)
                (out_dir / name).write_text(render(item, text), encoding="utf-8")
            except Exception as exc:
                log(f"{item['source']} {item['id']}: не записана: {exc}")
                continue
            seen[f"{item['source']}:{item['id']}"] = {
                "date": args.date,
                "status": "new",
                "title": item["title"],
            }
        index.append(item)

    if not args.dry_run:
        # копии вакансий, которые уже были в ленте в прошлые дни, дописаны им в copies
        for day in sorted({main_doc.date for _, main_doc in copied if main_doc.known} - {args.date}):
            dedup.write_index(ROOT, day, days[day])
        if index or any(main_doc.known and main_doc.date == args.date for _, main_doc in copied):
            # второй прогон за тот же день дописывает, а не затирает утренний список
            index_path = out_dir / "index.json"
            old = days.get(args.date, [])
            if index_path.exists() and args.date not in days:
                try:
                    old = json.loads(index_path.read_text(encoding="utf-8"))
                except ValueError:
                    set_aside(index_path, log)
            files = {item["file"] for item in index}
            merged = [item for item in old if item.get("file") not in files] + index
            write_atomic(index_path, json.dumps(merged, ensure_ascii=False, indent=1))
        save_seen(seen_path, seen)

    by_source = {}
    for item in index:
        by_source[item["source"]] = by_source.get(item["source"], 0) + 1
    print(
        json.dumps(
            {
                "date": args.date,
                "new": len(index),
                "by_source": by_source,
                "skipped": skipped,
                "dir": f"inbox/{args.date}",
                # failed: источник с ошибкой и без единой вакансии, errors: первая ошибка каждой секции,
                # empty: ответил без ошибок, но ничего не отдал (часто так выглядит смена вёрстки или капча)
                "failed": [key for key in errors if not got.get(key)],
                "errors": {key: msgs[0] for key, msgs in errors.items()},
                "empty": empty,
            },
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()
