"""Причал: локальный веб-интерфейс поиска работы.

Запуск: python3 scripts/web.py  (откроет http://127.0.0.1:8777 или следующий свободный порт)
Ключи: --port N, --no-browser, --root <папка с данными>, --demo (временная копия examples/demo).

Экраны: Лента (вакансии и заказы из inbox/ с оценками), Письма (правка, варианты,
проверка фактов), Отклики (канбан по tracker.csv), Настройки, Онбординг.
Фронт лежит в scripts/ui/ (index.html, app.js, style.css), сборки нет.

Читает inbox/, digest/, letters/, tracker.csv, profile/, config.json.
Пишет только: tracker.csv (статусы, заметки), state/ui.json (просмотрено/скрыто/избранное),
state/settings.json (режим ИИ), state/ai.json и state/secrets.json (своя нейросеть),
state/jobs/ (логи задач ИИ и сбора), digest/<дата>-scores.* (оценка), letters/<дата>/*.txt
и *.facts.json (по кнопкам «Сохранить», «Это правда», «Черновик по шаблону»), а в онбординге
и настройках profile/ (в том числе profile/letter-template.md) и config.json (редактор
источников; старый файл перед первой правкой сохраняется как <имя>.bak-<время>).
Кнопка «Собрать сейчас» запускает scripts/fetch.py --section <секция> --root <папка данных> в фоне.
Никуда не откликается и ничего не отправляет.

Письма и оценку по кнопке делает выбранный ИИ-помощник (state/settings.json, ai_mode):
- claude: Claude Code (`claude -p`) в корне репозитория по правилам агентов из .claude/agents/;
- local / api: своя нейросеть через scripts/llm.py (Ollama, LM Studio, OpenAI-совместимый API,
  Anthropic). Запрос собирает и ответ записывает scripts/aitasks.py, у модели нет инструментов.
  Настройки в state/ai.json, ключи в state/secrets.json (права 600), во фронт ключ не отдаётся;
- none: без ИИ, балл по словам, письмо можно собрать по шаблону profile/letter-template.md (scripts/lettertpl.py).
"""
import argparse
import atexit
import base64
import csv
import datetime as dt
import html
import io
import json
import os
import pathlib
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import http.client
import urllib.error
import urllib.parse
import webbrowser
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

CODE_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(CODE_ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(CODE_ROOT / "scripts"))
import rubric  # noqa: E402  рубрика баллов v1: итог по осям считает код
import llm  # noqa: E402  своя нейросеть: OpenAI-совместимый API и Anthropic
import aitasks  # noqa: E402  задачи ИИ без инструментов: оценка, письмо, проверка фактов
import common  # noqa: E402  public_fetch: проверка своих сайтов без локальных и частных адресов
import dedup  # noqa: E402  копии одной вакансии: порядок площадок source_rank
import lettertpl  # noqa: E402  черновик письма по шаблону в режиме «без ИИ»
import srcedit  # noqa: E402  редактор источников: схема config.json, фильтры словами, проверки
UI_DIR = CODE_ROOT / "scripts" / "ui"
STATIC = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "application/javascript; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
}

URL_RE = re.compile(r"https?://[^\s|,)>\]]+")
PATH_RE = re.compile(r"letters/[^\s;,]+?\.txt")
DAY_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
# хвосты в именах писем, которые означают «тот же отклик, другой вариант текста»
SUFFIX_RE = re.compile(r"(?:-(?:v\d+|short|long|answers|otvety))+$")
HELLO_RE = re.compile(r"^(здравствуйте|добрый|привет|чат,|===)", re.I)
LOCK = threading.Lock()
STATUSES = ["к отклику", "откликнулся", "ответили", "тестовое", "интервью", "оффер", "отказ", "не интересно"]
HEADER = "дата,компания,роль,источник,ссылка,версия резюме,статус,напомнить,ответ,интервью,заметки,письмо".split(",")
# статусы, после которых считаем, что отклик в компанию уже был
NOT_APPLIED = {"", "к отклику", "письмо готово", "не интересно"}
JOB_TIMEOUT = 15 * 60
MAX_JOBS = 2  # одновременно идущих задач Claude Code
MAX_BUDGET_USD = "1"  # потолок расходов одной задачи claude -p (--max-budget-usd)
# потолок ходов агента (--max-turns): письмо с проверкой длиннее, оценка одной вакансии короче
MAX_TURNS = {"letter": 60, "factcheck": 40, "score_file": 30, "score_date": 150}
MAX_JSON_BODY = 1024 * 1024  # тело обычного JSON-запроса
MAX_RESUME_BYTES = 10 * 1024 * 1024  # файл резюме при загрузке
# резюме приходит в JSON как base64: это на треть больше самого файла, плюс имя и запас
MAX_UPLOAD_BODY = (MAX_RESUME_BYTES + 2) // 3 * 4 + 64 * 1024
MAX_RESUME_TEXT = 200 * 1024  # сколько текста берём из pdftotext/textutil
RESUME_EXT = ("txt", "md", "docx", "pdf")
# имя письма: буквы, цифры, _ . - (без пробелов, запятых, скобок, звёздочек и переводов строки).
# Имя попадает в маску Edit(...) у claude -p: лишний символ там расширил бы права агента
LETTER_NAME = r"[\w.-]{1,120}\.txt"
EDITABLE_RE = re.compile(r"letters/\d{4}-\d{2}-\d{2}/" + LETTER_NAME)
# маска для --allowedTools: путь из безопасных символов, в конце можно /**
SAFE_GLOB_RE = re.compile(r"[\w.-]+(?:/[\w.-]+)*(?:/\*\*)?")
# абсолютный путь для маски Read(...): те же безопасные символы и буквы с отдельным знаком (й, ё на macOS)
SAFE_ABS_RE = re.compile(r"(?:/[\w.\u0300-\u036f-]+)+")
DEMO = {"on": False, "src": None}  # --demo работает с временной копией examples/demo

# пути к данным: по умолчанию корень репозитория, --root/--demo меняют
ROOT = INBOX = DIGEST = LETTERS = PROFILE = TRACKER = UI_STATE = SETTINGS = JOBS_DIR = CONFIG = None
AI_FILE = SECRETS_FILE = None


def set_root(root):
    global ROOT, INBOX, DIGEST, LETTERS, PROFILE, TRACKER, UI_STATE, SETTINGS, JOBS_DIR, CONFIG, AI_FILE, SECRETS_FILE
    ROOT = pathlib.Path(root).expanduser().resolve()
    INBOX, DIGEST, LETTERS, PROFILE = ROOT / "inbox", ROOT / "digest", ROOT / "letters", ROOT / "profile"
    TRACKER, CONFIG = ROOT / "tracker.csv", ROOT / "config.json"
    UI_STATE, SETTINGS, JOBS_DIR = ROOT / "state" / "ui.json", ROOT / "state" / "settings.json", ROOT / "state" / "jobs"
    # настройки своей нейросети и ключи: state/ в .gitignore, ключи с правами 600
    AI_FILE, SECRETS_FILE = ROOT / "state" / "ai.json", ROOT / "state" / "secrets.json"


set_root(CODE_ROOT)


def is_repo_root():
    """Генерация через Claude Code только в корне репозитория: там лежат агенты и CLAUDE.md"""
    return ROOT == CODE_ROOT


def rel(path):
    return pathlib.Path(path).relative_to(ROOT).as_posix()


def read_json(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


# свои записи сервера в охраняемые файлы (config.json, profile/...): путь от корня данных -> (mtime_ns, размер)
# после записи (None: сервер файл удалил). Задача ИИ, которая шла в это время, не должна получить за них
# «изменила файлы вне letters/»
OWN_WRITES = {}
# снимки охраняемых файлов идущих задач ИИ: id задачи -> guard_snapshot() на старте
RUNNING_GUARDS = {}
# id задачи -> пути, которые за время задачи поменял кто-то кроме сервера, а сервер потом перезаписал
# (сохранил источники, трекер, профиль). Перезапись прячет чужую правку, поэтому в outside они идут всегда
TAMPERED = {}
_NO_WRITE = object()


def file_state(path):
    """(mtime_ns, размер) файла или None, если его нет. Симлинк разворачиваем, как guard_snapshot"""
    try:
        st = pathlib.Path(path).stat()
    except OSError:
        return None
    return (st.st_mtime_ns, st.st_size)


def guard_name(path):
    """Путь от корня данных или пустая строка, если файл вне его"""
    path = pathlib.Path(path)
    try:
        return path.relative_to(ROOT).as_posix()
    except ValueError:
        pass
    try:
        # путь через симлинк на папку (/var и /private/var на macOS): сам файл не разворачиваем
        return (path.parent.resolve() / path.name).relative_to(ROOT).as_posix()
    except (ValueError, OSError):
        return ""


def is_guarded(name):
    """Попадает ли путь (от корня данных) в guard_snapshot"""
    parts = name.split("/")
    if len(parts) == 1:
        return name in GUARDED_FILES
    return parts[0] in GUARDED and "__pycache__" not in parts and not (parts[0] == "examples" and "state" in parts)


def check_guarded(path):
    """Вызывать перед своей записью в файл. Если охраняемый файл с начала идущей задачи поменял не сервер
    (состояние не совпадает ни со снимком задачи, ни с последней своей записью), помечаем его у этой задачи:
    после нашей записи чужая правка иначе стала бы невидна. Возвращает id задач, у которых пометили"""
    name = guard_name(path)
    if not name or not is_guarded(name):
        return set()
    cur, own = file_state(path), OWN_WRITES.get(name, _NO_WRITE)
    hit = set()
    for job_id, snap in list(RUNNING_GUARDS.items()):
        if cur != snap.get(name) and cur != own:
            TAMPERED.setdefault(job_id, set()).add(name)
            hit.add(job_id)
    return hit


def guard_begin(job):
    """Снимки на старте задачи ИИ: файлы letters/ и digest/ и охраняемые файлы. Снимок охраняемых
    запоминаем, по нему check_guarded ловит чужие правки до своей записи"""
    guard_before = guard_snapshot()
    RUNNING_GUARDS[job["id"]] = guard_before
    return snapshot(), guard_before


def note_own_write(path):
    """Запомнить, что файл только что записал сам web.py (или модуль по его просьбе, например lettertpl).
    Вызывать сразу после записи, а перед записью check_guarded. Файлы вне корня данных пропускаем"""
    name, state = guard_name(path), file_state(path)
    if name and state is not None:
        OWN_WRITES[name] = state


def note_own_delete(path):
    """Сервер сам удалил файл (симлинк резюме перед заменой обычным файлом)"""
    name = guard_name(path)
    if name:
        OWN_WRITES[name] = None


def write_atomic(path, text):
    """Пишет во временный файл рядом и подменяет: при сбое старый файл остаётся целым.
    Если путь это симлинк, пишем в файл, на который он указывает, а ссылку не трогаем"""
    path = orig = pathlib.Path(path)
    check_guarded(orig)
    if path.is_symlink():
        path = path.resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix="." + path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
            fh.write(text)
        if path.exists():
            shutil.copymode(str(path), tmp)
        os.replace(tmp, str(path))
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    note_own_write(orig)


def read_text(path, default=""):
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return default


def write_json(path, data, indent=1):
    write_atomic(path, json.dumps(data, ensure_ascii=False, indent=indent) + "\n")


def is_editable(path_rel):
    """Править можно только письма в letters/<ГГГГ-ММ-ДД>/, образцы вроде letters/examples только читаем"""
    path_rel = path_rel or ""
    return bool(EDITABLE_RE.fullmatch(path_rel)) and ".." not in path_rel and not path_rel.rsplit("/", 1)[-1].startswith(".")


def as_score(value):
    """Балл из json приводим к числу: туда пишет ИИ, строке доверять нельзя"""
    if isinstance(value, bool):
        return None
    try:
        v = float(str(value).replace(",", "."))
    except (TypeError, ValueError):
        return None
    return v if 0 <= v <= 10 else None


def add_workdays(day, n):
    while n:
        day += dt.timedelta(days=1)
        if day.weekday() < 5:
            n -= 1
    return day


def norm_company(name):
    name = re.sub(r"\(.*?\)", " ", (name or "").lower())
    name = re.sub(r"\b(ооо|ао|пао|зао|ип|llc|ltd|inc)\b|[\"«»'.,]", " ", name)
    name = " ".join(name.split())
    return "" if name in ("", "не указана", "компания не указана") else name


_CACHE = {}


def cached(key, paths, fn):
    """Значение пересчитывается, только если поменялся какой-то из файлов"""
    sig = []
    for p in paths:
        try:
            sig.append(p.stat().st_mtime_ns)
        except OSError:
            sig.append(0)
    sig = (str(ROOT), tuple(sig))
    hit = _CACHE.get(key)
    if hit and hit[0] == sig:
        return hit[1]
    value = fn()
    _CACHE[key] = (sig, value)
    return value


# ---------- навыки: словарь технологий и расчёт «по словам» ----------

TECH = [
    ("Python", r"python|питон"),
    ("Django", r"django|джанго"),
    ("DRF", r"\bdrf\b|django rest framework"),
    ("FastAPI", r"fast\s?api"),
    ("Flask", r"\bflask\b"),
    ("aiohttp", r"aiohttp"),
    ("asyncio", r"asyncio|async\s?/\s?await"),
    ("Celery", r"celery"),
    ("Redis", r"\bredis\b"),
    ("PostgreSQL", r"postgres|\bpsql\b"),
    ("MySQL", r"mysql"),
    ("SQL", r"\bsql\b"),
    ("MongoDB", r"mongo"),
    ("ClickHouse", r"click\s?house"),
    ("Elasticsearch", r"elastic\s?search|opensearch"),
    ("Kafka", r"kafka"),
    ("RabbitMQ", r"rabbit"),
    ("Docker", r"docker"),
    ("Kubernetes", r"kubernetes|\bk8s\b|\bhelm\b"),
    ("CI/CD", r"ci\s?/\s?cd|gitlab[\s-]?ci|github actions|jenkins"),
    ("Git", r"\bgit\b|gitlab|github"),
    ("Linux", r"linux"),
    ("Nginx", r"nginx"),
    ("pytest", r"pytest"),
    ("SQLAlchemy", r"sqlalchemy"),
    ("Alembic", r"alembic"),
    ("Pydantic", r"pydantic"),
    ("gRPC", r"grpc|protobuf"),
    ("GraphQL", r"graphql"),
    ("REST API", r"\brest\b|restful"),
    ("aiogram", r"aiogram"),
    ("Telegram-боты", r"(?:telegram|телеграм)[\s-]?бот|bot api"),
    ("Go", r"(?-i:\bGo\b)|golang"),
    ("Java", r"\bjava\b(?!\s?script)"),
    ("Kotlin", r"kotlin"),
    ("JavaScript", r"javascript"),
    ("TypeScript", r"typescript"),
    ("React", r"\breact\b"),
    ("Vue", r"\bvue"),
    ("Node.js", r"node\.?js"),
    ("PHP", r"\bphp\b"),
    ("Laravel", r"laravel"),
    ("C++", r"c\+\+"),
    ("C#", r"(?<![\w])c#|\.net\b"),
    ("Rust", r"\brust\b"),
    ("Ruby", r"\bruby\b"),
    ("1С", r"(?<![\w])1[сc](?![\w])"),
    ("AWS", r"\baws\b"),
    ("S3", r"\bs3\b"),
    ("Terraform", r"terraform"),
    ("Ansible", r"ansible"),
    ("Prometheus", r"prometheus"),
    ("Grafana", r"grafana"),
    ("Airflow", r"airflow"),
    ("Spark", r"\bspark\b|pyspark"),
    ("Pandas", r"pandas"),
    ("NumPy", r"numpy"),
    ("LLM", r"\bllm|openai|langchain|chatgpt"),
    ("Selenium", r"selenium|playwright"),
    ("Парсинг", r"парсинг|парсер|scraping|beautifulsoup|scrapy"),
    ("Микросервисы", r"микросервис|microservice"),
    ("HTML/CSS", r"\bhtml\b|\bcss\b"),
    ("Bitrix", r"bitrix|битрикс"),
    ("WordPress", r"wordpress"),
]
TECH_RE = [(label, re.compile(rx, re.I)) for label, rx in TECH]


def find_tech(text):
    return [label for label, rx in TECH_RE if rx.search(text or "")]


def profile_files():
    return [PROFILE / "rules.md", PROFILE / "resume-short.md", PROFILE / "resume-long.md"]


def profile_skills():
    """Навыки владельца: строки про стек из rules.md и резюме"""
    def calc():
        rules = read_text(PROFILE / "rules.md")
        stack_lines = [ln for ln in rules.splitlines() if re.search(r"стек|сильн|навык|skills", ln, re.I)]
        text = "\n".join(stack_lines + [read_text(PROFILE / "resume-short.md"), read_text(PROFILE / "resume-long.md")])
        return find_tech(text)
    return cached("skills", profile_files(), calc)


def vacancy_text(path):
    """Текст вакансии без раздутой строки «Навыки» (у некоторых сайтов там весь каталог технологий)"""
    def calc():
        lines = []
        for ln in read_text(path).splitlines():
            if ln.startswith("- Навыки:") and ln.count(",") > 25:
                continue
            if ln.startswith(("- Ссылка:", "- Источник:")):
                continue
            lines.append(ln)
        return "\n".join(lines)
    return cached("vac:" + str(path), [path], calc)


def word_match(path, skills):
    # поиск технологий по тексту дорогой (65 выражений на файл), поэтому кэш по времени изменения
    found = cached("tech:" + str(path), [path], lambda: find_tech(vacancy_text(path)))
    match = [t for t in found if t in skills]
    gaps = [t for t in found if t not in skills]
    return match, gaps


def word_score(match, gaps, kind):
    """Балл «без ИИ»: доля совпавших технологий с поправкой на малое число совпадений.
    Он грубый и обычно завышен, поэтому вердикта «откликаться» или «брать» не даёт:
    в ленте такие вакансии идут отдельной группой «Без оценки ИИ»"""
    m, g = len(match), len(gaps)
    if m + g == 0:
        return None, ""
    score = round(10 * m / (m + g + 1), 1)
    return score, "можно" if score >= 5 else "мимо"


# ---------- оценки ----------

def parse_scores(date, url_to_file):
    """Балл, вердикт, причина, разбор и TOP из digest/<дата>-scores.json или .md"""
    scores, analysis, top = {}, {}, set()
    data = read_json(DIGEST / f"{date}-scores.json", None)
    if isinstance(data, list):
        for row in data:
            if isinstance(row, dict) and row.get("file"):
                scores[row["file"]] = row
    md_path = DIGEST / f"{date}-scores.md"
    md = read_text(md_path)
    # таблица из .md дополняет json: если json появился с частью записей (оценка одной вакансии
    # кнопкой), остальные оценки дня берём из .md, json при этом главнее
    if md:
        for line in md.splitlines():
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            if len(cells) < 4 or not re.fullmatch(r"\d+(?:[.,]\d+)?", cells[0]):
                continue
            row = {"score": as_score(cells[0]), "verdict": cells[1], "why": cells[-1]}
            for url in URL_RE.findall(line):
                file = url_to_file.get(url.rstrip(".,"))
                if file and file not in scores:
                    scores[file] = row
            for file in re.findall(r"inbox/[\w\-./]+\.md", line):
                scores.setdefault(file, row)
    for block in re.split(r"\n(?=###? )", md):
        m = re.search(r"Файл:\s*`?(inbox/[\w\-./]+\.md)", block)
        if m and block.startswith("###"):
            analysis[m.group(1)] = block.strip()
    for m in re.finditer(r"TOP(?:_FREELANCE)?:\s*(\[.*?\])", md, re.S):
        try:
            top.update(json.loads(m.group(1)))
        except ValueError:
            pass
    return scores, analysis, top


def day_scores(date):
    """parse_scores с кэшем по времени изменения файлов"""
    files = [DIGEST / f"{date}-scores.json", DIGEST / f"{date}-scores.md", INBOX / date / "index.json"]

    def calc():
        index = read_json(INBOX / date / "index.json", [])
        return parse_scores(date, {i.get("url"): i.get("file") for i in index if isinstance(i, dict)})
    return cached("scores:" + date, files, calc)


def day_top(rows, md_top, index):
    """Файлы с пометкой «топ»: у записей с осями по текущим весам (как rubric.top_lists),
    у старых записей и заказов из строк TOP в scores.md. Копии, убранные из index.json, мест не занимают"""
    items = {i.get("file"): i for i in index if isinstance(i, dict)}
    live = []
    for file, row in rows.items():
        res = rubric_result(row) if file in items else None
        if res:
            flags = as_list(row.get("flags"))
            if items[file].get("copies"):
                # агент пометил дублем каждую копию, а осталась одна: пометка больше не нужна
                flags = [f for f in flags if not f.lower().startswith("дубль")]
            live.append({"file": file, "axes": row["axes"], "score": res["score"], "verdict": res["verdict"],
                         "base": res["base"], "flags": flags})
    top = {f for f in md_top if not rubric.has_axes(rows.get(f))}
    return top | set(rubric.top_lists(live)[0])


def rules_weights():
    """Веса осей и пороги вердикта из «## Веса оценки» в profile/rules.md (кэш по времени изменения)"""
    return rules_weights_full()[:2]


def rules_weights_full():
    """(weights, thresholds, warnings): warnings это строки раздела, которые не удалось прочитать"""
    path = PROFILE / "rules.md"

    def calc():
        warnings = []
        weights, thresholds = rubric.parse_weights(read_text(path), warnings)
        return weights, thresholds, warnings
    return cached("weights", [path], calc)


def rubric_result(row):
    """Итог записи с осями (рубрика v1) по текущим весам; для старых записей None"""
    if not rubric.has_axes(row):
        return None
    weights, thresholds = rules_weights()
    return rubric.compute(row, weights, thresholds)


def as_list(value):
    if isinstance(value, list):
        return [str(x) for x in value if str(x).strip()]
    if isinstance(value, str) and value.strip():
        return [x.strip() for x in value.split(",") if x.strip()]
    return []


def score_info(file, kind, skills=None):
    """Балл и совпадения для файла вакансии: из оценки ИИ, а если её нет, по словам"""
    parts = file.split("/")
    date = parts[1] if len(parts) > 2 else ""
    row = day_scores(date)[0].get(file, {}) if date else {}
    skills = profile_skills() if skills is None else skills
    match, gaps = as_list(row.get("match")), as_list(row.get("gaps"))
    words_match, words_gaps = word_match(ROOT / file, skills)
    if not row.get("match") and not row.get("gaps"):
        match, gaps = words_match, words_gaps
    res = rubric_result(row)
    ai_score = res["score"] if res else as_score(row.get("score"))
    verdict = res["verdict"] if res else str(row.get("verdict") or "")
    info = {"score": ai_score, "verdict": verdict, "why": str(row.get("why") or ""),
            "match": match, "gaps": gaps, "score_src": "ai" if ai_score is not None else "",
            "rubric": bool(res), "confidence": res["confidence"] if res else "",
            "capped": bool(res and res["capped"])}
    if info["score"] is None:
        score, verdict = word_score(words_match, words_gaps, kind)
        if score is not None:
            info.update(score=score, verdict=verdict, score_src="words")
    return info, row


# ---------- письма ----------

def letters_index():
    out = {}
    if LETTERS.exists():
        for path in sorted(LETTERS.glob("*/*.txt")):
            if not DAY_RE.fullmatch(path.parent.name):
                continue
            out.setdefault(path.stem, []).append(rel(path))
    return out


def copies_of(item):
    """Копии вакансии с других площадок, которые убрал из ленты dedup.py"""
    copies = item.get("copies")
    return [c for c in copies if isinstance(c, dict)] if isinstance(copies, list) else []


def letters_for(item, index):
    """Письма вакансии, в том числе написанные под копию с другой площадки"""
    bases = [f"{i.get('source')}-{i.get('id')}" for i in (item, *copies_of(item))]
    found = []
    for stem, paths in index.items():
        s = stem[len("zakaz-"):] if stem.startswith("zakaz-") else stem
        if any(s == base or s.startswith(base + "-") for base in bases):
            found += paths
    return found


def is_aux(path):
    """Анкеты и ответы на вопросы: показываем после основного письма"""
    stem = pathlib.Path(path).stem
    return stem.startswith("anketa-") or stem.endswith("-answers")


def order_letters(paths):
    # свежие сверху, анкеты и ответы после писем
    return sorted(sorted(set(paths), reverse=True), key=is_aux)


def letter_info(path_rel):
    """Что за отклик, по первым строкам письма: описание, название, ссылка, источник"""
    if not safe_letter_rel(path_rel):
        return {}
    text = read_text(ROOT / path_rel, None)
    if text is None:
        return {}
    lines = [ln.strip() for ln in text.splitlines()[:8]]
    first = next((ln for ln in lines if ln), "")
    info = {"summary": "", "title": "", "url": "", "source": "", "kind": "вакансия"}
    if first and not HELLO_RE.match(first):
        info["summary"] = first
    for ln in lines:
        m = re.match(r"(Название заказа|Тема):\s*(.+)", ln)
        if m and not info["title"]:
            info["title"] = m.group(2)
    m = URL_RE.search("\n".join(lines[:3]))
    if m:
        info["url"] = m.group(0).rstrip(".,")
    low = first.lower()
    for prefix, source in (("kwork", "kwork"), ("telegram", "telegram"), ("личка", "личка"),
                           ("кому:", "e-mail"), ("анкета", "анкета")):
        if low.startswith(prefix):
            info["source"] = source
    stem = pathlib.Path(path_rel).stem
    if (stem.startswith(("kwork-", "zakaz-")) or low.startswith(("kwork", "заказ:"))
            or "фриланс-заказ" in text[:800].lower() or (low.startswith("личка:") and re.search(r"бюджет|стоимост", low))):
        info["kind"] = "заказ"
    if not info["title"]:
        if info["summary"]:
            body = info["summary"].split(":", 1)[-1].strip()
            body = re.split(r"(?<=[^\d\s])\.\s", body)[0]
            info["title"] = body if len(body) <= 90 else body[:88].rstrip(" ,") + "…"
        else:
            info["title"] = stem.replace("-", " ").capitalize()
    return info


def letter_path(path_rel, must_exist=True):
    """Путь к письму внутри letters/, только .txt"""
    path_rel = (path_rel or "").strip().replace("\\", "/")
    path = (ROOT / path_rel).resolve()
    base = LETTERS.resolve()
    if base not in path.parents or path.suffix != ".txt" or (must_exist and not path.is_file()):
        raise ValueError("нет такого письма")
    return path


def read_letters(paths):
    out = []
    for path_rel in paths:
        try:
            path = letter_path(path_rel)
        except ValueError:
            continue
        out.append({"name": path.name, "path": str(path), "rel": rel_or_str(path), "text": read_text(path)})
    return out


def rel_or_str(path):
    try:
        return pathlib.Path(path).relative_to(ROOT).as_posix()
    except ValueError:
        return str(path)


def facts_path(path):
    return path.with_name(path.stem + ".facts.json")


def facts_summary(path_rel):
    data = read_json(facts_path(ROOT / path_rel), None)
    if not isinstance(data, dict) or not isinstance(data.get("claims"), list):
        return None
    out = {"confirmed": 0, "unconfirmed": 0, "removed": 0, "checked": data.get("checked", "")}
    for claim in data["claims"]:
        status = (claim or {}).get("status") if isinstance(claim, dict) else ""
        if status in out:
            out[status] += 1
    return out


VARIANT_LABELS = {"short": "Коротко", "long": "Подробнее", "answers": "Ответы", "otvety": "Ответы"}


def variant_label(path_rel):
    stem = pathlib.Path(path_rel).stem
    if stem.startswith("anketa-"):
        return "Анкета"
    m = SUFFIX_RE.search(stem)
    if not m:
        return "Основное"
    parts = [p for p in m.group(0).split("-") if p]
    words = [VARIANT_LABELS.get(p) or ("версия " + p[1:] if re.fullmatch(r"v\d+", p) else p) for p in parts]
    label = ", ".join(words)
    return label[:1].upper() + label[1:]


# ---------- трекер ----------

def read_tracker():
    if not TRACKER.exists():
        return [], []
    with TRACKER.open(encoding="utf-8", newline="") as fh:
        rows = list(csv.reader(fh))
    return (rows[0], rows[1:]) if rows else ([], [])


def cell(row, col, name):
    i = col.get(name)
    return row[i].strip() if i is not None and i < len(row) else ""


def safe_letter_rel(path_rel):
    """Путь к письму из трекера или запроса: только внутри letters/, без «..»"""
    if not isinstance(path_rel, str) or not PATH_RE.fullmatch(path_rel) or ".." in path_rel.split("/"):
        return False
    try:
        letter_path(path_rel, must_exist=False)
    except (ValueError, OSError):
        return False
    return True


def row_letters(row, col):
    return {p for p in PATH_RE.findall(cell(row, col, "письмо") + " " + cell(row, col, "заметки")) if safe_letter_rel(p)}


def row_key(row, col):
    return cell(row, col, "компания") + "|" + cell(row, col, "роль")


def find_row(header, rows, url="", letters=(), rowkey="", copy_urls=()):
    """Строка трекера по ссылке (своей, потом копий), по пути к письму или по «компания|роль»"""
    col = {name: i for i, name in enumerate(header)}
    letters = set(letters or ())
    for link in (url, *copy_urls):
        link = (link or "").strip()
        for row in rows if link else ():
            if cell(row, col, "ссылка") == link:
                return row
    if letters:
        for row in rows:
            if row_letters(row, col) & letters:
                return row
    if rowkey:
        for row in rows:
            if row_key(row, col) == rowkey:
                return row
    return None


def update_app(payload):
    """Меняет статус и/или заметку отклика. Нет строки в трекере: создаёт"""
    status, notes = payload.get("status"), payload.get("notes")
    if status is not None and status not in STATUSES + [""]:
        raise ValueError("статус не из списка")
    url = (payload.get("url") or "").strip()
    letters = [p for p in payload.get("letters") or [] if safe_letter_rel(p)]
    if not url and not letters and not payload.get("rowkey"):
        raise ValueError("нужна ссылка, письмо или строка трекера")
    with LOCK:
        header, rows = read_tracker()
        header = header or HEADER[:]
        for name in HEADER:
            if name not in header:
                header.append(name)
        col = {name: i for i, name in enumerate(header)}
        row = find_row(header, rows, url, letters, payload.get("rowkey", ""), copy_urls(url))
        today = dt.date.today()
        if row is None:
            if not status and not notes:
                return {}
            row = [""] * len(header)
            row[col["дата"]] = payload.get("date") or today.isoformat()
            row[col["компания"]] = payload.get("company", "")
            row[col["роль"]] = payload.get("title", "")
            row[col["источник"]] = payload.get("source", "")
            row[col["ссылка"]] = url
            rows.append(row)
        row += [""] * (len(header) - len(row))
        if letters and not row[col["письмо"]].strip():
            row[col["письмо"]] = "; ".join(letters)
        if status is not None:
            old = row[col["статус"]].strip()
            # нестандартный статус («тестовое: часть 1 сдана...») не теряем, а уносим в заметки
            if old and old not in STATUSES + ["письмо готово"] and old != status:
                row[col["заметки"]] = "; ".join(x for x in (f"было: {old}", row[col["заметки"]].strip()) if x)
            row[col["статус"]] = status
            if status == "откликнулся" and old != "откликнулся":
                row[col["дата"]] = today.isoformat()
                row[col["напомнить"]] = add_workdays(today, 5).isoformat()
            elif status != "откликнулся":
                row[col["напомнить"]] = ""
            if status in ("ответили", "тестовое", "интервью", "оффер", "отказ") and not row[col["ответ"]]:
                row[col["ответ"]] = today.isoformat()
        if notes is not None:
            row[col["заметки"]] = " ".join(str(notes).split())
        buf = io.StringIO()
        csv.writer(buf).writerows([header] + rows)
        write_atomic(TRACKER, buf.getvalue())
        return dict(zip(header, row))


def set_ui(payload):
    file = payload.get("file", "")
    if not file.startswith("inbox/"):
        raise ValueError("bad file")
    with LOCK:
        state = read_json(UI_STATE, None)
        if not isinstance(state, dict):
            # файл испорчен: не затираем отметки молча, а откладываем копию рядом
            if UI_STATE.exists():
                backup(UI_STATE)
            state = {}
        entry = state.setdefault(file, {})
        for key in ("seen", "hidden", "starred"):
            if key in payload:
                entry[key] = bool(payload[key])
        write_json(UI_STATE, state)
        return entry


# ---------- отклики: трекер + письма ----------

def kind_of(item):
    if item.get("kind"):
        return item["kind"]
    head = read_text(ROOT / item.get("file", ""))[:600]
    m = re.search(r"^- Тип: (.+)$", head, re.M)
    return m.group(1).strip() if m else "вакансия"


def is_inbox_day(path):
    """Папка дня внутри inbox/, не символьная ссылка наружу"""
    try:
        return (path.is_dir() and not path.is_symlink() and DAY_RE.fullmatch(path.name) is not None
                and path.resolve().parent == INBOX.resolve())
    except OSError:
        return False


def inbox_days():
    return sorted((p for p in INBOX.glob("*") if is_inbox_day(p)), reverse=True) if INBOX.exists() else []


def best_link(item, order, applied_url=""):
    """Куда вести кнопку «Открыть»: лучшая по source_rank площадка из копий, а после отклика та,
    что записана в трекере"""
    links = [{"source": str(i.get("source") or ""), "url": str(i.get("url") or "")} for i in (item, *copies_of(item))]
    own = next((x for x in links if applied_url and x["url"].strip() == applied_url), None)
    return own or min((x for x in links if x["url"]), key=lambda x: dedup.rank(x["source"], order), default=links[0])


def copy_urls(url):
    """Ссылки той же вакансии на других площадках: отклик мог быть записан по любой из них"""
    by_base, by_url = inbox_map()
    item = by_base.get(by_url.get(url, ""), {}) if url else {}
    return [u for u in (item.get("url"), *(c.get("url") for c in copies_of(item))) if u and u != url]


def inbox_map():
    """({источник-id: вакансия}, {ссылка: источник-id}). Копии ведут на главную вакансию"""
    by_base, by_url, copies = {}, {}, []
    for day_dir in sorted(inbox_days()):
        for item in read_json(day_dir / "index.json", []):
            if not isinstance(item, dict):
                continue
            base = f"{item.get('source')}-{item.get('id')}"
            by_base[base] = {**item, "date": day_dir.name, "kind": kind_of(item)}
            if item.get("url"):
                by_url[item["url"].strip()] = base
            copies += [(c, base) for c in copies_of(item)]
    for c, base in copies:
        by_base.setdefault(f"{c.get('source')}-{c.get('id')}", by_base[base])
        if c.get("url"):
            by_url.setdefault(str(c["url"]).strip(), base)
    return by_base, by_url


def letter_groups(by_base):
    """Письма, сгруппированные по отклику: hh-123.txt и hh-123-short.txt, x.txt и x-v2.txt, anketa-x.txt"""
    groups, path_base = {}, {}
    if not LETTERS.exists():
        return groups, path_base
    for path in sorted(LETTERS.glob("*/*.txt")):
        if not DAY_RE.fullmatch(path.parent.name):
            continue
        path_rel, stem = rel(path), path.stem
        parts = (stem[len("zakaz-"):] if stem.startswith("zakaz-") else stem).split("-")
        item = next((by_base["-".join(parts[:i])] for i in range(2, len(parts) + 1) if "-".join(parts[:i]) in by_base), None)
        # письмо под копию идёт в отклик главной вакансии
        base = f"inbox:{item.get('source')}-{item.get('id')}" if item else None
        base = base or SUFFIX_RE.sub("", stem) or stem
        groups.setdefault(base, []).append(path_rel)
        path_base[path_rel] = base
    for base in [b for b in groups if b.startswith("anketa-")]:
        core = base[len("anketa-"):]
        target = next((b for b in groups if not b.startswith(("anketa-", "inbox:")) and b.startswith(core)), None)
        if target:
            for path_rel in groups.pop(base):
                groups[target].append(path_rel)
                path_base[path_rel] = target
    return groups, path_base


def applications():
    header, rows = read_tracker()
    col = {name: i for i, name in enumerate(header)}
    by_base, by_url = inbox_map()
    groups, path_base = letter_groups(by_base)
    used, apps = set(), []
    skills = profile_skills()

    def entry(**kw):
        letters = order_letters(kw.pop("letters"))
        info = letter_info(letters[0]) if letters else {}
        inbox = kw.pop("inbox") or {}
        out = {
            "date": kw.get("date") or inbox.get("date", ""),
            "title": kw.get("title") or inbox.get("title") or info.get("title", ""),
            "company": kw.get("company") or inbox.get("company", ""),
            "source": kw.get("source") or inbox.get("source") or info.get("source", ""),
            "kind": kw.get("kind") or inbox.get("kind") or info.get("kind") or "вакансия",
            "url": kw.get("url") or inbox.get("url") or info.get("url", ""),
            "salary": inbox.get("salary", ""),
            "formats": inbox.get("formats", ""),
            "file": inbox.get("file", ""),
            "summary": info.get("summary", ""),
            "letters": letters,
            "letter_date": max((pathlib.Path(p).parent.name for p in letters if DAY_RE.fullmatch(pathlib.Path(p).parent.name)), default=""),
            "facts": facts_summary(letters[0]) if letters else None,
            **{k: kw.get(k, "") for k in ("status", "remind", "answer", "notes", "rowkey", "interview")},
            "in_tracker": bool(kw.get("in_tracker")),
            "score": None, "verdict": "", "score_src": "",
        }
        if out["file"] and (ROOT / out["file"]).exists():
            sc, _ = score_info(out["file"], out["kind"], skills)
            out.update(score=sc["score"], verdict=sc["verdict"], score_src=sc["score_src"])
        return out

    for row in rows:
        if not any(c.strip() for c in row):
            continue
        url = cell(row, col, "ссылка")
        bases, extra = set(), []
        if url in by_url:
            bases.add("inbox:" + by_url[url])
        for path_rel in row_letters(row, col):
            if path_rel in path_base:
                bases.add(path_base[path_rel])
            elif safe_letter_rel(path_rel) and letter_path(path_rel, must_exist=False).is_file():
                extra.append(path_rel)
        used |= bases
        inbox_base = by_url.get(url) or next((b[6:] for b in bases if b.startswith("inbox:")), "")
        role = cell(row, col, "роль")
        apps.append(entry(
            letters=[p for b in bases for p in groups.get(b, [])] + extra,
            inbox=by_base.get(inbox_base),
            date=cell(row, col, "дата"), title=role, company=cell(row, col, "компания"),
            source=cell(row, col, "источник"), url=url,
            kind="заказ" if role.lower().startswith("заказ") else "",
            status=cell(row, col, "статус"), remind=cell(row, col, "напомнить"),
            answer=cell(row, col, "ответ"), notes=cell(row, col, "заметки"),
            interview=cell(row, col, "интервью"),
            rowkey=row_key(row, col), in_tracker=True,
        ))
    for base, paths in groups.items():
        if base in used:
            continue
        apps.append(entry(
            letters=paths,
            inbox=by_base.get(base[6:]) if base.startswith("inbox:") else None,
            date=max(pathlib.Path(p).parent.name for p in paths),
        ))
    seen_ids = set()
    for app in apps:
        app_id = app["url"] or (app["letters"][0] if app["letters"] else "row:" + app["rowkey"])
        while app_id in seen_ids:
            app_id += "+"
        seen_ids.add(app_id)
        app["id"] = app_id
    return apps


# ---------- вакансии из inbox ----------

def all_items():
    header, rows = read_tracker()
    col = {name: i for i, name in enumerate(header)}
    applied_companies = {norm_company(cell(r, col, "компания")) for r in rows
                         if cell(r, col, "статус") not in NOT_APPLIED} - {""}
    ui = read_json(UI_STATE, {})
    letters = letters_index()
    skills = profile_skills()
    cfg, _ = config_data()
    order = dedup.rank_order(cfg if isinstance(cfg, dict) else {})
    items = []
    for day_dir in inbox_days():
        index = read_json(day_dir / "index.json", [])
        day_rows, analysis, md_top = day_scores(day_dir.name)
        top = day_top(day_rows, md_top, index)
        for item in index:
            if not isinstance(item, dict):
                continue
            file = item.get("file", "")
            kind = kind_of(item)
            sc, row_sc = score_info(file, kind, skills)
            item_letters = letters_for(item, letters) if item.get("id") else []
            copies = copies_of(item)
            row = find_row(header, rows, item.get("url"), item_letters, copy_urls=[c.get("url") for c in copies])
            st = dict(zip(header, row)) if row else {}
            status = st.get("статус", "")
            items.append({
                **{k: item.get(k, "") for k in ("source", "id", "title", "company", "salary", "city",
                                                 "formats", "experience", "published", "url", "file", "section")},
                "date": day_dir.name,
                "kind": kind,
                "copies": [{k: str(c.get(k) or "") for k in ("source", "title", "company", "url", "date")} for c in copies],
                "open": best_link(item, order, st.get("ссылка", "").strip() if status not in NOT_APPLIED else ""),
                **sc,
                "top": file in top,
                "has_analysis": file in analysis,
                "has_details": any(row_sc.get(k) for k in ("requirements", "pros", "risks")),
                "letters": order_letters(item_letters),
                "status": status,
                "in_tracker": bool(row),
                "notes": st.get("заметки", ""),
                "applied_date": st.get("дата", "") if status not in NOT_APPLIED else "",
                "remind": st.get("напомнить", ""),
                "company_applied": status in NOT_APPLIED and norm_company(item.get("company")) in applied_companies,
                **{k: bool((ui.get(file) or {}).get(k)) for k in ("seen", "hidden", "starred")},
            })
    return items


def item_detail(file):
    path = (ROOT / file).resolve()
    if INBOX.resolve() not in path.parents or path.suffix != ".md" or not path.exists():
        raise ValueError("нет такого файла")
    date = path.parent.name
    index = read_json(path.parent / "index.json", [])
    item = next((i for i in index if isinstance(i, dict) and i.get("file") == file), {"source": "", "id": ""})
    _, analysis, _ = day_scores(date)
    paths = letters_for(item, letters_index()) if item.get("id") else []
    sc, row = score_info(file, kind_of({**item, "file": file}))
    reqs = []
    for req in row.get("requirements") or []:
        if isinstance(req, dict) and req.get("text"):
            kind = str(req.get("kind") or "").strip().lower()
            reqs.append({"text": str(req["text"]), "ok": bool(req.get("ok")), "note": str(req.get("note") or ""),
                         "partial": bool(req.get("partial")) and not req.get("ok"),
                         "kind": kind if kind in ("must", "nice") else ""})
        elif isinstance(req, str) and req.strip():
            reqs.append({"text": req, "ok": None, "note": "", "partial": False, "kind": ""})
    return {
        "text": read_text(path),
        "analysis": analysis.get(file, ""),
        "letters": read_letters(order_letters(paths)),
        "path": str(path),
        **sc,
        "pros": as_list(row.get("pros")),
        "risks": as_list(row.get("risks")),
        "requirements": reqs,
        "rubric": rubric_detail(row),
        # кто оценил: «Ollama · qwen2.5:7b» у оценок своей нейросетью, у Claude Code поля нет
        "by": str(row.get("by") or "")[:80] if sc["score_src"] == "ai" else "",
        "scores_file": f"digest/{date}-scores.json" if (DIGEST / f"{date}-scores.json").exists()
        else (f"digest/{date}-scores.md" if (DIGEST / f"{date}-scores.md").exists() else ""),
        "skills": profile_skills(),
    }


def rubric_detail(row):
    """Разбор балла по рубрике для карточки: оси с весами и пояснениями, потолок, уверенность"""
    res = rubric_result(row)
    if not res:
        return None
    weights, thresholds, warnings = rules_weights_full()
    why = row.get("axes_why") if isinstance(row.get("axes_why"), dict) else {}
    raw = row.get("axes") or {}
    axes = []
    for key in rubric.AXES:
        value, weight = res["axes"][key], weights.get(key, 0)
        text = str(why.get(key) or "").strip()[:300]
        if value is None:
            note = "не указана, в балл не входит" if key == "salary" else "нет оценки, в балл не входит"
        elif not weight:
            note = "вес 0, в балл не входит"
        else:
            note = ""
        axes.append({"key": key, "label": rubric.AXIS_LABELS[key], "value": value, "weight": weight,
                     "why": text, "note": note, "raw": raw.get(key) if not isinstance(raw.get(key), (dict, list)) else None})
    return {
        "version": str(row.get("rubric") or rubric.RUBRIC)[:10],
        "axes": axes,
        "base": res["base"],
        "cap": res["cap"],
        "cap_by": res["cap_by"],
        "capped": res["capped"],
        "cap_reason": rubric.cap_reason(row, res)[:300] if res["capped"] else "",
        "flags": res["flags"],
        # флаги, которые балл не срезали или срезали слабее «навыки + 2»: показываем отдельной строкой
        "flag_lines": [{"flag": f, "cap": c, "text": t[:300]} for f, c, t in rubric.flag_lines(row, res)],
        "confidence": res["confidence"],
        "warnings": warnings,
        "to_ten": str(row.get("to_ten") or "")[:300],
        "notes": res["notes"],
        "thresholds": thresholds,
        "weights_custom": weights != rubric.DEFAULT_WEIGHTS or thresholds != rubric.DEFAULT_THRESHOLDS,
    }


# ---------- экран письма ----------

def letter_detail(path_rel):
    path = letter_path(path_rel)
    path_rel = rel_or_str(path)
    app = next((a for a in applications() if path_rel in a["letters"]), None)
    variants = app["letters"] if app else [path_rel]
    editable = is_editable(path_rel)
    labels = {}
    for v in variants:
        label = variant_label(v)
        if label in labels.values():
            label += " · " + pathlib.Path(v).parent.name[5:]
        labels[v] = label
    return {
        "path": path_rel,
        "abs": str(path),
        "text": read_text(path),
        "editable": editable,
        "mtime": mtime_of(path),
        "variants": [{"path": v, "label": labels[v], "facts": facts_summary(v)} for v in variants],
        "facts": read_json(facts_path(path), None),
        "facts_file": rel_or_str(facts_path(path)),
        "app": app,
    }


def save_letter(payload):
    """Пишет только letters/<ГГГГ-ММ-ДД>/<имя>.txt внутри папки данных"""
    path_rel = (payload.get("path") or "").strip()
    text = payload.get("text")
    if not isinstance(text, str):
        raise ValueError("нет текста")
    m = re.fullmatch(r"letters/(\d{4}-\d{2}-\d{2})/(" + LETTER_NAME + ")", path_rel)
    if not m or not is_editable(path_rel):
        raise ValueError("письмо можно сохранить только в letters/<ГГГГ-ММ-ДД>/<имя>.txt, "
                         "в имени только буквы, цифры, точка, дефис и подчёркивание")
    dt.date.fromisoformat(m.group(1))
    day_dir = LETTERS / m.group(1)
    path = (day_dir / m.group(2)).resolve()
    if path.parent != day_dir.resolve() or LETTERS.resolve() not in path.parents:
        raise ValueError("путь вне letters/")
    busy = [j for j in jobs_snapshot() if j["status"] == "running" and j["action"] == "factcheck" and j["target"] == path_rel]
    if busy:
        raise ValueError("Сейчас по этому письму идёт проверка фактов, она правит текст. Дождитесь её конца.")
    with LOCK:
        if path.exists() and not payload.get("force"):
            # письмо могли поменять на диске (агент, другая вкладка): не затираем молча
            known = str(payload.get("mtime") or "")
            if known and known != mtime_of(path):
                raise Conflict("Письмо изменилось на диске после того, как вы его открыли.")
        day_dir.mkdir(parents=True, exist_ok=True)
        write_atomic(path, text.replace("\r\n", "\n"))
    return {"path": rel_or_str(path), "saved": dt.datetime.now().strftime("%H:%M:%S"), "mtime": mtime_of(path)}


class Conflict(ValueError):
    """Ответ 409: файл изменился, пока его правили"""


def mtime_of(path):
    try:
        return str(path.stat().st_mtime_ns)
    except OSError:
        return ""


def set_fact(payload):
    path = letter_path(payload.get("path"))
    if not is_editable(rel_or_str(path)):
        raise ValueError("это письмо только для чтения (образец вне letters/<дата>/)")
    status = payload.get("status")
    if status not in ("confirmed", "unconfirmed", "removed"):
        raise ValueError("статус: confirmed, unconfirmed или removed")
    fpath = facts_path(path)
    with LOCK:
        data = read_json(fpath, None)
        if not isinstance(data, dict) or not isinstance(data.get("claims"), list):
            raise ValueError("проверка фактов для этого письма не запускалась")
        i = int(payload.get("index", -1))
        if not 0 <= i < len(data["claims"]):
            raise ValueError("нет такого утверждения")
        claim = data["claims"][i]
        claim["status"] = status
        if status == "confirmed" and not claim.get("source"):
            claim["source"] = "подтвердил владелец"
        claim["by_owner"] = True
        write_json(fpath, data)
        return data


# ---------- профиль, настройки, ИИ ----------

def parse_rules():
    """Имя и роль из «## Кто я» в profile/rules.md"""
    text = read_text(PROFILE / "rules.md")
    out = {"exists": bool(text), "name": "", "role": "", "role_only": "", "city": ""}
    m = re.search(r"^## Кто я\s*\n+(.+)", text, re.M)
    if m:
        # первое предложение, запятые внутри скобок не режем: «Имя, роль (Backend, Django), грейд. ...»
        sentences = re.split(r"\.\s", m.group(1).strip())
        parts = [p.strip() for p in re.split(r",(?![^()]*\))", sentences[0])]
        out["name"] = parts[0].rstrip(".")[:60]
        out["role"] = ", ".join(parts[1:3]).rstrip(".")[:70]
        out["role_only"] = parts[1].rstrip(".")[:120] if len(parts) > 1 else ""
        # город: «Город: Казань.» или последнее предложение из одного-двух слов с заглавной («Казань.»)
        hit = re.search(r"Город:\s*([^.\n]+)", m.group(1))
        if hit:
            out["city"] = hit.group(1).strip()
        elif len(sentences) > 1 and re.fullmatch(r"[A-ZА-ЯЁ][\w-]+(?: [A-ZА-ЯЁ][\w-]+)?\.?", sentences[-1].strip()):
            out["city"] = sentences[-1].strip().rstrip(".")
    if not out["name"]:
        m = re.search(r"^# .*?:\s*(.+)$", text, re.M)
        if m:
            out["name"] = m.group(1).strip()
    if not out["name"]:
        first = next((ln.strip("# ").strip() for ln in read_text(PROFILE / "resume-short.md").splitlines() if ln.strip()), "")
        out["name"] = first[:60]
    return out


def load_settings():
    data = read_json(SETTINGS, {})
    return data if isinstance(data, dict) else {}


AI_MODES = ("claude", "local", "api", "none")
AI_MODE_LABELS = {"claude": "Claude Code", "local": "Локальная модель", "api": "Облачный API", "none": "Без ИИ"}


def ai_mode():
    mode = load_settings().get("ai_mode")
    return mode if mode in AI_MODES else "claude"


def save_settings(payload):
    with LOCK:
        data = load_settings()
        if "ai_mode" in payload:
            if payload["ai_mode"] not in AI_MODES:
                raise ValueError("режим: claude, local, api или none")
            data["ai_mode"] = payload["ai_mode"]
        write_json(SETTINGS, data)
    return data


# ---------- своя нейросеть: настройки и ключи ----------

def ai_settings():
    """state/ai.json: {"local": {"preset", "base_url", "model"}, "api": {...}}. Ключей здесь нет"""
    data = read_json(AI_FILE, {})
    data = data if isinstance(data, dict) else {}
    out = {}
    for mode in ("local", "api"):
        cur = data.get(mode) if isinstance(data.get(mode), dict) else {}
        preset = cur.get("preset") if cur.get("preset") in llm.PRESETS and mode in llm.PRESETS[cur.get("preset")]["modes"] \
            else llm.DEFAULT_PRESET[mode]
        p = llm.PRESETS[preset]
        out[mode] = {"preset": preset, "base_url": str(cur.get("base_url") or p["base_url"])[:300],
                     "model": str(cur.get("model") if cur.get("model") is not None else p["model"])[:160]}
    return out


def llm_cfg(mode):
    """Настройки для llm.chat: формат API берётся из пресета"""
    cur = ai_settings()[mode]
    p = llm.PRESETS[cur["preset"]]
    return {"kind": p["kind"], "base_url": cur["base_url"], "model": cur["model"], "mode": mode,
            "label": p["label"] if cur["preset"] != "custom" else (llm.host_of(cur["base_url"]) or "свой адрес"),
            "preset": cur["preset"], "key_need": p["key"]}


def load_secrets():
    data = read_json(SECRETS_FILE, {})
    return data if isinstance(data, dict) and isinstance(data.get("keys"), dict) else {"keys": {}}


def write_secrets(data):
    """Ключи пишем с правами 600 (только владелец), папку state/ тоже закрываем от чужих"""
    SECRETS_FILE.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".secrets.", suffix=".tmp", dir=str(SECRETS_FILE.parent))
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=1)
        os.replace(tmp, str(SECRETS_FILE))
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    os.chmod(str(SECRETS_FILE), 0o600)


def key_for(url):
    """Ключ привязан к адресу (схема, хост, порт): на другой адрес он не уйдёт"""
    try:
        return str(load_secrets()["keys"].get(llm.origin(url)) or "")
    except ValueError:
        return ""


def cfg_key(cfg):
    """Ключ для запроса: только если пресету ключ нужен (Ollama без ключа) и только для этого адреса"""
    return "" if cfg["key_need"] == "no" else key_for(cfg["base_url"])


def key_state(mode):
    cfg = llm_cfg(mode)
    key = key_for(cfg["base_url"])
    return {"saved": bool(key), "hint": llm.key_hint(key) if key else "", "need": cfg["key_need"]}


def ai_public():
    """Для страницы: режим, пресеты, настройки и только признак ключа (****abcd), сам ключ никогда"""
    cfgs = ai_settings()
    return {
        "mode": ai_mode(),
        "labels": AI_MODE_LABELS,
        "presets": {k: {kk: v[kk] for kk in ("label", "kind", "base_url", "model", "key", "modes")} for k, v in llm.PRESETS.items()},
        "local": {**cfgs["local"], "key": key_state("local"), "label": llm_cfg("local")["label"]},
        "api": {**cfgs["api"], "key": key_state("api"), "label": llm_cfg("api")["label"]},
        "secrets_file": "state/secrets.json",
    }


def save_ai(payload):
    """Сохраняет пресет, адрес, модель и ключ режима local или api. Ключ в ответ не возвращается"""
    mode = payload.get("mode")
    if mode not in ("local", "api"):
        raise ValueError("режим: local или api")
    preset = payload.get("preset")
    if preset not in llm.PRESETS or mode not in llm.PRESETS[preset]["modes"]:
        raise ValueError("нет такого провайдера для этого режима")
    p = llm.PRESETS[preset]
    try:
        base_url = llm.check_url(payload.get("base_url") or p["base_url"], mode)
    except llm.LLMError as exc:
        raise ValueError(str(exc))
    model = " ".join(str(payload.get("model") or "").split())
    if model and not llm.MODEL_RE.fullmatch(model):
        raise ValueError("имя модели: буквы, цифры и . : / @ + - _ без пробелов")
    key = payload.get("key")
    if key is not None and not isinstance(key, str):
        raise ValueError("ключ должен быть строкой")
    key = (key or "").strip()
    if key and not llm.KEY_RE.fullmatch(key):
        raise ValueError("ключ выглядит неправильно: без пробелов и русских букв, от 8 символов")
    with LOCK:
        data = read_json(AI_FILE, {})
        data = data if isinstance(data, dict) else {}
        data[mode] = {"preset": preset, "base_url": base_url, "model": model}
        write_json(AI_FILE, data)
        if key or payload.get("clear_key"):
            sec = load_secrets()
            if key:
                sec["keys"][llm.origin(base_url)] = key
            else:
                sec["keys"].pop(llm.origin(base_url), None)
            write_secrets(sec)
        if payload.get("activate"):
            st = load_settings()
            st["ai_mode"] = mode
            write_json(SETTINGS, st)
    return {**ai_public(), "gen": gen_state()}


def test_ai(payload):
    """«Проверить подключение»: короткий запрос к сохранённым настройкам режима"""
    mode = payload.get("mode")
    if mode not in ("local", "api"):
        raise ValueError("режим: local или api")
    cfg = llm_cfg(mode)
    key = cfg_key(cfg)
    if cfg["key_need"] == "yes" and not key:
        raise ValueError(f"нет ключа для {cfg['label']}: вставьте его и сохраните")
    try:
        res = aitasks.ping(cfg, key)
    except llm.LLMError as exc:
        raise ValueError(llm.scrub(exc, key))
    return {"ok": True, **res, "label": cfg["label"]}


_CLAUDE = {"at": 0, "value": None}


def claude_path():
    found = shutil.which("claude")
    if found:
        return found
    # Вакансии.command из Finder запускается с коротким PATH: смотрим обычные места установки
    home = pathlib.Path.home()
    for p in (home / ".local/bin/claude", home / ".claude/local/claude", pathlib.Path("/opt/homebrew/bin/claude"),
              pathlib.Path("/usr/local/bin/claude"), home / ".npm-global/bin/claude"):
        if p.is_file() and os.access(p, os.X_OK):
            return str(p)
    return ""


def claude_status(refresh=False):
    if not refresh and _CLAUDE["value"] and time.time() - _CLAUDE["at"] < 120:
        return _CLAUDE["value"]
    path, version = claude_path(), ""
    if path:
        try:
            out = subprocess.run([path, "--version"], capture_output=True, text=True, timeout=15, env=child_env())
            version = (out.stdout or out.stderr).strip().splitlines()[0] if (out.stdout or out.stderr).strip() else ""
            version = re.sub(r"\s*\(Claude Code\)\s*$", "", version)
        except (OSError, subprocess.SubprocessError):
            version = ""
    value = {"found": bool(path), "path": path, "where": home_short(path) if path else "", "version": version}
    _CLAUDE.update(at=time.time(), value=value)
    return value


def child_env():
    env = dict(os.environ)
    # если веб-интерфейс сам запущен из Claude Code, вложенный запуск не должен думать, что он внутри сессии
    for key in ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT"):
        env.pop(key, None)
    return env


def gen_state():
    """Можно ли запускать генерацию и почему нет. engine: кто будет делать работу (для подписей кнопок)"""
    mode = ai_mode()
    reason, engine = "", AI_MODE_LABELS[mode]
    if mode == "none":
        reason = "Выбран режим «без ИИ»: письмо можно собрать по шаблону, а оценку и проверку фактов делает ИИ. Подключить его можно в настройках."
    elif mode == "claude":
        if not is_repo_root():
            reason = ("Claude Code работает только с данными в корне репозитория, а сейчас открыто "
                      + ("демо. " if DEMO["on"] else "другую папку (--root). ")
                      + "Можно выбрать локальную модель или облачный API в настройках.")
        elif not claude_status()["found"]:
            reason = "Claude Code не найден. Установите: npm install -g @anthropic-ai/claude-code, затем запустите claude и войдите."
    else:
        cfg = llm_cfg(mode)
        engine = f"{cfg['label']} · {cfg['model']}" if cfg["model"] else cfg["label"]
        try:
            llm.check_url(cfg["base_url"], mode)
            if not cfg["model"]:
                reason = "Не указано имя модели: допишите его в настройках, блок «ИИ-помощник»."
            elif cfg["key_need"] == "yes" and not key_for(cfg["base_url"]):
                reason = f"Нет ключа для {cfg['label']}: добавьте его в настройках, блок «ИИ-помощник»."
        except llm.LLMError as exc:
            reason = f"Адрес API: {exc}"
    if not reason and not (PROFILE / "rules.md").exists():
        reason = "Нет profile/rules.md: пройдите настройку на экране «Начало»."
    return {"enabled": not reason, "reason": reason, "mode": mode, "engine": engine}


SOURCE_INFO = {
    "hh": ("hh.ru", "hh", "больше всего вакансий"),
    "hirehi": ("hirehi", "hi", "вакансии из соцсетей"),
    "habr": ("Хабр Карьера", "Хб", "IT, часто с вилкой"),
    "getmatch": ("getmatch", "gm", "всегда с зарплатой"),
    "persmarket": ("PersMarket", "pm", "IT-вакансии"),
    "workaem": ("workaem", "wa", "агрегатор удалёнки"),
    "unjobs": ("unjobs", "uj", "удалённые вакансии"),
    "geekjob": ("GeekJob", "GJ", "IT и удалёнка"),
    "jobtoo": ("jobtoo", "jt", "агрегатор вакансий"),
    "careerspace": ("Careerspace", "cs", "подборки вакансий"),
    "wellfound": ("Wellfound", "wf", "стартапы, часто зарубежные"),
    "telegram": ("Telegram-каналы", "tg", "каналы с вакансиями"),
    "kwork": ("Kwork", "kw", "фриланс-заказы"),
    "flru": ("FL.ru", "fl", "фриланс-заказы"),
    "freelanceru": ("Freelance.ru", "fr", "фриланс-заказы"),
    "telegram_freelance": ("Telegram: заказы", "tg", "каналы с заказами"),
}


def config_data():
    if CONFIG.exists():
        return read_json(CONFIG, {}), "config.json"
    return read_json(CODE_ROOT / "config.example.json", {}), "config.example.json"


def sources_list():
    cfg, src = config_data()
    latest = inbox_days()[0] if inbox_days() else None
    counts = {}
    if latest:
        for item in read_json(latest / "index.json", []):
            if isinstance(item, dict):
                key = item.get("section") or item.get("source", "")
                counts[key] = counts.get(key, 0) + 1
    out = []
    for key, section in cfg.items():
        if not isinstance(section, dict):
            continue
        label, logo, note = SOURCE_INFO.get(key, (key, key[:2], ""))
        use = section.get("use", key)
        if key not in SOURCE_INFO and use in ("jsonld", "rss"):
            label, logo, note = (section.get("title") or key)[:80], "rs" if use == "rss" else "</>", \
                ("RSS-лента" if use == "rss" else "сайт по schema.org")
        elif key not in SOURCE_INFO and use == "telegram":
            label, logo, note = (section.get("title") or key)[:80], "tg", ""
        elif section.get("title"):
            label = str(section["title"])[:80]
        extra = ""
        if section.get("channels"):
            n = len(section["channels"])
            extra = f"{n} {plural(n, 'канал', 'канала', 'каналов')}"
        out.append({"key": key, "label": label, "logo": logo, "note": extra or note,
                    "enabled": section.get("enabled") is not False, "kind": section.get("kind", "вакансия"),
                    "new": counts.get(key, 0)})
    return {"sources": out, "file": src, "latest": latest.name if latest else ""}


def plural(n, one, few, many):
    n = abs(n) % 100
    if 10 < n < 20:
        return many
    n %= 10
    return one if n == 1 else few if 1 < n < 5 else many


def home_short(path):
    """Путь для показа: домашняя папка как ~, чтобы имя пользователя не попадало на скриншоты"""
    path, home = str(path), str(pathlib.Path.home())
    return "~" + path[len(home):] if path == home or path.startswith(home + os.sep) else path


def root_display():
    return "временная копия examples/demo" if DEMO["on"] else home_short(ROOT)


def json_indent(text):
    """Отступ, которым отформатирован json-файл: сохраняем его при перезаписи"""
    m = re.search(r"\n( +)\S", text or "")
    return len(m.group(1)) if m else 1


_BACKED = set()


def backup_once(path):
    """Копия перед первой правкой файла за время работы интерфейса"""
    key = str(path)
    if key in _BACKED:
        return ""
    _BACKED.add(key)
    return backup(path)


def backup(path):
    """Копия файла рядом: <имя>.bak-<ГГГГММДД-ЧЧММСС>. Возвращает путь копии или пустую строку"""
    if not path.exists():
        return ""
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    target = path.with_name(f"{path.name}.bak-{stamp}")
    n = 1
    while target.exists():
        n += 1
        target = path.with_name(f"{path.name}.bak-{stamp}-{n}")
    # copy2 переносит mtime исходника: если исходник за время задачи ИИ поменял не сервер,
    # копия несёт ту же чужую правку и помечается вместе с ним
    hit = check_guarded(path)
    shutil.copy2(path, target)
    note_own_write(target)
    name = guard_name(target)
    if name and is_guarded(name):
        for job_id in hit:
            if job_id in RUNNING_GUARDS:
                TAMPERED.setdefault(job_id, set()).add(name)
    return rel_or_str(target)


def set_source(payload):
    key = payload.get("key", "")
    with LOCK:
        created = not CONFIG.exists()
        cfg, _ = config_data()
        if not isinstance(cfg.get(key), dict):
            raise ValueError("нет такого источника")
        bak = "" if created else backup_once(CONFIG)
        indent = json_indent(read_text(CONFIG if CONFIG.exists() else CODE_ROOT / "config.example.json"))
        cfg[key]["enabled"] = bool(payload.get("enabled"))
        write_json(CONFIG, cfg, indent)
    return {"created": created, "backup": bak, **sources_list()}


# ---------- редактор источников ----------

CHECK = {"lock": threading.Lock(), "last": 0.0}
CHECK_GAP = 2.0  # секунд между проверками «Проверить»
CHECKED_OK = {}  # адрес сайта или ленты -> время удачной проверки: новый источник добавляется только после неё
CHECKED_TTL = 3600
FETCH_TIMEOUT = 20 * 60
LIMITED = {"hh": "hh.ru блокирует частые запросы: собирайте его не чаще раза в день.",
           "kwork": "Kwork банит адрес примерно после 20 запросов за 20 минут, и тогда kwork.ru не откроется даже в браузере. "
                    "Собирайте не чаще раза в день."}


def config_for_write():
    """(config, создаётся ли заново): свой config.json, а если его нет, копия config.example.json"""
    if not CONFIG.exists():
        cfg = read_json(CODE_ROOT / "config.example.json", {})
        return (cfg if isinstance(cfg, dict) else {}), True
    cfg = read_json(CONFIG, None)
    if not isinstance(cfg, dict):
        raise ValueError("config.json не читается как JSON. Поправьте его вручную (копии .bak лежат рядом) "
                         "или переименуйте, тогда создадим новый из примера.")
    return cfg, False


def write_config(cfg, created):
    bak = "" if created else backup_once(CONFIG)
    indent = json_indent(read_text(CONFIG if CONFIG.exists() else CODE_ROOT / "config.example.json"))
    write_json(CONFIG, cfg, indent)
    return bak


def fetch_state():
    """Можно ли запустить сбор из интерфейса и идёт ли он сейчас"""
    # копия списка: задачи добавляются из других потоков, живой словарь мог бы смениться во время перебора
    running = next((j for j in list(JOBS.values()) if j["action"] == "fetch" and j["status"] == "running"), None)
    reason = "В демо сбор не запускается: данные вымышленные. Запустите интерфейс без --demo." if DEMO["on"] else ""
    return {"enabled": not reason, "reason": reason, "running": running["target"] if running else ""}


def sources_state():
    cfg, src = config_data()
    cfg = cfg if isinstance(cfg, dict) else {}
    listed = sources_list()
    sections = []
    for item in listed["sources"]:
        key = item["key"]
        sec = cfg.get(key)
        if not isinstance(sec, dict):
            continue
        use = sec.get("use", key)
        has_filters = "filter_include" in sec or "filter_exclude" in sec
        sections.append({
            **item, "use": use, "editor": srcedit.editor_of(key, sec), "section": sec,
            "handled": srcedit.handled_keys(key, sec), "list_field": srcedit.LIST_FIELDS.get(use, ""),
            "custom": use in ("jsonld", "rss") and key not in SOURCE_INFO,
            "limited": LIMITED.get(use, ""),
            "filters": {"include": srcedit.filter_view(sec.get("filter_include", cfg.get("include", ""))),
                        # без своего filter_exclude сборщик берёт общий exclude (как fetch.py): его и показываем.
                        # Фронт шлёт фильтр при сохранении, только если его поменяли, поэтому общий в секцию не попадёт
                        "exclude": srcedit.filter_view(sec.get("filter_exclude", cfg.get("exclude", "(?!)"))),
                        "inherited": [k for k in ("include", "exclude") if "filter_" + k not in sec]} if has_filters else None,
        })
    return {
        "file": src, "latest": listed["latest"], "sections": sections,
        "filters": {"include": srcedit.filter_view(cfg.get("include", "")),
                    "exclude": srcedit.filter_view(cfg.get("exclude", "(?!)"))},
        "globals": {k: cfg.get(k) for k in ("days", "max_details", "max_age_days")},
        "hh_areas": srcedit.HH_AREAS, "demo": DEMO["on"], "fetch": fetch_state(),
    }


def save_sources(payload):
    """Правка источников: {"key", "section"} (секция целиком), {"section"} без key для нового сайта или ленты,
    {"filters": {...}} для общих include/exclude, {"delete": key} для своих сайтов и лент"""
    key = ""
    with LOCK:
        cfg, created = config_for_write()
        if "filters" in payload:
            if not isinstance(payload["filters"], dict):
                raise ValueError("filters: ожидается объект")
            cfg.update(srcedit.validate_globals(payload["filters"], cfg))
        if payload.get("delete"):
            key = str(payload["delete"])
            sec = cfg.get(key)
            if not isinstance(sec, dict) or key in SOURCE_INFO or sec.get("use") not in ("jsonld", "rss"):
                raise ValueError("удалить можно только свой сайт или RSS-ленту, остальные источники выключаются переключателем")
            del cfg[key]
            key = ""
        if "section" in payload:
            sec = payload["section"]
            key = str(payload.get("key") or "")
            if not isinstance(sec, dict):
                raise ValueError("section: ожидается объект")
            if not key:
                use = sec.get("use")
                if use not in ("jsonld", "rss"):
                    raise ValueError("новым источником можно добавить сайт (use: jsonld) или RSS-ленту (use: rss)")
                urls = sec.get("pages" if use == "jsonld" else "feeds")
                first = urls[0].strip() if isinstance(urls, list) and urls and isinstance(urls[0], str) else ""
                if time.time() - CHECKED_OK.get(first, 0) > CHECKED_TTL:
                    raise ValueError("Сначала нажмите «Проверить»: добавить можно только источник, где нашлись вакансии.")
                key = srcedit.new_key(cfg, "site" if use == "jsonld" else "rss", first)
                old = None
            else:
                old = cfg.get(key)
                if old is None and key in ("telegram", "hh"):
                    old = {}  # первый канал или первый поиск hh: секции ещё нет
                elif not isinstance(old, dict):
                    raise ValueError("нет такого источника")
            cfg[key] = srcedit.validate_section(key, sec, old)
        bak = write_config(cfg, created)
    return {"ok": True, "key": key, "created": created, "backup": bak, **sources_state()}


def net_error(exc):
    """Сетевая ошибка проверки по-человечески, без внутренних путей"""
    if isinstance(exc, urllib.error.HTTPError):
        return f"сайт ответил ошибкой {exc.code}" + (": страница не найдена" if exc.code == 404 else
                                                     ": доступ закрыт" if exc.code in (401, 403) else "")
    reason = getattr(exc, "reason", exc)
    if isinstance(reason, common.UnsafeURL):
        return str(reason)
    text = str(reason)
    if "timed out" in text or isinstance(reason, TimeoutError):
        return "сайт не ответил за 20 секунд"
    if "CERTIFICATE" in text.upper():
        return "у сайта неправильный сертификат https"
    return "не удалось открыть: " + public_error(text)[:200]


def check_source(payload):
    """«Проверить»: канал Telegram, сайт со schema.org или RSS. Одна проверка за раз, не чаще раза в 2 секунды"""
    kind = payload.get("kind")
    if kind not in ("telegram", "site", "rss"):
        raise ValueError("kind: telegram, site или rss")
    if not CHECK["lock"].acquire(blocking=False):
        raise ValueError("Уже идёт другая проверка, дождитесь её.")
    try:
        if time.time() - CHECK["last"] < CHECK_GAP:
            raise ValueError("Проверять можно не чаще раза в 2 секунды. Нажмите ещё раз чуть позже.")
        CHECK["last"] = time.time()
        cfg, _ = config_data()
        cfg = cfg if isinstance(cfg, dict) else {}
        key = str(payload.get("key") or ("telegram" if kind == "telegram" else ""))
        sec = cfg.get(key) if isinstance(cfg.get(key), dict) else {}
        include = sec.get("filter_include", cfg.get("include", ""))
        exclude = sec.get("filter_exclude", cfg.get("exclude", "(?!)"))
        try:
            days = max(1, min(90, int(sec.get("days", cfg.get("days", 3)))))
        except (TypeError, ValueError):
            days = 3
        try:
            if kind == "telegram":
                return srcedit.check_telegram(payload.get("channel"), days, include, exclude)
            url = str(payload.get("url") or "").strip()
            if len(url) > 500:
                raise ValueError("ссылка длиннее 500 символов")
            common.check_public_url(url)
            if kind == "site":
                pattern = srcedit.v_str(200)(payload.get("link_pattern") or "", "часть адреса вакансии")
                res = srcedit.check_site(url, pattern, include, exclude)
            else:
                res = srcedit.check_rss(url, days, include, exclude)
            if res.get("ok"):
                CHECKED_OK[url] = time.time()
            return res
        except common.UnsafeURL as exc:
            raise ValueError(str(exc))
        except (urllib.error.URLError, OSError, http.client.HTTPException) as exc:
            raise ValueError(net_error(exc))
    finally:
        CHECK["lock"].release()


def test_filter(payload):
    """«Проверить на собранных»: сколько вакансий из последних 3 дней сбора прошло бы фильтр. Без сети"""
    cfg, _ = config_data()
    cfg = cfg if isinstance(cfg, dict) else {}
    include = srcedit.v_filter("")(payload.get("include", cfg.get("include", "")), "Искать")
    exclude = srcedit.v_filter("(?!)")(payload.get("exclude", cfg.get("exclude", "(?!)")), "Исключать")
    section = str(payload.get("key") or "")
    if section and not isinstance(cfg.get(section), dict):
        raise ValueError("нет такого источника")
    return {**srcedit.filter_test(ROOT, cfg, include, exclude, section), "include": include, "exclude": exclude}


def start_fetch(payload):
    """«Собрать сейчас только этот источник»: fetch.py --section <секция> в фоне, как задача в углу экрана.
    --section берёт ровно эту секцию (--only совпал бы и с другими секциями того же сборщика по use)"""
    st = fetch_state()
    if not st["enabled"]:
        raise ValueError(st["reason"])
    key = str(payload.get("key") or "")
    cfg, _ = config_data()
    sec = cfg.get(key) if isinstance(cfg, dict) else None
    if not srcedit.SECTION_KEY_RE.fullmatch(key) or not isinstance(sec, dict):
        raise ValueError("нет такого источника")
    use = sec.get("use", key)
    if use not in srcedit.SOURCES:
        raise ValueError(f"для источника {key} нет сборщика")
    if sec.get("enabled") is False:
        raise ValueError("источник выключен: включите его переключателем")
    if use in LIMITED and not payload.get("confirm"):
        raise ValueError(LIMITED[use] + " Подтвердите запуск.")
    with LOCK:
        running = next((j for j in list(JOBS.values()) if j["action"] == "fetch" and j["status"] == "running"), None)
        if running:
            if running["target"] == key:
                return job_public(running)
            raise ValueError(f"Уже идёт сбор источника {running['target']}. Дождитесь конца.")
        job_id = dt.datetime.now().strftime("%Y%m%d-%H%M%S-") + str(len(JOBS) + 1)
        job = {"id": job_id, "action": "fetch", "target": key, "status": "running", "step": "запускается",
               "started": time.time(), "finished": None, "result": "", "files": [], "letter": "", "outside": [],
               "log": f"state/jobs/{job_id}.log", "engine": "сборщик", "mode": "fetch"}
        JOBS[job_id] = job
    cmd = fetch_cmd(key)
    threading.Thread(target=run_fetch, args=(job, cmd), daemon=True).start()
    return job_public(job)


def fetch_cmd(key):
    """Команда сбора одной секции: ключ уже проверен по SECTION_KEY_RE и есть в config.json"""
    return [sys.executable, str(CODE_ROOT / "scripts" / "fetch.py"), "--section", key, "--root", str(ROOT)]


def run_fetch(job, cmd):
    JOBS_DIR.mkdir(parents=True, exist_ok=True)
    proc, summary = None, None
    try:
        with (ROOT / job["log"]).open("w", encoding="utf-8") as log:
            log.write("$ fetch.py --section " + job["target"] + "\n\n")
            proc = subprocess.Popen(cmd, cwd=str(CODE_ROOT), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                    stdin=subprocess.DEVNULL, text=True, encoding="utf-8", errors="replace", env=child_env())
            PROCS[job["id"]] = proc
            timer = threading.Timer(FETCH_TIMEOUT, lambda: timeout_job(job, "Остановлено: сбор идёт дольше 20 минут"))
            timer.start()
            for line in proc.stdout:
                log.write(line)
                log.flush()
                line = line.strip()
                if line.startswith("{"):
                    try:
                        summary = json.loads(line)
                    except ValueError:
                        pass
                elif line:
                    job["step"] = public_error(line)[:120]
            proc.wait()
            timer.cancel()
        if job["status"] == "running":
            if proc.returncode == 0 and isinstance(summary, dict):
                n, skipped = summary.get("new", 0), summary.get("skipped") or {}
                job["status"] = "done"
                job["result"] = (f"Новых: {n}" + (f", отсеяно фильтром {skipped.get('filter', 0)}" if skipped.get("filter") else "")
                                 + (f", уже видели {skipped.get('seen', 0)}" if skipped.get("seen") else "")
                                 + (f", копий склеено {skipped.get('copies', 0)}" if skipped.get("copies") else "") + ".")
                error = (summary.get("errors") or {}).get(job["target"])
                if job["target"] in (summary.get("failed") or []):
                    job["status"], job["result"] = "error", "источник не сработал: " + public_error(error)
                elif error:
                    job["result"] += " Сработало не всё: " + public_error(error)
                elif job["target"] in (summary.get("empty") or []):
                    job["result"] += " Источник ответил, но не отдал ни одной вакансии."
            elif proc.returncode == common.FETCH_BUSY:
                job["status"], job["result"] = "error", "уже идёт другой сбор, дождитесь его конца"
            else:
                job["status"] = "error"
                job["result"] = f"сборщик завершился с кодом {proc.returncode}, подробности в {job['log']}"
    except Exception as exc:  # noqa: BLE001
        job["status"], job["result"] = "error", public_error(exc)
    job["finished"] = time.time()
    PROCS.pop(job["id"], None)


# ---------- письмо по шаблону (режим «без ИИ») ----------

def template_state():
    text, _ = lettertpl.template_text(ROOT, CODE_ROOT, create=False)
    values = lettertpl.profile_data(read_text(PROFILE / "rules.md"), parse_rules())
    return {"text": text, "exists": (PROFILE / "letter-template.md").is_file(), "path": lettertpl.TEMPLATE_REL,
            "placeholders": list(lettertpl.PLACEHOLDERS), "values": {k: values.get(k, "") for k in ("имя", "роль", "стаж", "контакты", "подпись")},
            "demo": DEMO["on"]}


def save_template(payload):
    demo_guard()
    text = payload.get("text")
    if not isinstance(text, str) or not text.strip():
        raise ValueError("шаблон пустой")
    if len(text) > lettertpl.MAX_TEMPLATE:
        raise ValueError("шаблон длиннее 20 000 символов")
    text = text.replace("\r\n", "\n")
    unknown = sorted(set(re.findall(r"\{([^{}\n]{1,30})\}", text)) - set(lettertpl.PLACEHOLDERS))
    path = PROFILE / "letter-template.md"
    with LOCK:
        bak = backup_once(path) if path.exists() else ""
        write_atomic(path, text.rstrip() + "\n")
    return {"saved": lettertpl.TEMPLATE_REL, "backup": bak, "unknown": unknown, **template_state()}


def template_letter(payload):
    """«Черновик по шаблону»: письмо из profile/letter-template.md без ИИ, сразу с .facts.json"""
    file = str(payload.get("file") or "").strip()
    path = (ROOT / file).resolve()
    if INBOX.resolve() not in path.parents or path.suffix != ".md" or not path.is_file():
        raise ValueError("нет такой вакансии")
    file = rel(path)
    skills = profile_skills()
    match, _ = word_match(path, skills)
    me = parse_rules()
    # шаблона нет: build создаст его из примера через aitasks.write_atomic, мимо своего write_atomic
    tpl = ROOT / lettertpl.TEMPLATE_REL
    fresh = not DEMO["on"] and not tpl.exists()
    if fresh:
        check_guarded(tpl)
    letter, facts, hints, values = lettertpl.build(ROOT, CODE_ROOT, file, match, skills, dict(TECH_RE), me,
                                                   create_template=not DEMO["on"])
    if fresh and tpl.exists():
        note_own_write(tpl)
    contacts = aitasks.owner_contacts(read_text(PROFILE / "rules.md"), me.get("name", ""))
    with LOCK:
        letter_rel, data = lettertpl.write(ROOT, dt.date.today().isoformat(), job_base(file), kind_of({"file": file}),
                                           letter, facts, hints, contacts, values=values)
    return {"letter": letter_rel, "hints": hints, "facts": len(facts), "style": data["style"]}


def settings_info():
    files = []
    if PROFILE.exists():
        for p in sorted(PROFILE.iterdir()):
            if p.name.startswith("."):
                continue
            try:
                st = p.stat()
            except OSError:
                continue
            files.append({"name": p.name, "size": st.st_size, "mtime": dt.datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d"),
                          "link": p.is_symlink(), "backup": ".bak-" in p.name, "dir": p.is_dir()})
    return {
        "root": root_display(),
        "demo": DEMO["on"],
        "repo_root": is_repo_root(),
        "profile": files,
        "rules": (PROFILE / "rules.md").exists(),
        "resume": (PROFILE / "resume-short.md").exists(),
        "me": parse_rules(),
        "settings": load_settings(),
        "claude": claude_status(),
        "gen": gen_state(),
        "ai": ai_public(),
        "python": f"{sys.version_info.major}.{sys.version_info.minor}",
        "fetch_cmd": f"cd {shell_quote(home_short(CODE_ROOT))} && python3 scripts/fetch.py",
        **sources_list(),
    }


def shell_quote(s):
    if s.startswith("~/"):
        # тильду оставляем без кавычек, иначе оболочка её не раскроет
        return "~/" + shell_quote(s[2:])
    return s if re.fullmatch(r"[\w/.\-~]+", s) else "'" + s.replace("'", "'\\''") + "'"


# ---------- онбординг ----------

class TooLarge(ValueError):
    """Запрос или файл больше лимита: отвечаем 413"""


def run_tool(cmd, timeout=30):
    """Внешняя программа списком аргументов, без оболочки, с таймаутом. Вывод читаем кусками
    и не больше MAX_RESUME_TEXT: сжатый файл может развернуться в сотни мегабайт, такое не копим"""
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
    except OSError:
        return ""
    expired = []

    def kill():
        expired.append(True)
        proc.kill()
    timer = threading.Timer(timeout, kill)
    timer.start()
    buf = bytearray()
    try:
        while len(buf) <= MAX_RESUME_TEXT:
            chunk = proc.stdout.read(min(65536, MAX_RESUME_TEXT + 1 - len(buf)))
            if not chunk:
                break
            buf += chunk
        if len(buf) > MAX_RESUME_TEXT:
            proc.kill()  # остальное не нужно
        proc.stdout.close()
        proc.wait()
    finally:
        timer.cancel()
    if expired and len(buf) <= MAX_RESUME_TEXT:
        raise ValueError("файл читается дольше 30 секунд. Вставьте текст резюме в поле «Вставить текстом».")
    return bytes(buf[:MAX_RESUME_TEXT]).decode("utf-8", "replace")


def extract_resume(payload):
    """Текст резюме из загруженного файла: md/txt как есть, docx через textutil (или свой разбор), pdf через pdftotext"""
    name = os.path.basename(str(payload.get("name") or "resume.txt"))[:120]
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    if ext not in RESUME_EXT:
        raise ValueError("Подходят файлы .pdf, .docx, .txt и .md. Другой формат откройте, скопируйте текст "
                         "и вставьте его в поле «Вставить текстом».")
    try:
        raw = base64.b64decode(str(payload.get("data") or ""), validate=True)
    except ValueError:
        raise ValueError("файл пришёл повреждённым, попробуйте ещё раз")
    if len(raw) > MAX_RESUME_BYTES:
        raise TooLarge("файл больше 10 МБ")
    text, how = "", ""
    if ext in ("md", "txt"):
        for enc in ("utf-8-sig", "cp1251"):
            try:
                text = raw.decode(enc)[:MAX_RESUME_TEXT]
                break
            except UnicodeDecodeError:
                continue
        how = "как есть"
    else:
        # содержимое должно совпадать с расширением: PDF начинается с %PDF-, DOCX это zip (PK\x03\x04)
        magic = {"pdf": b"%PDF-", "docx": b"PK\x03\x04"}[ext]
        if not raw.startswith(magic):
            raise ValueError(f"Файл не похож на {ext.upper()}. Откройте резюме, скопируйте текст и вставьте "
                             "его в поле «Вставить текстом».")
        # имя временного файла задаёт сервер, имя от браузера в команду не попадает
        fd, tmp = tempfile.mkstemp(prefix="prichal-resume-", suffix="." + ext)
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(raw)
            if ext == "pdf":
                tool = shutil.which("pdftotext")
                if tool:
                    text, how = run_tool([tool, "-enc", "UTF-8", "-l", "20", tmp, "-"]), "pdftotext"
            else:
                tool = shutil.which("textutil")
                if tool:
                    text, how = run_tool([tool, "-convert", "txt", "-format", "docx", "-stdout", tmp]), "textutil"
                if not text.strip():
                    text, how = docx_text(tmp)[:MAX_RESUME_TEXT], "разбор docx"
        finally:
            try:
                os.unlink(tmp)
            except OSError:
                pass
    if not text.strip():
        hint = {"pdf": "Для PDF нужна программа pdftotext (brew install poppler). ",
                "docx": "Не получилось прочитать DOCX. "}.get(ext, "")
        raise ValueError(hint + "Откройте резюме, скопируйте текст и вставьте его в поле «Вставить текстом».")
    text = re.sub(r"[ \t]+\n", "\n", text.replace("\r\n", "\n"))
    text = re.sub(r"\n{3,}", "\n\n", text).strip() + "\n"
    return {"text": text, "how": how, "name": name, "size": len(raw), **resume_preview(text)}


def docx_text(path):
    try:
        with zipfile.ZipFile(path) as z:
            # защита от zip-бомбы: документ больше 20 МБ после распаковки не читаем
            if z.getinfo("word/document.xml").file_size > 20 * 1024 * 1024:
                return ""
            xml = z.read("word/document.xml").decode("utf-8", "ignore")
    except (OSError, KeyError, zipfile.BadZipFile):
        return ""
    xml = re.sub(r"</w:p>", "\n", xml)
    xml = re.sub(r"<w:tab/>", "\t", xml)
    return html.unescape(re.sub(r"<[^>]+>", "", xml))


def resume_preview(text):
    first = next((ln.strip().lstrip("#").strip() for ln in text.splitlines() if ln.strip()), "")
    return {"first_line": first[:80], "skills": find_tech(text), "lines": len(text.splitlines()), "chars": len(text)}


EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
TG_RE = re.compile(r"(?<![\w.@])@[A-Za-z0-9_]{3,}")
PHONE_RE = re.compile(r"\+?\d[\d\s()-]{8,}\d")
GRADES = ["Junior", "Middle", "Middle+", "Senior", "Lead"]


def split_alt(rx):
    """Части регулярки a|b|(c|d) по верхнему уровню: скобки и экранирование не режем"""
    out, depth, cur, i = [], 0, "", 0
    rx = str(rx or "")
    while i < len(rx):
        ch = rx[i]
        if ch == "\\" and i + 1 < len(rx):
            cur += rx[i:i + 2]
            i += 2
            continue
        if ch in "([":
            depth += 1
        elif ch in ")]":
            depth = max(0, depth - 1)
        if ch == "|" and depth == 0:
            out.append(cur)
            cur = ""
        else:
            cur += ch
        i += 1
    out.append(cur)
    return [x for x in out if x and x != "(?!)"]


LAT_CYR = str.maketrans("caeopxy", "саеорху")


def to_cyr(word):
    """Латинские буквы, похожие на кириллические, заменяем кириллицей: 1c -> 1с"""
    return word.translate(LAT_CYR)


def alt_labels(rx):
    """Слова для чипсов из include/exclude и обратная карта «подпись -> исходный кусок регулярки».
    \\bqa\\b показываем как qa, а при сохранении пишем обратно с границами слова"""
    items, seen = [], set()
    parts = split_alt(rx)
    plain = [p.replace("\\b", "").replace("\\", "") for p in parts]
    for raw, label in zip(parts, plain):
        # 1с (кириллица) и 1c (латиница) выглядят одинаково: подписываем латинский вариант
        cyr = to_cyr(label)
        if cyr != label and cyr in plain:
            label += " (лат.)"
        if label in seen:
            continue
        seen.add(label)
        items.append((label, raw))
    return items


def rules_section(rules, title):
    m = re.search(r"^## " + re.escape(title) + r"\s*\n(.*?)(?=^## |\Z)", rules, re.M | re.S)
    return m.group(1) if m else ""


def rules_line(rules, key):
    m = re.search(r"^- " + re.escape(key) + r":\s*(.+)$", rules, re.M)
    return m.group(1).strip() if m else ""


def search_prefs(rules):
    """Грейд, формат, город, зарплата, переезд и фриланс из «## Что ищу», чтобы повторный онбординг их не сбросил"""
    me = parse_rules()
    grade_l, fmt_l, sal_l = rules_line(rules, "Грейд"), rules_line(rules, "Формат"), rules_line(rules, "Зарплата")
    free_l = rules_line(rules, "Частичная занятость и фриланс")
    grades = []
    if grade_l and not re.match(r"любой", grade_l, re.I):
        for word, plus in re.findall(r"(junior|middle|senior|lead)(\+?)", grade_l, re.I):
            label = word.capitalize() + ("+" if plus and word.lower() == "middle" else "")
            if label in GRADES and label not in grades:
                grades.append(label)
    formats = [f for f, rx in (("удалёнка", r"удал"), ("гибрид", r"гибрид"), ("офис", r"офис")) if re.search(rx, fmt_l, re.I)]
    city = me.get("city", "")
    hit = re.search(r"город для офиса и гибрида:\s*([^)]+)\)", fmt_l)
    if hit:
        city = hit.group(1).strip()
    salary = ""
    hit = re.search(r"от\s+([\d\s]+(?:000|тыс\.?|к)?\s*₽?)", sal_l)
    if hit and re.search(r"\d", hit.group(1)):
        salary = " ".join(hit.group(1).split()).rstrip(",")
    return {
        "role": me.get("role_only", ""),
        "grades": sorted(grades, key=GRADES.index),
        "formats": formats,
        "city": city,
        "salary": salary,
        "relocate": None if not fmt_l else not re.search(r"другом городе:\s*не интересно", fmt_l, re.I),
        "freelance": None if not free_l else not re.match(r"не интересно", free_l, re.I),
    }


def onboarding_state():
    resume_path = PROFILE / "resume-short.md"
    resume = read_text(resume_path)
    rules = read_text(PROFILE / "rules.md")
    cfg, _ = config_data()
    contacts = {}
    section = rules_section(rules, "Контакты и подпись")
    for key, rx in (("telegram", TG_RE), ("email", EMAIL_RE), ("phone", PHONE_RE)):
        hit = rx.search(section)
        if hit:
            contacts[key] = hit.group(0).strip().rstrip(".")
    strong = re.search(r"Сильные стороны[^:]*:\s*(.+)", rules)
    stack = [s.strip(" .") for s in strong.group(1).split(",")] if strong else []
    link = ""
    if resume_path.is_symlink():
        link = home_short(os.path.realpath(str(resume_path)))
    return {
        "resume": resume,
        "resume_link": link,
        "rules_exists": bool(rules),
        "config_exists": CONFIG.exists(),
        "resume_exists": bool(resume),
        "demo": DEMO["on"],
        "me": parse_rules(),
        "prefs": search_prefs(rules) if rules else None,
        "contacts": contacts,
        "stack": [s for s in stack if s][:30],
        "include": [label for label, _ in alt_labels(cfg.get("include", ""))],
        "exclude": [label for label, _ in alt_labels(cfg.get("exclude", ""))],
        "preview": resume_preview(resume) if resume else None,
        **sources_list(),
        "claude": claude_status(),
        "settings": load_settings(),
        "ai": ai_public(),
    }


def demo_guard():
    if DEMO["on"]:
        raise ValueError("В демо-режиме профиль не сохраняется: это вымышленные данные. Запустите без --demo, чтобы настроить свой.")


def save_resume(payload):
    demo_guard()
    text = payload.get("text") or ""
    if len(text.strip()) < 30:
        raise ValueError("резюме слишком короткое: вставьте полный текст")
    path = PROFILE / "resume-short.md"
    with LOCK:
        if read_text(path) == text:
            return {"saved": "", "backup": "", "unchanged": True, **resume_preview(text)}
        bak = backup(path)
        PROFILE.mkdir(parents=True, exist_ok=True)
        link = ""
        if path.is_symlink():
            # ссылку заменяем обычным файлом, файл по ссылке не трогаем (интерфейс предупреждает об этом)
            link = home_short(os.path.realpath(str(path)))
            check_guarded(path)
            path.unlink()
            note_own_delete(path)
        write_atomic(path, text)
    return {"saved": rel_or_str(path), "backup": bak, "unlinked": link, **resume_preview(text)}


def clean_list(value, limit=40):
    out = []
    for v in value if isinstance(value, list) else []:
        v = " ".join(str(v).split()).strip(" ,;")
        if v and v not in out and len(v) <= 80:
            out.append(v)
    return out[:limit]


def build_rules(d):
    name = (d["name"] or "Имя Фамилия").rstrip(". ")
    role = d["role"] or "разработчик"
    grades = ", ".join(d["grades"]) or "любой"
    formats = d["formats"] or ["удалёнка"]
    city = d["city"]
    contacts = ", ".join(x for x in (
        f"Telegram: {d['telegram']}" if d["telegram"] else "",
        f"телефон: {d['phone']}" if d["phone"] else "",
        f"e-mail: {d['email']}" if d["email"] else "",
    ) if x) or "не указаны"
    fmt_line = " или ".join({"удалёнка": "удалёнка по России"}.get(f, f) for f in formats)
    if city and any(f != "удалёнка" for f in formats):
        fmt_line += f" (город для офиса и гибрида: {city})"
    lines = [
        f"# Правила профиля: {name}",
        "",
        "Файл создан на экране «Начало» в веб-интерфейсе. Агенты читают его перед каждой оценкой и каждым письмом.",
        "Разделы «Факты», «Цифры» и «NDA» лучше дописать своими словами: что здесь не сказано, агент не узнает.",
        "",
        "## Кто я",
        "",
        f"{name}, {role}, {grades}.{' Город: ' + city + '.' if city else ''}",
        "",
        "## Контакты и подпись",
        "",
        f"{contacts}. Подпись: {name}.",
        "",
        "## Файлы профиля",
        "",
        "- `profile/resume-short.md`: короткое резюме, главный источник фактов.",
        "- `profile/resume-long.md`: подробное резюме (необязательно).",
        "- Внутренние файлы (наружу только суть, с фильтром NDA): нет.",
        "",
        "Чего нет в этих файлах, того не было. Агенты не придумывают опыт, навыки и цифры.",
        "",
        "## Что ищу",
        "",
        f"- Роль: {role}." + (f" Не интересно: {', '.join(d['exclude'])}." if d["exclude"] else ""),
        f"- Грейд: {grades}.",
        f"- Формат: {fmt_line}."
        + (" Офис в другом городе: минус, но не отсев (готов к переезду)." if d["relocate"] else " Офис в другом городе: не интересно."),
        "- Частичная занятость и фриланс: " + ("показывать, но ниже основной работы." if d["freelance"] else "не интересно."),
        "- Зарплата: " + (f"желаемая от {d['salary']}, ниже не отсекать, просто показывать." if d["salary"] else "желаемая не задана, просто показывать."),
        f"- Сильные стороны (плюс к баллу): {', '.join(d['stack']) or 'по резюме'}.",
        "- Домены-плюсы: не заданы.",
        "- Пробелы (не стоп, если не главное требование): всё, чего нет в резюме.",
        "- Стоп-факторы: только ЕС/США без найма из России, «работа на дому» без компании и задач.",
    ]
    if d["freelance"]:
        lines.append(f"- Фриланс-заказы, которые беру: задачи по стеку из резюме ({', '.join(d['stack'][:6]) or 'по резюме'}).")
    # свои веса из прежнего rules.md при повторном онбординге не сбрасываем
    old_weights = (d.get("weights_md") or "").strip()
    weights = ["## Веса оценки", ""] + old_weights.splitlines() + [""] if old_weights else WEIGHTS_SECTION
    lines += [""] + weights + [
        "## Факты",
        "",
        "Даты и формулировки, которые нельзя менять:",
        "",
        "- Стаж и даты работ: строго как в резюме, не округлять и не менять.",
        "- Чужие заслуги: что делали коллеги, не приписывать себе.",
        "",
        "## Цифры",
        "",
        "Можно использовать только цифры, которые дословно есть в резюме.",
        "",
        "## NDA",
        "",
        "В письмах нельзя: суммы денег, количество клиентов и сделок, названия клиентов и подрядчиков, номера задач, внутренние названия полей.",
        "",
        "## Письма",
        "",
        "- 120-200 слов, обычный текст, без списков.",
        "- Структура: «Здравствуйте!», кто я и сколько лет опыта, чем зацепила вакансия и 2-3 факта под её требования, честно про пробел, предложить созвон, контакты одной строкой, «Спасибо за внимание!», подпись.",
        "",
    ]
    return "\n".join(lines)


# раздел «## Веса оценки» для нового rules.md: веса по умолчанию из scripts/rubric.py
WEIGHTS_SECTION = [
    "## Веса оценки",
    "",
    "Балл вакансии считает `scripts/rubric.py`. Агент ставит пять осей от 0 до 10, итог это среднее с весами, "
    "округлённое вниз. Чтобы что-то стало важнее, увеличьте его вес, неважное поставьте 0 (в сумме не обязательно 100). "
    "Пороги задают, с какого балла вердикт «откликаться» и «можно». После правки весов интерфейс пересчитает баллы сам.",
    "",
] + [f"- {rubric.AXIS_LABELS[k]}: {rubric.DEFAULT_WEIGHTS[k]}" for k in rubric.AXES] + [
    f"- Откликаться от: {rubric.DEFAULT_THRESHOLDS['go']}",
    f"- Можно от: {rubric.DEFAULT_THRESHOLDS['maybe']}",
    "",
]


def word_rx(word):
    return re.escape(word.lower()).replace("\\ ", " ").replace("\\-", "-")


def merge_words(old_rx, labels):
    """Новая регулярка из слов-чипсов. Слова, которые уже были, пишем в исходном виде (с \\b и т.п.),
    новые как подстроку. Если список не менялся, регулярку оставляем как есть"""
    items = alt_labels(old_rx)
    if [label for label, _ in items] == labels:
        return old_rx, False
    raw = dict(items)
    return "|".join(raw.get(w) or word_rx(w) for w in labels), True


def build_config(d):
    """config.json: за основу берём существующий (запросы hh с городом, каналы и прочее не трогаем),
    а если его нет, config.example.json"""
    existing = read_json(CONFIG, None) if CONFIG.exists() else None
    base_existing = isinstance(existing, dict)
    cfg = existing if base_existing else read_json(CODE_ROOT / "config.example.json", {})
    include_changed = False
    if d["include"]:
        cfg["include"], include_changed = merge_words(cfg.get("include", ""), d["include"])
    cfg["exclude"] = merge_words(cfg.get("exclude", ""), d["exclude"])[0] or "(?!)"
    hh = cfg.get("hh")
    if isinstance(hh, dict) and hh.get("queries") and d["include"] and (include_changed or not base_existing):
        query = dict(hh["queries"][0])
        query["text"] = " OR ".join(d["include"][:8])
        if not base_existing:
            if d["formats"] == ["удалёнка"]:
                query["schedule"] = "remote"
            else:
                query.pop("schedule", None)
            hh["queries"] = [query]
        else:
            # свои запросы (например, второй с area по городу) оставляем, меняем только текст первого
            hh["queries"] = [query] + list(hh["queries"][1:])
    chosen = d["sources"]
    for key, section in cfg.items():
        if not isinstance(section, dict):
            continue
        on = chosen.get(key, section.get("enabled") is not False) if isinstance(chosen, dict) else True
        if section.get("kind") == "заказ" and not d["freelance"]:
            on = False
        section["enabled"] = bool(on)
    return cfg


def save_profile(payload):
    demo_guard()

    def s(key, limit=200):
        return " ".join(str(payload.get(key) or "").split())[:limit]
    d = {
        "name": s("name", 80), "role": s("role", 120), "city": s("city", 60), "salary": s("salary", 40),
        "telegram": s("telegram", 60), "email": s("email", 80).rstrip("."), "phone": s("phone", 40),
        "grades": clean_list(payload.get("grades"), 6), "formats": clean_list(payload.get("formats"), 3),
        "stack": clean_list(payload.get("stack")), "include": clean_list(payload.get("include"), 80),
        "exclude": clean_list(payload.get("exclude"), 120),
        "relocate": bool(payload.get("relocate")), "freelance": bool(payload.get("freelance")),
        "sources": payload.get("sources") if isinstance(payload.get("sources"), dict) else {},
    }
    if not d["name"]:
        raise ValueError("укажите имя: оно пойдёт в подпись письма")
    rules_path = PROFILE / "rules.md"
    with LOCK:
        d["weights_md"] = rubric.rules_section(read_text(rules_path), "Веса оценки")
        cfg = build_config(d)
        indent = json_indent(read_text(CONFIG)) if CONFIG.exists() else 1
        backups = [b for b in (backup(rules_path), backup(CONFIG)) if b]
        _BACKED.add(str(CONFIG))
        write_atomic(rules_path, build_rules(d))
        write_json(CONFIG, cfg, indent)
    return {"written": [rel_or_str(rules_path), rel_or_str(CONFIG)], "backups": backups}


# ---------- запуск Claude Code ----------

JOBS = {}

PROMPTS = {
    "letter": (
        "Прочитай .claude/agents/letter-writer.md и выполни работу этого агента для одной вакансии: {file}. "
        "Разбор вакансии, если есть: {scores}. Письмо сохрани в letters/{today}/ по правилам агента. "
        "Если файл с таким именем уже есть, не перезаписывай его, а сохрани новый как <имя>-v2.txt "
        "(или следующий свободный номер). Потом прочитай .claude/agents/fact-checker.md и проверь новое письмо "
        "по его правилам, включая файл .facts.json рядом с письмом. "
        "Никуда не откликайся и ничего не отправляй. В конце одной строкой выведи путь к письму."
    ),
    "factcheck": (
        "Прочитай .claude/agents/fact-checker.md и проверь письмо {file} по правилам этого агента. "
        "Исправления вноси прямо в письмо, результат проверки запиши в {facts}. "
        "Ничего не отправляй. В конце одной строкой: сколько утверждений подтверждено и сколько нет."
    ),
    "score_date": (
        "Прочитай .claude/agents/vacancy-scorer.md и оцени вакансии из inbox/{date}/ по правилам этого агента. "
        "Запиши digest/{date}-scores.json (у вакансий оси по рубрике v1: axes, axes_why, caps, cap_reason, confidence, why, to_ten, "
        "match, gaps, pros, risks, requirements; балл и вердикт не пиши, их посчитает scripts/rubric.py) и digest/{date}-scores.md "
        "с маркерами таблицы и разборами. Ничего не отправляй. В конце одной строкой: сколько вакансий оценено."
    ),
    "score_file": (
        "Прочитай .claude/agents/vacancy-scorer.md и оцени по правилам этого агента одну вакансию: {file}. "
        "Добавь или обнови её запись в digest/{date}-scores.json: у вакансии поля по рубрике v1 (file, rubric, axes, axes_why, caps, "
        "cap_reason, confidence, why, to_ten, match, gaps, pros, risks, requirements, балл и вердикт не пиши), у заказа как раньше "
        "(file, score, verdict, why, match, gaps, pros, risks). "
        "остальные записи в файле не трогай. Если есть digest/{date}-scores.md, допиши туда разбор этой вакансии блоком «### ...» со строкой «- Файл: {file}». "
        "Ничего не отправляй. В конце одной строкой: оси через косую черту и флаги, если есть."
    ),
}
TOOL_WORDS = {"Read": "читает", "Write": "пишет", "Edit": "правит", "Grep": "ищет в", "Glob": "смотрит файлы"}
PROCS = {}  # id задачи -> процесс claude (отдельно от JOBS, чтобы /api/jobs не видел изменения словаря задачи)
# что проверяем после задачи: агент не должен ничего менять вне letters/ и digest/
GUARDED = ("scripts", ".claude", "profile", "examples")
GUARDED_FILES = ("CLAUDE.md", "README.md", "config.json", "config.example.json", "tracker.csv", "Вакансии.command")


def profile_link_reads():
    """Маски чтения для файлов профиля, которые лежат в другой папке (в profile/ симлинк). Claude Code разрешает
    чтение по ссылке, только если разрешён и файл, на который она ведёт: без этого агент не увидел бы резюме"""
    out = []
    for path in sorted(PROFILE.iterdir()) if PROFILE.is_dir() else []:
        if not path.is_symlink() or path.suffix not in (".md", ".txt") or not path.is_file():
            continue
        target = str(path.resolve())
        if SAFE_ABS_RE.fullmatch(target) and ".." not in target.split("/"):
            out.append(f"Read(/{target})")  # //путь в правилах Claude Code это путь от корня диска
    return out


def claude_cmd(prompt, edit_globs, max_turns=40):
    """Команда запуска Claude Code. Инструменты только файловые (--tools), без Bash и сети;
    правка разрешена только по маскам edit_globs (Edit(...) покрывает и Write), остальное
    в режиме dontAsk отклоняется без вопросов. MCP-серверы пользователя не подключаем.
    В промпте только пути к файлам: текст вакансии агент читает сам, в argv его нет.
    Чтение (Read, Grep, Glob) тоже только внутри корня данных (./**), вне его отказ. Исключение: файлы, на которые
    ведут симлинки из profile/. Папка state/ закрыта: там ключи API, агенту они не нужны.
    Потолки: ходов (--max-turns) и денег (--max-budget-usd), сессия не сохраняется на диск"""
    for g in edit_globs:
        # маски склеиваются через запятую: запятая, скобка, звёздочка или пробел в имени дали бы агенту
        # право править что угодно, поэтому такие имена не пускаем совсем
        if not SAFE_GLOB_RE.fullmatch(g) or ".." in g:
            raise ValueError("недопустимое имя файла для задачи ИИ")
    # читать только внутри папки данных: без маски Read открыл бы и ~/.ssh
    allowed = ["Read(./**)", "Grep(./**)", "Glob(./**)"] + profile_link_reads() + [f"Edit(./{g})" for g in edit_globs]
    return [claude_status()["path"], "-p", prompt,
            "--tools", "Read,Grep,Glob,Write,Edit",
            "--permission-mode", "dontAsk",
            "--allowedTools", ",".join(allowed),
            "--disallowedTools", "Bash,WebFetch,WebSearch,Read(./state/**)",
            "--strict-mcp-config",
            "--max-turns", str(max_turns),
            "--max-budget-usd", MAX_BUDGET_USD,
            "--no-session-persistence",
            "--output-format", "stream-json", "--verbose"]


def snapshot():
    out = {}
    for folder, pattern in ((LETTERS, "*/*"), (DIGEST, "*")):
        if folder.exists():
            for p in folder.glob(pattern):
                if p.is_file():
                    out[rel(p)] = p.stat().st_mtime_ns
    return out


def guard_snapshot():
    """(mtime_ns, размер) файлов кода и профиля: после задачи сравниваем, не тронул ли агент лишнего"""
    out = {}
    for name in GUARDED:
        folder = ROOT / name
        if folder.is_dir():
            for p in folder.rglob("*"):
                key = p.relative_to(ROOT).as_posix()
                if p.is_file() and is_guarded(key):
                    state = file_state(p)
                    if state is not None:
                        out[key] = state
    for name in GUARDED_FILES:
        state = file_state(ROOT / name)
        if state is not None:
            out[name] = state
    return out


def jobs_snapshot():
    """Копии задач для ответа: словари копируем целиком (под GIL это атомарно), рабочий поток их не ломает"""
    return [dict(j) for j in list(JOBS.values())]


def job_public(job):
    return dict(job)


def job_base(file):
    """hh-123 для inbox/<дата>/hh-123.md: так называются письма к этой вакансии"""
    path = ROOT / file
    index = read_json(path.parent / "index.json", [])
    item = next((i for i in index if isinstance(i, dict) and i.get("file") == file), None)
    if item and item.get("source") and item.get("id"):
        return f"{item['source']}-{item['id']}"
    return path.stem


def related_files(job, changed):
    """Из изменённых файлов оставляем только те, что относятся к цели задачи"""
    action, target = job["action"], job["target"]
    out = []
    for p in changed:
        name = pathlib.PurePosixPath(p)
        if action == "letter" and p.startswith("letters/"):
            stem = name.name.split(".")[0]
            stem = stem[len("zakaz-"):] if stem.startswith("zakaz-") else stem
            if stem == job.get("base") or stem.startswith(job.get("base", "") + "-"):
                out.append(p)
        elif action == "factcheck":
            if p == target or p == rel_or_str(facts_path(ROOT / target)):
                out.append(p)
        elif action == "score" and p.startswith(f"digest/{job.get('date', '')}-scores"):
            out.append(p)
    return out


def start_job(payload):
    action = payload.get("action")
    if action not in ("letter", "factcheck", "score"):
        raise ValueError("action: letter, factcheck или score")
    gen = gen_state()
    if not gen["enabled"]:
        raise ValueError(gen["reason"])
    mode = gen["mode"]
    today = dt.date.today().isoformat()
    file, date = (payload.get("file") or "").strip(), (payload.get("date") or "").strip()
    extra = {}
    if action == "factcheck":
        path = letter_path(file)
        file = rel(path)
        if not is_editable(file):
            raise ValueError("Проверять можно только письма из letters/<дата>/ с именем из букв, цифр, точки, "
                             "дефиса и подчёркивания. Образцы не трогаем.")
        facts = rel(facts_path(path))
        prompt = PROMPTS["factcheck"].format(file=file, facts=facts)
        target, globs, key = file, [file, facts], "factcheck"
    elif action == "letter" or (action == "score" and file):
        path = (ROOT / file).resolve()
        if INBOX.resolve() not in path.parents or path.suffix != ".md" or not path.is_file():
            raise ValueError("нет такой вакансии")
        file, date = rel(path), path.parent.name
        scores = f"digest/{date}-scores.md" if (DIGEST / f"{date}-scores.md").exists() else "нет"
        key = "letter" if action == "letter" else "score_file"
        prompt = PROMPTS[key].format(file=file, scores=scores, today=today, date=date)
        target = file
        if action == "letter":
            extra["base"] = job_base(file)
            globs = [f"letters/{today}/**"]
        else:
            extra["date"] = date
            globs = [f"digest/{date}-scores.json", f"digest/{date}-scores.md"]
    else:
        if not DAY_RE.fullmatch(date) or not is_inbox_day(INBOX / date):
            raise ValueError("нет папки inbox/<дата>")
        key = "score_date"
        prompt = PROMPTS[key].format(date=date)
        target, extra["date"] = f"inbox/{date}/", date
        globs = [f"digest/{date}-scores.json", f"digest/{date}-scores.md"]
    with LOCK:
        running = [j for j in list(JOBS.values()) if j["status"] == "running" and j["action"] != "fetch"]
        for job in running:
            if job["action"] == action and job["target"] == target:
                return job_public(job)
        if len(running) >= MAX_JOBS:
            raise ValueError(f"Уже идут {len(running)} задачи ИИ. Дождитесь, пока закончится хотя бы одна.")
        job_id = dt.datetime.now().strftime("%Y%m%d-%H%M%S-") + str(len(JOBS) + 1)
        job = {"id": job_id, "action": action, "target": target, "status": "running", "step": "запускается",
               "started": time.time(), "finished": None, "result": "", "files": [], "letter": "",
               "outside": [], "log": f"state/jobs/{job_id}.log", "engine": gen["engine"], "mode": mode, **extra}
        JOBS[job_id] = job
    if mode in ("local", "api"):
        threading.Thread(target=run_api_job, args=(job, mode, key), daemon=True).start()
        return job_public(job)
    cmd = claude_cmd(prompt, globs, MAX_TURNS[key])
    threading.Thread(target=run_job, args=(job, cmd), daemon=True).start()
    return job_public(job)


def run_job(job, cmd):
    JOBS_DIR.mkdir(parents=True, exist_ok=True)
    log_path = ROOT / job["log"]
    before, guard_before = guard_begin(job)
    proc = None
    try:
        with log_path.open("w", encoding="utf-8") as log:
            log.write("$ " + " ".join(cmd[:2]) + " <промпт> " + " ".join(cmd[3:]) + "\n\n" + cmd[2] + "\n\n")
            log.flush()
            proc = subprocess.Popen(cmd, cwd=str(ROOT), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                    stdin=subprocess.DEVNULL, text=True, encoding="utf-8", errors="replace", env=child_env())
            PROCS[job["id"]] = proc
            timer = threading.Timer(JOB_TIMEOUT, lambda: timeout_job(job))
            timer.start()
            for line in proc.stdout:
                log.write(line)
                log.flush()
                track_event(job, line)
            proc.wait()
            timer.cancel()
        if job["status"] == "running":
            job["status"] = "done" if proc.returncode == 0 else "error"
            if proc.returncode and not job["result"]:
                job["result"] = f"claude завершился с кодом {proc.returncode}, подробности в {job['log']}"
    except Exception as exc:  # noqa: BLE001
        job["status"], job["result"] = "error", public_error(exc)
    if job["action"] == "score" and job["status"] == "done":
        rescore_day(job)
    finish_job(job, before, guard_before)


def finish_job(job, before, guard_before):
    """Общий хвост задачи: какие файлы поменялись, какое письмо открыть, не тронуто ли лишнее"""
    after = snapshot()
    changed = sorted(p for p, m in after.items() if before.get(p) != m)
    files = related_files(job, changed)
    # путь к письму агент выводит последней строкой: ему верим больше всего
    said = re.findall(r"letters/\d{4}-\d{2}-\d{2}/[^\s`'\"«»]+?\.txt", job.get("result") or "")
    letter = next((p for p in reversed(said) if p in after), "")
    if not letter:
        letter = next((p for p in files if p.endswith(".txt")), "")
    if job["action"] == "factcheck":
        letter = job["target"]
    guard_after = guard_snapshot()
    # файлы, которые за время задачи записал сам сервер (сохранение источников, шаблона, профиля), не в счёт,
    # если после нашей записи их никто не трогал: mtime и размер те же, что мы запомнили. Но если до нашей
    # записи файл поменял кто-то ещё (check_guarded), он в счёт всегда
    RUNNING_GUARDS.pop(job["id"], None)
    tampered = TAMPERED.pop(job["id"], set())
    outside = sorted(p for p in set(guard_before) | set(guard_after) | tampered
                     if p in tampered or (guard_before.get(p) != guard_after.get(p)
                                          and not (p in guard_after and OWN_WRITES.get(p) == guard_after[p])))
    job.update(files=files, letter=letter, outside=outside[:20], finished=time.time())
    PROCS.pop(job["id"], None)


def rescore_day(job):
    """После оценки через Claude Code: балл, вердикт, таблица и TOP в digest/<дата>-scores.* по рубрике.
    Агент без Bash и сам rubric.py не запустит, поэтому считает сервер. Записи без осей не трогаем"""
    date = job.get("date", "")
    js = DIGEST / f"{date}-scores.json"
    if not DAY_RE.fullmatch(date) or not js.is_file():
        return
    md = DIGEST / f"{date}-scores.md"
    try:
        rubric.update_files(js, PROFILE / "rules.md" if (PROFILE / "rules.md").exists() else None,
                            md if md.exists() else None)
    except (OSError, ValueError) as exc:
        job["result"] = (job.get("result") or "") + f" Пересчёт по рубрике не удался: {public_error(exc)}"


API_TIMEOUT = {"score_date": 60 * 60}  # оценка целого дня локальной моделью идёт долго


def run_api_job(job, mode, key_name):
    """Задача в режимах «Локальная модель» и «Облачный API»: запросы собирает и ответы пишет код
    (scripts/aitasks.py), у модели нет файлов и инструментов. Лог без ключа и без заголовков"""
    JOBS_DIR.mkdir(parents=True, exist_ok=True)
    log_path = ROOT / job["log"]
    before, guard_before = guard_begin(job)
    cfg = llm_cfg(mode)
    key = cfg_key(cfg)
    try:
        with log_path.open("w", encoding="utf-8") as log:
            def write_log(text):
                log.write(llm.scrub(text, key).rstrip("\n") + "\n")
                log.flush()

            def step(text):
                job["step"] = text[:120]
            write_log(f"режим: {AI_MODE_LABELS[mode]}; {cfg['label']} · {cfg['model']} · {cfg['base_url']}; "
                      f"задача: {job['action']} {job['target']}; ключ: {'есть' if key else 'нет'}")
            ctx = aitasks.Ctx(ROOT, CODE_ROOT, cfg, key, owner_name=parse_rules().get("name", ""),
                              log=write_log, step=step, by=job["engine"],
                              deadline=time.time() + API_TIMEOUT.get(key_name, JOB_TIMEOUT))
            job["result"] = api_task(job, ctx)
            job["status"] = "done"
            write_log("готово: " + job["result"])
    except (llm.LLMError, ValueError, OSError) as exc:
        job["status"], job["result"] = "error", public_error(llm.scrub(exc, key))
        try:
            with log_path.open("a", encoding="utf-8") as log:
                log.write("ошибка: " + job["result"] + "\n")
        except OSError:
            pass
    except Exception as exc:  # noqa: BLE001
        job["status"], job["result"] = "error", public_error(llm.scrub(f"{exc.__class__.__name__}: {exc}", key))
    finish_job(job, before, guard_before)


def api_task(job, ctx):
    """Сама работа: оценка (файл или день), письмо с проверкой фактов, проверка письма. Возвращает итог строкой"""
    action, target = job["action"], job["target"]
    if action == "score":
        date = job["date"]
        if target.endswith(".md"):
            files = [(target, kind_of({"file": target}))]
        else:
            # день: только вакансии без оценки, уже оценённые не трогаем (и не платим за них второй раз)
            scored = day_scores(date)[0]
            index = read_json(INBOX / date / "index.json", [])
            files = [(i["file"], kind_of(i)) for i in index if isinstance(i, dict) and isinstance(i.get("file"), str)
                     and i["file"].startswith(f"inbox/{date}/") and (ROOT / i["file"]).is_file() and i["file"] not in scored]
            if not files:
                return "Все вакансии этого дня уже оценены."
        done, failed = aitasks.score_files(ctx, date, files)
        if len(files) == 1 and done:
            return "Оценка: " + aitasks.score_summary(done[0])
        return f"Оценено {len(done)} из {len(files)}" + (f", не получилось {len(failed)} (подробности в логе)" if failed else "")
    if action == "letter":
        file = target
        row = day_scores(job.get("date") or file.split("/")[1])[0].get(file, {}) if file.count("/") >= 2 else {}
        analysis = "\n".join(x for x in (
            f"Почему: {row.get('why')}" if row.get("why") else "",
            f"Совпало: {', '.join(as_list(row.get('match')))}" if row.get("match") else "",
            f"Не хватает: {', '.join(as_list(row.get('gaps')))}" if row.get("gaps") else "") if x)
        letter, fixed, left = aitasks.write_letter(ctx, file, kind_of({"file": file}), job["base"], analysis)
        job["letter"] = letter
        out = f"Письмо: {letter}."
        if fixed:
            out += " Поправлено: " + ", ".join(fixed) + "."
        try:
            fc = aitasks.factcheck(ctx, letter)
            out += f" Проверка фактов: подтверждено {fc['confirmed']} из {fc['total']}"
            out += f", цитат не найдено {fc['not_found']}." if fc["not_found"] else "."
        except llm.LLMError as exc:
            out += f" Проверка фактов не прошла: {exc}. Запустите её на экране письма."
        if left:
            out += " Замечания: " + "; ".join(left) + "."
        return out
    fc = aitasks.factcheck(ctx, target)
    out = f"Подтверждено {fc['confirmed']} из {fc['total']}"
    if fc["not_found"]:
        out += f", цитат не найдено в резюме {fc['not_found']}"
    if fc["style"]:
        out += ". Стиль: " + "; ".join(fc["style"])
    return out + "."


def timeout_job(job, message="Остановлено: дольше 15 минут"):
    proc = PROCS.get(job["id"])
    if proc and proc.poll() is None:
        job["status"], job["result"] = "error", message
        proc.kill()


def denied_paths(denials):
    """Что агенту не дали прочитать или записать: задача при этом может закончиться «успешно», но без этих данных
    (письмо без резюме), поэтому интерфейс показывает список"""
    out = []
    for d in denials if isinstance(denials, list) else []:
        inp = d.get("tool_input") if isinstance(d, dict) else None
        what = str((inp or {}).get("file_path") or (inp or {}).get("path") or "") if isinstance(inp, dict) else ""
        what = what.replace(str(ROOT) + "/", "")
        if what and what not in out:
            out.append(public_error(what)[:200])
    return out[:10]


def track_event(job, line):
    try:
        ev = json.loads(line)
    except ValueError:
        return
    if not isinstance(ev, dict):
        return
    if ev.get("type") == "assistant":
        for part in (ev.get("message") or {}).get("content") or []:
            if isinstance(part, dict) and part.get("type") == "tool_use":
                inp = part.get("input") or {}
                what = inp.get("file_path") or inp.get("pattern") or inp.get("path") or ""
                what = what.replace(str(ROOT) + "/", "")
                job["step"] = f"{TOOL_WORDS.get(part.get('name'), part.get('name'))} {what}".strip()
            elif isinstance(part, dict) and part.get("type") == "text" and part.get("text", "").strip():
                job["step"] = "думает"
    elif ev.get("type") == "result":
        job["result"] = str(ev.get("result") or "")[:800]
        job["denied"] = denied_paths(ev.get("permission_denials"))
        stop = {"error_max_turns": "Остановлено: агент сделал больше ходов, чем разрешено (--max-turns).",
                "error_max_budget_usd": f"Остановлено: задача упёрлась в потолок расходов {MAX_BUDGET_USD} $ (--max-budget-usd)."}
        if ev.get("subtype") in stop:
            job["result"] = (stop[ev["subtype"]] + " " + job["result"]).strip()
        if ev.get("is_error") or ev.get("subtype") in stop:
            job["status"] = "error"


# ---------- сводка для боковой панели ----------

def summary():
    days = inbox_days()
    latest = days[0].name if days else ""
    me = parse_rules()
    return {
        "root": root_display(),
        "repo_root": is_repo_root(),
        "demo": DEMO["on"],
        "today": dt.date.today().isoformat(),
        "latest": latest,
        "dates": [d.name for d in days],
        "me": me,
        "rules": me["exists"],
        "claude": claude_status(),
        "gen": gen_state(),
        "settings": load_settings(),
        "ai_mode": ai_mode(),
        "statuses": STATUSES,
        "jobs": jobs_snapshot(),
    }


# ---------- HTTP ----------

CSP = ("default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
       "connect-src 'self'; object-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")


ABS_PATH_RE = re.compile(r"(?<![\w:/.~])/(?:[^\s'\"/]+/)+[^\s'\"/]*")


def public_error(exc):
    """Текст ошибки для страницы: без абсолютных путей (имя пользователя, устройство диска).
    Пути внутри данных показываем от корня данных, остальные только именем файла"""
    text = str(exc) or exc.__class__.__name__
    for base in sorted({str(ROOT), str(CODE_ROOT)}, key=len, reverse=True):
        text = text.replace(base + os.sep, "").replace(base, ".")
    text = ABS_PATH_RE.sub(lambda m: "…/" + m.group(0).rstrip("/").rsplit("/", 1)[-1], text)
    home = str(pathlib.Path.home())
    return text.replace(home, "~")[:500]


# лимит тела POST по адресу; остальным хватает MAX_JSON_BODY
BODY_LIMITS = {"/api/onboarding/extract": MAX_UPLOAD_BODY}


class Handler(BaseHTTPRequestHandler):
    # медленный или зависший клиент не держит поток дольше 30 секунд
    timeout = 30

    def log_message(self, *args):
        pass

    def send(self, code, body, ctype="application/json; charset=utf-8"):
        data = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        if ctype.startswith("text/html"):
            self.send_header("Content-Security-Policy", CSP)
            self.send_header("X-Frame-Options", "DENY")
        self.end_headers()
        self.wfile.write(data)

    def host_ok(self):
        # защита от DNS rebinding: отвечаем только на запросы к 127.0.0.1/localhost
        # Host целиком: имя из списка и, если есть, порт этого сервера (без хвостов вроде «127.0.0.1:x@чужой-хост»)
        m = re.fullmatch(r"(127\.0\.0\.1|localhost|\[::1\])(?::(\d{1,5}))?", (self.headers.get("Host") or "").strip())
        if not m:
            return False
        return m.group(2) is None or int(m.group(2)) == self.server.server_address[1]

    def do_GET(self):
        if not self.host_ok():
            return self.send(403, {"error": "forbidden"})
        url = urllib.parse.urlparse(self.path)
        qs = urllib.parse.parse_qs(url.query)
        one = lambda k: qs.get(k, [""])[0]  # noqa: E731
        try:
            if url.path in STATIC:
                name, ctype = STATIC[url.path]
                self.send(200, (UI_DIR / name).read_bytes(), ctype)
            elif url.path == "/api/items":
                self.send(200, {"items": all_items(), "statuses": STATUSES})
            elif url.path == "/api/apps":
                self.send(200, {"apps": applications(), "statuses": STATUSES})
            elif url.path == "/api/item":
                self.send(200, item_detail(one("file")))
            elif url.path == "/api/letters":
                self.send(200, {"letters": read_letters(qs.get("p", []))})
            elif url.path == "/api/letter":
                self.send(200, letter_detail(one("path")))
            elif url.path == "/api/summary":
                self.send(200, summary())
            elif url.path == "/api/settings":
                self.send(200, settings_info())
            elif url.path == "/api/claude":
                self.send(200, {**claude_status(refresh=bool(one("refresh"))), "gen": gen_state()})
            elif url.path == "/api/onboarding":
                self.send(200, onboarding_state())
            elif url.path == "/api/ai":
                self.send(200, {**ai_public(), "gen": gen_state()})
            elif url.path == "/api/jobs":
                self.send(200, {"jobs": jobs_snapshot(), "gen": gen_state()})
            elif url.path == "/api/sources":
                self.send(200, sources_state())
            elif url.path == "/api/letter-template":
                self.send(200, template_state())
            else:
                self.send(404, {"error": "not found"})
        except Exception as exc:  # noqa: BLE001
            self.send(400, {"error": public_error(exc)})

    def do_POST(self):
        # защита от чужих страниц в браузере: свой заголовок X-Prichal межсайтовая страница без
        # preflight-запроса не поставит (а OPTIONS мы не обслуживаем), Origin если есть, то наш
        origin = self.headers.get("Origin", "")
        host = self.headers.get("Host", "")
        if (not self.host_ok() or self.headers.get("X-Prichal") != "1"
                or (origin and origin != "http://" + host.strip())):
            return self.send(403, {"error": "forbidden"})
        path = urllib.parse.urlparse(self.path).path
        # без Content-Length не читаем (411), больше лимита не читаем (413), не JSON не разбираем (415)
        length = self.headers.get("Content-Length")
        if length is None or self.headers.get("Transfer-Encoding"):
            return self.send(411, {"error": "нужен заголовок Content-Length"})
        try:
            size = int(length)
        except ValueError:
            return self.send(400, {"error": "неверный Content-Length"})
        limit = BODY_LIMITS.get(path, MAX_JSON_BODY)
        if size < 0:
            return self.send(400, {"error": "неверный Content-Length"})
        if size > limit:
            self.close_connection = True
            big = "файл больше 10 МБ" if path in BODY_LIMITS else f"запрос больше {limit // (1024 * 1024)} МБ"
            return self.send(413, {"error": big})
        ctype = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
        if ctype != "application/json":
            self.close_connection = True
            return self.send(415, {"error": "нужен Content-Type: application/json"})
        try:
            payload = json.loads(self.rfile.read(size) or b"{}")
            if not isinstance(payload, dict):
                raise ValueError("ожидается JSON-объект")
            routes = {
                "/api/status": update_app,
                "/api/ui": set_ui,
                "/api/letter": save_letter,
                "/api/facts": set_fact,
                "/api/settings": save_settings,
                "/api/source": set_source,
                "/api/onboarding/extract": extract_resume,
                "/api/onboarding/preview": lambda d: resume_preview(str(d.get("text") or "")),
                "/api/onboarding/resume": save_resume,
                "/api/onboarding/profile": save_profile,
                "/api/run": start_job,
                "/api/ai": save_ai,
                "/api/ai/test": test_ai,
                "/api/sources": save_sources,
                "/api/sources/check": check_source,
                "/api/sources/filter-test": test_filter,
                "/api/sources/fetch": start_fetch,
                "/api/letter-template": save_template,
                "/api/letter/template": template_letter,
            }
            fn = routes.get(path)
            if not fn:
                return self.send(404, {"error": "not found"})
            self.send(200, fn(payload))
        except Conflict as exc:
            self.send(409, {"error": public_error(exc), "conflict": True})
        except TooLarge as exc:
            self.send(413, {"error": public_error(exc)})
        except Exception as exc:  # noqa: BLE001
            self.send(400, {"error": public_error(exc)})


def demo_copy():
    """Демо открываем во временной копии examples/demo: клики (статусы, правки писем, переключатели)
    не меняют файлы репозитория. Копия удаляется при выходе"""
    src = CODE_ROOT / "examples" / "demo"
    if not src.is_dir():
        raise SystemExit(f"нет папки {src}")
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="prichal-demo-"))
    target = tmp / "demo"
    shutil.copytree(str(src), str(target), ignore=shutil.ignore_patterns("state", "*.bak-*", ".DS_Store"))
    DEMO.update(on=True, src=src)
    atexit.register(shutil.rmtree, str(tmp), True)
    # kill <pid> тоже должен убрать копию: SIGTERM превращаем в обычный выход
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    return target


def main():
    parser = argparse.ArgumentParser(description="Причал: веб-интерфейс поиска работы")
    parser.add_argument("--port", type=int, default=8777)
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--root", help="папка с данными (inbox/, digest/, letters/, tracker.csv, state/, profile/, config.json)")
    parser.add_argument("--demo", action="store_true", help="открыть демо-данные из examples/demo")
    args = parser.parse_args()
    if args.demo:
        set_root(demo_copy())
    elif args.root:
        set_root(args.root)
    if not ROOT.is_dir():
        raise SystemExit(f"нет папки {ROOT}")
    # если порт занят другой программой, берём следующий свободный
    for port in range(args.port, args.port + 20):
        try:
            server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
            break
        except OSError:
            continue
    else:
        raise SystemExit(f"порты {args.port}-{args.port + 19} заняты")
    server.daemon_threads = True
    url = f"http://127.0.0.1:{port}"
    where = f"демо, временная копия {ROOT}" if DEMO["on"] else str(ROOT)
    print(f"Причал открыт: {url}  (данные: {where}; Ctrl+C чтобы остановить)", flush=True)
    if not args.no_browser:
        threading.Timer(0.5, webbrowser.open, [url]).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
