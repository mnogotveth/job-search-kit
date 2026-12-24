"""Дубли вакансий: одна и та же вакансия с разных площадок или под разными id одной площадки.

Из копий в ленте остаётся одна, главная. Остальные не пропадают: их ссылки лежат у главной
в поле copies (index.json), интерфейс показывает их строкой «Ещё на». fetch.py вызывает этот модуль
при каждом сборе, а уже собранное чистит команда:

    python3 scripts/dedup.py            показать, что склеится (ничего не меняет)
    python3 scripts/dedup.py --apply    склеить; убранные файлы и прежние index.json лежат в state/dups/<время>/

Как узнаём копию (при сомнении не склеиваем: лишняя карточка лучше потерянной вакансии):
- разные площадки: совпало не меньше 70% текста короткой копии (50%, если совпала и компания);
- одна площадка: ещё и название то же, либо тексты почти дословно равны. Компании часто пишут
  разные вакансии по одному шаблону («... Stripe» и «... PayPal»), их различает только название;
- анонс без текста («Python Developer | Смотреть вакансию»): совпали название и компания, и подходит
  ровно одна вакансия.
Кто главная: площадка выше в source_rank из config.json, но огрызок (меньше половины самого полного
текста) полную вакансию не вытесняет. Вакансия, которая уже была в ленте в прошлые дни, остаётся
главной: она уже оценена, по ней могло быть письмо
"""
import argparse
import collections
import csv
import datetime as dt
import json
import pathlib
import re
import shutil
import sys

from common import FETCH_BUSY, write_atomic

CODE_ROOT = pathlib.Path(__file__).resolve().parent.parent
# Площадки от лучшей к худшей. Сначала те, где откликаются прямо на месте и описание полное, потом
# агрегаторы с нормальной карточкой, потом посты Telegram (есть контакт, но нет полей), в конце
# пересказы и сайты, где контакт закрыт регистрацией. tg-<канал>, site-<хост> и rss-<хост> ищутся
# сначала по точному имени, потом как telegram, site и rss
DEFAULT_RANK = ("hh", "habr", "getmatch", "geekjob", "site", "persmarket", "careerspace", "workaem", "kwork", "flru",
                "freelanceru", "telegram", "rss", "hirehi", "unjobs", "wellfound", "jobtoo")
DEFAULT_DAYS = 30  # с вакансиями за сколько дней сравнивать новые (dedup_days в config.json, 0 выключает)

SHINGLE = 4  # слов в одном куске текста
MIN_WORDS = 40  # короче этого по тексту не сравниваем: у анонсов совпадает подвал канала
TEASER_WORDS = 60  # анонс без описания: сравниваем по названию и компании
TEASER_DAYS = 14
CROSS, CROSS_COMPANY = 0.7, 0.5  # доля текста короткой копии: разные площадки, они же с той же компанией
SAME_TITLE_ALL, SAME_TITLE_PART = 0.65, 0.9  # одна площадка и то же название: доля общего текста, доля короткой копии
SAME_TEXT = 0.95  # одна площадка, названия разные: тексты почти дословно равны
SAME_APART = 0.35  # одна площадка, то же название, но общего текста меньше трети: точно разные вакансии

EMPTY = {"", "-", "не указана", "не указан", "см. текст"}
FILL = ("company", "salary", "city", "formats", "experience", "skills")
DIGEST_RE = re.compile(r"^\W*(подборка|дайджест)\b", re.I)
COMPANY_LINE = re.compile(r"^\W*Компания:\s*(.+)$", re.M | re.I)
LEGAL_RE = re.compile(r"\b(ооо|ао|пао|зао|оао|ип|llc|ltd|inc|gmbh|plc)\b")
TITLE_STOP = {"в", "для", "на", "и", "с", "in", "for", "the", "a", "an", "of", "to", "and", "with"}
WORD_RE = re.compile(r"[a-zа-я0-9+#]+")
URL_RE = re.compile(r"https?://\S+|[\w.+-]+@[\w.-]+\w")
DAY_RE = re.compile(r"\d{4}-\d{2}-\d{2}")


def words(text):
    return WORD_RE.findall(URL_RE.sub(" ", str(text or "").lower().replace("ё", "е")))


def company_key(name):
    """«ПАО «Сбербанк»» и «Сбербанк» -> «сбербанк». Пустая строка, если компания не названа"""
    name = re.sub(r"\(.*?\)", " ", str(name or "").lower().replace("ё", "е"))
    if name.strip() in EMPTY | {"nda", "компания не указана"}:
        return ""
    return "".join(WORD_RE.findall(LEGAL_RE.sub(" ", name)))


def same_company(a, b):
    """Равны или одно начинается с другого: Сбер и Сбербанк, Ромашка и Ромашка Софт"""
    return bool(a and b) and (a == b or (min(len(a), len(b)) >= 4 and (a.startswith(b) or b.startswith(a))))


def split_title(source, title):
    """(название без хвоста, компания): «Python-разработчик / Ромашка Софт: г. Москва» у постов Telegram"""
    title = str(title or "").split("|")[0]
    if source.startswith("tg-") and " / " in title:
        title, company = title.split(" / ", 1)
        return title, company.split(":")[0]
    return title, ""


def title_key(title):
    return frozenset(words(title)) - TITLE_STOP


class Doc:
    """Вакансия, подготовленная к сравнению"""

    def __init__(self, item, text, date="", known=False):
        self.item, self.date, self.known = item, date, known
        self.source, self.kind = str(item.get("source", "")), item.get("kind") or "вакансия"
        w = words(text)
        self.n = len(w)
        self.shingles = {tuple(w[i:i + SHINGLE]) for i in range(len(w) - SHINGLE + 1)}
        self.lines = ["".join(words(line)) for line in str(text or "").splitlines()]
        title, company = split_title(self.source, item.get("title"))
        self.digest = bool(DIGEST_RE.match(title))
        line = COMPANY_LINE.search(text or "")
        self.company = company_key(item.get("company")) or company_key(line and line.group(1)) or company_key(company)
        self.title = title_key(title)
        # тексты убранных раньше копий не хранятся, но площадка и название есть: см. apart()
        self.copies = [(str(c.get("source", "")), title_key(split_title(str(c.get("source", "")), c.get("title"))[0]))
                       for c in item.get("copies") or [] if isinstance(c, dict)]

    @property
    def teaser(self):
        return self.n < TEASER_WORDS


def overlap(a, b, common=None):
    """(доля текста короткой копии, доля от общего текста обеих)"""
    if not a.shingles or not b.shingles:
        return 0.0, 0.0
    if common is None:
        common = len(a.shingles & b.shingles)
    return common / min(len(a.shingles), len(b.shingles)), common / (len(a.shingles) + len(b.shingles) - common)


def text_score(a, b, common=None):
    """Насколько уверенно это одна вакансия по тексту, 0 если нет"""
    if a.kind != b.kind or min(a.n, b.n) < MIN_WORDS:
        return 0
    part, full = overlap(a, b, common)
    if a.source != b.source:
        return part if part >= (CROSS_COMPANY if same_company(a.company, b.company) else CROSS) else 0
    if full >= SAME_TEXT:
        return full
    if a.digest or b.digest:
        return 0
    if (a.company and b.company or a.teaser or b.teaser) and not same_company(a.company, b.company):
        return 0  # у коротких постов одного канала общий подвал, без компании им верить нельзя
    if a.title == b.title and full >= SAME_TITLE_ALL:
        return full
    # одна копия обрезана: название то же или короче («Senior Python» и «Senior Python в команду ETA»)
    if (a.title <= b.title or b.title <= a.title) and part >= SAME_TITLE_PART and same_company(a.company, b.company):
        return full
    return 0


def apart(a, b):
    """Точно разные вакансии одной площадки: третья копия не должна склеить их через себя.
    С копиями, убранными в прошлые разы, сравнить можно только название, а короткий анонс нечем и проверить"""
    for x, y in ((a, b), (b, a)):
        if x.source != y.source and any(source == y.source and (title != y.title or y.teaser) for source, title in x.copies):
            return True
    if a.source != b.source or text_score(a, b):
        return False
    return a.title != b.title or overlap(a, b)[1] < SAME_APART


def teaser_match(a, b):
    """Анонс и вакансия (или два анонса) с разных площадок: совпали название и компания"""
    if not (a.teaser or b.teaser) or a.source == b.source or a.kind != b.kind or not a.title or a.title != b.title:
        return False
    if a.digest or b.digest or days_between(a.date, b.date) > TEASER_DAYS:
        return False
    if same_company(a.company, b.company):
        return True
    # в анонсе компания только в описании, и строка с неё начинается: «Сбер Банк, крупнейший...».
    # Названию в середине строки не верим: там бывают клиенты («сотрудничаем с Яндекс»)
    return any(short.teaser and not short.company and len(other.company) >= 5
               and any(line.startswith(other.company) for line in short.lines)
               for short, other in ((a, b), (b, a)))


def days_between(a, b):
    try:
        return abs((dt.date.fromisoformat(a) - dt.date.fromisoformat(b)).days)
    except (TypeError, ValueError):
        return 0


def find_groups(docs):
    """Группы копий (списки Doc длиной от 2). Вакансии с known=True между собой не склеиваем:
    они уже в ленте, к ним только добавляются новые копии"""
    index, pairs = collections.defaultdict(list), []
    for i, doc in enumerate(docs):
        common = collections.Counter(j for s in doc.shingles for j in index[s])
        for j, n in common.items():
            if not (doc.known and docs[j].known):
                score = text_score(doc, docs[j], n)
                if score:
                    pairs.append((-score, j, i))
        for s in doc.shingles:
            index[s].append(i)
    group = {i: [i] for i in range(len(docs))}
    where = list(range(len(docs)))

    def join(i, j):
        a, b = where[i], where[j]
        if a == b:
            return
        if any(docs[x].known for x in group[a]) and any(docs[x].known for x in group[b]):
            return
        if any(apart(docs[x], docs[y]) for x in group[a] for y in group[b]):
            return
        for y in group[b]:
            where[y] = a
        group[a] += group.pop(b)

    # сначала самые похожие: спорная копия достаётся той вакансии, на которую похожа больше
    for _, i, j in sorted(pairs):
        join(i, j)

    by_title = collections.defaultdict(list)
    for i, doc in enumerate(docs):
        by_title[doc.title].append(i)
    for i, doc in enumerate(docs):
        if not doc.teaser:
            continue
        found = [j for j in by_title[doc.title] if j != i and teaser_match(doc, docs[j])]
        full = {where[j] for j in found if any(not docs[x].teaser for x in group[where[j]])} - {where[i]}
        if len(full) > 1:
            continue  # у компании несколько вакансий с таким названием: чей это анонс, не узнать
        for j in found:
            if not full or where[j] in full:
                join(i, j)
    return [[docs[x] for x in sorted(members)] for members in group.values() if len(members) > 1]


# ---------- кто главная ----------

def rank_order(cfg):
    """source_rank из config.json; площадки, которых в нём нет, идут следом в порядке по умолчанию"""
    own = cfg.get("source_rank")
    own = [s.strip() for s in own if isinstance(s, str) and s.strip()] if isinstance(own, list) else []
    return list(dict.fromkeys([*own, *DEFAULT_RANK]))


def dedup_days(cfg):
    days = cfg.get("dedup_days", DEFAULT_DAYS)
    return days if isinstance(days, int) and not isinstance(days, bool) and days >= 0 else DEFAULT_DAYS


def rank(source, order):
    family = {"tg": "telegram", "site": "site", "rss": "rss"}.get(source.split("-")[0], source)
    return next((order.index(name) for name in (source, family) if name in order), len(order))


def pick_main(group, order, used=()):
    """Главная вакансия группы. used: файлы, по которым уже есть письмо или строка в трекере"""
    known = [d for d in group if d.known]
    longest = max(d.n for d in group)
    whole = known or [d for d in group if d.n * 2 >= longest]
    return min(whole, key=lambda d: (d.item.get("file") not in used, rank(d.source, order), d.date, -d.n,
                                     str(d.item.get("id"))))


def copy_entry(doc):
    entry = {k: doc.item.get(k) or "" for k in ("source", "id", "title", "company", "salary", "published", "url")}
    return {**entry, "date": doc.date}


def attach(main, copies, order):
    """Дописывает копии главной вакансии и заполняет её пустые поля (зарплата, компания) из копий"""
    item = main.item
    rows = list(item.get("copies") or [])
    for doc in copies:
        rows += [copy_entry(doc), *(doc.item.get("copies") or [])]
    uniq = {}
    for row in rows:
        if (row.get("source"), row.get("id")) != (item.get("source"), item.get("id")):
            uniq.setdefault((row.get("source"), row.get("id")), row)
    item["copies"] = sorted(uniq.values(), key=lambda r: rank(str(r.get("source", "")), order))
    donors = [d.item for d in sorted(copies, key=lambda d: rank(d.source, order))]
    for field in FILL:
        if str(item.get(field) or "").strip().lower() in EMPTY:
            value = next((d[field] for d in donors if str(d.get(field) or "").strip().lower() not in EMPTY), None)
            if value is not None:
                item[field] = value
    # у постов Telegram вместо названия бывает строка хэштегов
    if str(item.get("title", "")).startswith("#"):
        item["title"] = next((d["title"] for d in donors if d.get("title") and not d["title"].startswith("#")), item["title"])


# ---------- данные на диске ----------

def vacancy_text(path):
    try:
        return path.read_text(encoding="utf-8").split("## Текст вакансии", 1)[-1]
    except (OSError, UnicodeDecodeError):
        return ""


def load_days(root, since=""):
    """{дата: список из index.json}. Нечитаемый index.json пропускаем: чинить его дело fetch.py"""
    out = {}
    for path in sorted((root / "inbox").glob("*/index.json")):
        day = path.parent.name
        if not DAY_RE.fullmatch(day) or day < since:
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, list):
            out[day] = data
    return out


def load_docs(root, days, known=False):
    return [Doc(item, vacancy_text(root / item["file"]), day, known) for day, items in days.items() for item in items
            if isinstance(item, dict) and re.fullmatch(r"inbox/[\w.-]+/[\w.-]+\.md", str(item.get("file")))]


def write_index(root, day, items):
    write_atomic(root / "inbox" / day / "index.json", json.dumps(items, ensure_ascii=False, indent=1))


def used_files(root, docs):
    """Файлы вакансий, по которым есть письмо или строка в tracker.csv"""
    stems = [re.sub(r"^zakaz-", "", p.stem) for p in (root / "letters").glob("*/*.txt")]
    try:
        with (root / "tracker.csv").open(encoding="utf-8", newline="") as fh:
            urls = {(row.get("ссылка") or "").strip() for row in csv.DictReader(fh)}
    except OSError:
        urls = set()
    out = set()
    for d in docs:
        base = f"{d.source}-{d.item.get('id')}"
        if d.item.get("url") in urls or any(s == base or s.startswith(base + "-") for s in stems):
            out.add(d.item["file"])
    return out


def merge_ui(ui, main_file, copy_files, used):
    """Отметки «просмотрено», «скрыто», «избранное» с копий переезжают на главную"""
    marks = [ui.get(f) or {} for f in (main_file, *copy_files)]
    merged = {k: True for k in ("seen", "starred", "hidden") if any(m.get(k) for m in marks)}
    if merged.get("starred") or main_file in used:
        merged.pop("hidden", None)
    if (ui.get(main_file) or {}).get("hidden"):
        merged["hidden"] = True
    for f in copy_files:
        ui.pop(f, None)
    if merged:
        ui[main_file] = {**(ui.get(main_file) or {}), **merged}


def plan(root, order):
    """(дни, [(главная, копии)], файлы с письмом или откликом) по всему, что лежит в inbox/"""
    days = load_days(root)
    docs = load_docs(root, days)
    used = used_files(root, docs)
    out = []
    for group in find_groups(docs):
        main = pick_main(group, order, used)
        out.append((main, [d for d in group if d is not main]))
    return days, out, used


def clean(root, order, days, groups, used):
    """Убирает копии из ленты. Прежние index.json, ui.json и файлы копий складывает в state/dups/<время>/"""
    keep = root / "state" / "dups" / f"{dt.datetime.now():%Y%m%d-%H%M%S}"
    touched = {d.date for main, copies in groups for d in (main, *copies)}
    for day in touched:
        (keep / day).mkdir(parents=True, exist_ok=True)
        shutil.copy2(root / "inbox" / day / "index.json", keep / day / "index.json")
    ui_path = root / "state" / "ui.json"
    ui = None
    if ui_path.exists():
        shutil.copy2(ui_path, keep / "ui.json")
        try:
            ui = json.loads(ui_path.read_text(encoding="utf-8"))
        except ValueError:
            ui = None
    gone = set()
    for main, copies in groups:
        attach(main, copies, order)
        files = [d.item["file"] for d in copies]
        gone.update(files)
        if isinstance(ui, dict):
            merge_ui(ui, main.item["file"], files, used)
    for day in sorted(touched):
        write_index(root, day, [i for i in days[day] if not (isinstance(i, dict) and i.get("file") in gone)])
    if isinstance(ui, dict):
        write_atomic(ui_path, json.dumps(ui, ensure_ascii=False, indent=1) + "\n")
    for file in sorted(gone):
        src = root / file
        if src.exists():
            shutil.move(str(src), str(keep / src.parent.name / src.name))
    return keep


def describe(doc):
    item = doc.item
    return f"{doc.date} {doc.source}-{item.get('id')} «{str(item.get('title', ''))[:70]}» {str(item.get('company') or '')[:30]} [{doc.n} сл.]"


def main():
    parser = argparse.ArgumentParser(description="Склеить копии одной вакансии в inbox/")
    parser.add_argument("--apply", action="store_true", help="склеить (без ключа только показать)")
    parser.add_argument("--root", default="", help="папка данных, по умолчанию корень репозитория")
    args = parser.parse_args()
    root = pathlib.Path(args.root).expanduser().resolve() if args.root else CODE_ROOT
    cfg_path = root / "config.json"
    cfg = json.loads(cfg_path.read_text(encoding="utf-8")) if cfg_path.exists() else {}
    order = rank_order(cfg)

    def work():
        days, groups, used = plan(root, order)
        for main_doc, copies in sorted(groups, key=lambda g: (g[0].date, g[0].item["file"])):
            print(("* " if main_doc.item["file"] in used else "  ") + describe(main_doc))
            for doc in copies:
                print("      - " + describe(doc))
        total, extra = sum(len(v) for v in days.values()), sum(len(c) for _, c in groups)
        print(f"\nВакансий {total}, групп копий {len(groups)}, лишних {extra}, останется {total - extra}.")
        if args.apply and groups:
            print(f"Склеено. Прежние файлы: {clean(root, order, days, groups, used)}")
        elif groups:
            print("Это только показ. Склеить: python3 scripts/dedup.py --apply")

    if not args.apply:
        return work()
    from fetch import state_lock  # fetch импортирует этот модуль, поэтому не вверху
    with state_lock(root) as free:
        if not free:
            print("Идёт сбор, дождитесь его конца.", file=sys.stderr)
            raise SystemExit(FETCH_BUSY)
        return work()


if __name__ == "__main__":
    main()
