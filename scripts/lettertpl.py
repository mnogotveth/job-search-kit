"""Черновик письма по шаблону, без ИИ (режим «без ИИ» в интерфейсе).

Шаблон: profile/letter-template.md (если его нет, при первом использовании копируется из
examples/profile/letter-template.md). Плейсхолдеры:
  {имя} {роль} {стаж}              из «## Кто я» в profile/rules.md
  {контакты} {подпись}            из «## Контакты и подпись»
  {должность} {компания}          из вакансии
  {совпало}                       навыки из вакансии, которые есть в строке стека резюме («Навыки: ...»,
                                  «Стек: ...», раздел «## Навыки» или «## 2. Ключевые навыки»: строки-теги
                                  и строки «Группа: a, b») или в выбранных строках-фактах. Сначала навыки
                                  из строк стека, потом из фактов. rules.md сюда не идёт: там бывают
                                  пробелы («Пробелы: Kafka, Go»). В строке стека элемент (по запятым и ;)
                                  с «изучаю», «пробел», «не работал», «хочу», «планирую», «осваиваю»,
                                  «(learning)» выкидывается, а с маркером в начале («Изучаю: Kafka, Go»)
                                  вся строка. Раздел стека закрывает любой заголовок не про стек и всегда
                                  подзаголовки «Изучаю», «Пробелы», «Хочу», «Планирую», «Не работал», «Gaps», «Learning»
  {факты}                         2-3 строки-пункта из резюме с этими навыками, дословно (длинные обрезаны
                                  до первых предложений). resume-long.md читается, только если из
                                  resume-short.md набралось меньше трёх
Пустой плейсхолдер заменяется пустым: строка, где все плейсхолдеры пустые, убирается целиком
(и строка-подводка с двоеточием над ней), в остальных убираются повисшие запятые и предлоги.
Фильтры строк-фактов (по разделам profile/rules.md):
  - строка длиннее MAX_FACT_LEN символов обрезается до первых предложений, которые влезают, а если
    первое не влезает, по последней запятой или границе слова; обрезанный кусок остаётся дословным;
    внутри числа («4 210») и после «с X» без «до Y» не режем: отступаем к запятой или концу предложения,
    а если их нет, строка не берётся;
  - заметки и реквизиты не берутся: «LinkedIn Headline: ...», «Summary: ...», «Ссылка: ...»,
    «Telegram: ...», «TODO», инструкции себе («... не делать, пока нет ...», «не писать», «не указывать»);
  - если есть раздел «## Цифры», строка с числом не из него не берётся («4 210» = «4210», «1,5» = «1.5»;
    числа внутри латинских слов вроде N+1, S3, OAuth2 не считаются; версия не считается числом только
    после известной технологии (Django 5, aiogram 3) или в форме с точкой после латинского слова
    (Python 3.11, SQLAlchemy 2.0), и если дальше не идёт русское слово: «Celery 30 воркеров», «API 15 банков»
    это числа);
  - из раздела «## NDA» берутся названия: латинские слова с заглавной буквой (PayFox, Zorro; короткие
    аббревиатуры вроде SD, PR, NDA не берутся) и слова в кавычках «...»/"...". Не берутся только названия
    из части предложения с утвердительным «можно»/«разрешено» без оговорок («Название X упоминать можно»,
    «..., а X можно»); «можно не», «не всегда», «только если», «только с», «с согласия», «не разреш»,
    «без разреш», «нельзя» в той же части делают её запретом. Строка с таким названием не берётся.
Строки фактов берутся из резюме как есть; в .facts.json они confirmed, только если цитата нашлась
в файлах профиля (без шаблона письма) и прошла фильтры цифр и NDA. Строка {совпало} тоже идёт в claims:
навыки из строк стека confirmed с цитатой этой строки, навыки только из строк-фактов unconfirmed.
"""
import json
import pathlib
import re

import aitasks

PLACEHOLDERS = ("имя", "роль", "стаж", "должность", "компания", "совпало", "факты", "контакты", "подпись")
PH_RE = re.compile(r"\{(" + "|".join(PLACEHOLDERS) + r")\}")
TEMPLATE_REL = "profile/letter-template.md"
EXAMPLE_REL = "examples/profile/letter-template.md"
MAX_TEMPLATE = 20000
MAX_FACTS = 3
MAX_FACT_LEN = 260
MIN_FACT_CUT = 40  # обрезанный факт короче этого не годится: тогда режем не по предложению, а по запятой или слову
# стаж: «больше 4 лет», «3 года», но не «2021 года» (год, а не стаж); хвост до » ( ) , . ;
STAZH_RE = re.compile(r"(?:(?:около|больше|более|почти|свыше|меньше|до)\s+)?(?<![\d.,])\d{1,2}(?:[.,]\d+)?\+?\s*"
                      r"(?:лет|года|год)(?![а-яё])[^«»(),.;\n]*", re.I)
# «N лет» стаж, только если рядом (в той же части фразы) слово про работу: «Мне 27 лет» это возраст
STAZH_CTX_RE = re.compile(r"(?<![а-яё])(?:опыт|стаж(?!ир)|разработк|коммерческ|разработчик[а-яё]*|работа[а-яё]*|программирую|"
                          r"пиш[а-яё]*\s+на|в\s+(?:IT|ИТ)(?![\w]))", re.I)
# хвост стажа обрывается перед этими словами: «6 лет в IT» -> «6 лет», «3 года пишу на Python» -> «3 года»
STAZH_TAIL_STOP_RE = re.compile(r"\s+(?:разработчик[а-яё]*|работа[а-яё]*|пиш[а-яё]*\s+на|в\s+(?:IT|ИТ)(?![\w]))", re.I)
# части фразы: по запятым, точкам и точкам с запятой, но не внутри дробей «4,5 года»
STAZH_PART_RE = re.compile(r"[,.](?!\d)|[;!?]")
# форма из «Кто я» и «Факты»: «Стаж коммерческой разработки: «больше 4 лет».» Слово «Стаж» целиком, не «Стажировка»
STAZH_LINE_RE = re.compile(r"(?<![а-яё])Стаж(?![а-яё])[^:\n]*:\s*(?:«([^«»\n]+)»|([^«»(),.;\n]+))", re.I)
BULLET_RE = re.compile(r"^\s*(?:[-*•]|\d+[.)])\s+(.+?)\s*$")
# строки стека в резюме: «Стек: ...», «Навыки: ...», «- **Skills**: ...», а также строки-теги и «Группа: a, b»
# под заголовком «## Навыки», «## 2. Ключевые навыки», «## 4. Стек по группам»
STACK_WORDS = r"(?:(?:основной|ключевые|технический|технологический|мой|technical|key|core|hard)\s+)?(?:стек|навыки|skills|технологии|tech(?:nical)?\s+stack|stack|инструменты)"
STACK_LINE_RE = re.compile(r"^\s*(?:[-*•]\s+)?(?:\*\*|__)?" + STACK_WORDS + r"(?![\w])[^:\n]{0,40}:\s*(?:\*\*|__)?\s*(\S.*?)\s*$", re.I)
STACK_HEAD_RE = re.compile(r"^#{1,6}\s*(?:\d+(?:\.\d+)*[.)]?\s+)?" + STACK_WORDS + r"(?![\w])", re.I)
# маркеры навыков без опыта: «Изучаю: Kafka», «Go (изучаю)», «Kafka: не работал», «Пробелы: Go». Целым словом;
# learning и gaps только в скобках, после двоеточия или как префикс «Learning:»: «Machine Learning» маркером не считается
NOT_STACK_RE = re.compile(r"(?<![\wа-яё])(?:изуча[а-яё]*|пробел[а-яё]*|не\s+работал[а-яё]*|хочу|планирую|осваива[а-яё]*)(?![\wа-яё])|"
                          r"[(:]\s*(?:learning|gaps)(?![\w])|^\s*(?:learning|gaps)\s*:", re.I)
# префикс строки стека «Стек:», «**Навыки**:», «Группа:», «Изучаю:»
STACK_PREFIX_RE = re.compile(r"^(?:\*\*|__)?[^:,;\n]{1,40}?(?:\*\*|__)?:\s*")
# подзаголовок раздела стека про навыки без опыта: закрывает раздел всегда
GAP_HEAD_RE = re.compile(r"(?<![\wа-яё])(?:изуча[а-яё]*|пробел[а-яё]*|хочу|планир[а-яё]*|не\s+работал[а-яё]*|gaps?|learning)(?![\wа-яё])", re.I)
# «Группа: a, b, c» внутри раздела стека
GROUP_RE = re.compile(r"^(?:\*\*|__)?([^:\n]{1,40}?)(?:\*\*|__)?:\s*(\S.*)$")


def read(path):
    try:
        return pathlib.Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return ""


def section(md, title):
    m = re.search(r"^## " + re.escape(title) + r"\s*\n(.*?)(?=^## |\Z)", md or "", re.M | re.S)
    return m.group(1).strip() if m else ""


def template_text(root, code_root, create=True):
    """(текст шаблона, создан ли файл сейчас). В демо create=False: профиль не трогаем"""
    path = pathlib.Path(root) / TEMPLATE_REL
    text = read(path)
    if text.strip():
        return text, False
    example = read(pathlib.Path(code_root) / EXAMPLE_REL)
    if create and example and not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        aitasks.write_atomic(path, example)
        return example, True
    return example, False


def balance(text):
    """Убирает непарные «» и (): «больше 4 лет»» -> «больше 4 лет», «3 года (Django» -> «3 года Django»"""
    chars = list(text)
    for op, cl in (("«", "»"), ("(", ")")):
        stack = []
        for i, ch in enumerate(chars):
            if ch == op:
                stack.append(i)
            elif ch == cl:
                if stack:
                    stack.pop()
                else:
                    chars[i] = ""
        for i in stack:
            chars[i] = ""
    return " ".join("".join(chars).split())


def find_stazh(rules):
    """Стаж из profile/rules.md: сначала форма «Стаж ...: «X»» в «Кто я» и «Факты», потом «N лет» в «Кто я».
    Годы (4 цифры) стажем не считаются, «N лет» без слова про работу в той же части фразы тоже («Мне 27 лет»)"""
    who, facts = section(rules, "Кто я"), section(rules, "Факты")
    for part in (who, facts):
        m = STAZH_LINE_RE.search(part)
        if m:
            value = balance((m.group(1) or m.group(2) or "").strip()).strip(" .,;:")
            if value and not re.fullmatch(r"(?:с\s+)?\d{4}(?:\s*(?:года|год|г))?\.?", value, re.I):
                return value
    for ln in who.splitlines():
        for part in STAZH_PART_RE.split(ln):
            m = STAZH_RE.search(part)
            if m and STAZH_CTX_RE.search(part):
                value = m.group(0)
                stop = STAZH_TAIL_STOP_RE.search(value)
                if stop:
                    value = value[:stop.start()]
                value = balance(value.strip()).strip(" .,;:")
                if value:
                    return value
    return ""


def profile_data(rules, me):
    """Имя, роль, стаж, контакты и подпись из profile/rules.md. me: результат web.parse_rules()"""
    stazh = find_stazh(rules)
    contacts_md = " ".join(section(rules, "Контакты и подпись").split())
    contacts, sign = contacts_md, ""
    m = re.search(r"Подпись:\s*(.+?)\.?\s*$", contacts_md)
    if m:
        sign = m.group(1).strip()
        contacts = contacts_md[:m.start()].strip()
    contacts = contacts.rstrip(" .")
    if re.fullmatch(r"(?:контакты\s+)?не указаны", contacts, re.I):
        contacts = ""
    name = (me.get("name") or "").strip()
    role = (me.get("role_only") or "").strip()
    return {"имя": name, "роль": role, "стаж": stazh, "контакты": contacts, "подпись": sign or name}


def vacancy_data(text):
    """Должность и компания из шапки файла вакансии inbox/<дата>/<файл>.md"""
    title = ""
    m = re.search(r"^# (.+)$", text or "", re.M)
    if m:
        title = m.group(1).strip()
    company = ""
    m = re.search(r"^- Компания: (.+)$", text or "", re.M)
    if m:
        company = m.group(1).strip()
        if re.fullmatch(r"(?:компания\s+)?не указана|-", company, re.I):
            company = ""
    return {"должность": title[:160], "компания": company[:120]}


# латинские слова с цифрами (N+1, S3, OAuth2, HTTP/2, 2GIS, B2) числами не считаем
LATIN_DIGIT_RE = re.compile(r"[A-Za-z][\w+#/.-]*\d[\w+#/.-]*|\d+[A-Za-z][\w+#/.-]*")
# технологии, после которых целое число это версия: «Django 5», «aiogram 3», «Pydantic 2»
VERSION_TECH = {
    "python", "django", "drf", "fastapi", "flask", "aiohttp", "aiogram", "celery", "redis", "postgresql", "postgres",
    "mysql", "mongodb", "clickhouse", "elasticsearch", "kafka", "rabbitmq", "docker", "kubernetes", "linux", "ubuntu",
    "debian", "centos", "nginx", "pytest", "sqlalchemy", "alembic", "pydantic", "graphql", "java", "kotlin",
    "javascript", "typescript", "react", "vue", "angular", "node", "node.js", "next.js", "nuxt", "php", "laravel",
    "symfony", "ruby", "rails", "rust", "terraform", "ansible", "prometheus", "grafana", "airflow", "spark",
    "pandas", "numpy", "selenium", "playwright", "scrapy", "bitrix", "wordpress", "bootstrap", "webpack", "vite",
    "jquery", "spring", "swift", "go", "golang", "scala", "dart", "flutter", "gpt", "openapi", "swagger", "oauth",
    "html", "css", "tls", "ssl", "http",
}
# версия после латинского слова: целое только после технологии из VERSION_TECH («Django 5»), с точкой после
# любого («Python 3.11», «SQLAlchemy 2.0»). Не версия, если дальше единица измерения («Redis 10 мс») или русское
# слово, кроме «и»/«или»: «Celery 30 воркеров», «API 15 банков» это числа
VERSION_RE = re.compile(r"(?<![\w.+#-])([A-Za-z][A-Za-z0-9+#.-]*)\s+(\d{1,2}(?:\.\d{1,2}){0,2})(?!\d|[.,]\d)"
                        r"(?!\s*(?:%|x(?![a-z])|×|ms|rps|rpm)(?![a-z]))"
                        r"(?!\s*(?!(?:и|или)(?![а-яё]))[а-яё])", re.I)
# «4 210» и «4210» одно число, «1,5» и «1.5» тоже
NUM_RE = re.compile(r"(?<![\d.,])\d{1,3}(?:[   ]\d{3})+(?![\d])|\d+(?:[.,]\d+)?")
ABBR_SKIP = {"NDA", "SD", "PR", "ID", "API", "CRM", "URL"}
# пункты-реквизиты, а не достижения: «- Должность: ...», «- Период: ...», «- Стек: ...»
META_RE = re.compile(r"^(?:\*\*|__)?(?:должность|позиция|роль|период|даты|сроки?|компания|город|формат|занятость|"
                     r"ссылка|сайт|github|проект|стек|навыки|технологии|инструменты|skills|stack)(?:\*\*|__)?\s*:", re.I)
# заметки себе и реквизиты профилей: «LinkedIn Headline: ...», «About (по-английски):», «Telegram: @...»,
# «TODO», «Второе резюме не делать, пока нет ...», «Грейд в заголовок не ставить»
NOTE_RES = (
    re.compile(r"^(?:\*\*|__)?(?:linkedin|headline|summary|about|bio|cover\s+letter)(?![\w-])[^:\n]{0,60}:", re.I),
    re.compile(r"^(?:\*\*|__)?(?:github|gitlab|telegram|e-?mail|phone|site|url|link|portfolio|contacts?|cv|"
               r"ссылк[аи]|телефон|почта|контакты|сайт|портфолио)(?:\*\*|__)?\s*:", re.I),
    re.compile(r"^(?:\*\*|__)?(?:заметка|примечание|вариант\s+для)(?![а-яё])", re.I),
    re.compile(r"(?<![\w])(?:TODO|FIXME|headline)(?![\w])", re.I),
    re.compile(r"(?<![а-яё])(?:не\s+(?:делать|писать|указывать|упоминать|ставить|называть|выносить|добавлять)|"
               r"пока\s+нет|вариант\s+для)(?![а-яё])", re.I),
)
NOTE_WHY = "заметка или реквизит, а не достижение"
CUT_WHY = "длинная строка: не обрезать, не разорвав цифры"


def _num(raw):
    n = re.sub(r"[   ]", "", raw).replace(",", ".")
    whole, _, frac = n.partition(".")
    frac = frac.rstrip("0")
    whole = whole.lstrip("0") or "0"
    return whole + "." + frac if frac else whole


def _drop_version(m):
    name, ver = m.group(1), m.group(2)
    if "." in ver or name.lower() in VERSION_TECH:
        return name + " "
    return m.group(0)


def _plain(text):
    """Текст без цифр внутри латинских слов и без версий после латинских слов"""
    return LATIN_DIGIT_RE.sub(" ", VERSION_RE.sub(_drop_version, text or ""))


def numbers(text):
    """Числа из текста как строки: «4 210» -> «4210», «1,5» -> «1.5». Без цифр внутри латинских слов
    и без версий («Django 5», «Python 3.11»)"""
    return [_num(m.group(0)) for m in NUM_RE.finditer(_plain(text))]


def allowed_numbers(rules):
    """Белый список чисел из «## Цифры» в profile/rules.md. None, если раздела нет (тогда числа не проверяем).
    В список идут и числа целиком, и их части через пробел: «4 100» в резюме сойдётся с «4» и «100»"""
    sec = section(rules, "Цифры")
    if not sec:
        return None
    out = set(numbers(sec))
    for m in NUM_RE.finditer(_plain(sec)):
        out.update(_num(p) for p in m.group(0).split())
    return out


# разрешение в части предложения: утвердительное «X упоминать можно», «..., а X можно»
PERMIT_RE = re.compile(r"(?<![а-яё])(?:можно|разрешено|разрешена|разрешены|разрешается|разрешаю)(?![а-яё])", re.I)
# отрицания и оговорки: с ними часть предложения запрет, а не разрешение
CAVEAT_RE = re.compile(r"(?<![а-яё])(?:можно\s+не|не\s+всегда|только\s+если|только\s+со?|с\s+согласия)(?![а-яё])|"
                       r"(?<![а-яё])(?:не|без)\s+разреш|(?<![а-яё])нельзя(?![а-яё])", re.I)
# оговорки, которые относятся ко всему предложению: «можно, но не в письмах», «можно только в устной беседе»
SENT_CAVEAT_RE = re.compile(r"(?<![а-яё])(?:но\s+не|только|лишь|кроме|исключительно)(?![а-яё])", re.I)
QUOTED_RE = re.compile(r"«([^«»\n]{2,60})»|\"([^\"\n]{2,60})\"")
LATIN_NAME_RE = re.compile(r"(?<![\w])\d*[A-Z][A-Za-z0-9&+-]*")
# слова, которые могут стоять в части-перечне без своего смысла: «..., Beta и т.п.»
LIST_GLUE = {"и", "или", "а", "также", "т", "п", "д", "др", "пр", "прочие", "другие", "еще", "ещё"}


def _clauses(sent):
    """Части предложения по запятым и точкам с запятой вне скобок и кавычек"""
    out, buf, depth, straight = [], "", 0, False
    for ch in sent:
        if ch in "(«":
            depth += 1
        elif ch in ")»":
            depth = max(0, depth - 1)
        elif ch == '"':
            straight = not straight
        if ch in ",;" and not depth and not straight:
            out.append(buf)
            buf = ""
        else:
            buf += ch
    out.append(buf)
    return [c for c in out if c.strip()]


def _clause_names(clause):
    names = [(a or b).strip() for a, b in QUOTED_RE.findall(clause)]
    for w in LATIN_NAME_RE.findall(QUOTED_RE.sub(" ", clause)):
        w = w.strip("-+&")
        if len(w) < 2 or w.upper() in ABBR_SKIP or (w.isupper() and len(w) <= 4):
            continue
        names.append(w)
    return names


def _permits(clause):
    """Разрешение только утвердительное: «можно»/«разрешено» без отрицаний и оговорок в той же части"""
    return bool(PERMIT_RE.search(clause)) and not CAVEAT_RE.search(clause)


def _names_only(clause):
    """Часть-перечень без своих слов: « Beta и Gamma.» Она продолжает предыдущую часть"""
    rest = LATIN_NAME_RE.sub(" ", QUOTED_RE.sub(" ", clause))
    words = re.findall(r"[а-яёa-z]+", rest.lower())
    return all(w in LIST_GLUE for w in words)


def nda_names(rules):
    """Названия из «## NDA», которые нельзя выносить в письмо. Консервативно:
    латинские слова с заглавной буквой (PayFox, Zorro) и слова в кавычках «...» или "...".
    Короткие аббревиатуры (SD, PR, NDA) не берём: это виды данных, а не названия.
    Не берём только названия из части предложения с разрешением («Название X упоминать можно»,
    «Нельзя называть A, а X можно», «Можно: X, Y»). «можно не», «не всегда», «только если», «только с»,
    «с согласия», «не разреш», «без разреш», «нельзя» в той же части делают её запретом.
    Если название есть и в запрете, запрет важнее"""
    sec = section(rules, "NDA")
    names = []
    for sent in re.split(r"(?<=[.!?;])\s+|\n+", sec):
        allowed = False
        hedged = bool(SENT_CAVEAT_RE.search(sent))  # разрешение с оговоркой где угодно в предложении это запрет
        for clause in _clauses(sent):
            if _permits(clause) and not hedged:
                allowed = True
            elif not _names_only(clause):
                allowed = False
            if not allowed:
                names.extend(_clause_names(clause))
    return [n for n in dict.fromkeys(names) if aitasks.norm(n)]


def note_problem(quote):
    """Пункт резюме это заметка себе или реквизит, а не достижение: тогда причина, иначе пустая строка"""
    return NOTE_WHY if any(rx.search(quote) for rx in NOTE_RES) else ""


SENT_END_RE = re.compile(r"[.!?…](?=\s|$)")
TAIL_GLUE_RE = re.compile(r"\s+(?:в|во|на|из|для|от|к|ко|с|со|у|по|о|об|при|и|а|но|или|что|как|чтобы|это|без)$", re.I)


# «с 30» без «до ...» после обрезки: половина метрики
FROM_NUM_RE = re.compile(r"(?<![а-яё])с\s*[~≈]?\s*\d", re.I)
TO_RE = re.compile(r"(?<![а-яё])до\s*[~≈]?\s*\d", re.I)  # «до» только вместе со вторым числом


def _trim_tail(out):
    """Убирает с конца обрезанного куска знаки, повисший предлог и незакрытые скобки или кавычки"""
    for _ in range(4):
        prev = out
        out = out.rstrip(" ,;:-(«\"")
        # оборвалось внутри скобок или кавычек: режем перед ними, если останется достаточно
        for op, cl in (("(", ")"), ("«", "»")):
            i = out.rfind(op)
            if i >= MIN_FACT_CUT and out.find(cl, i) < 0:
                out = out[:i]
        out = TAIL_GLUE_RE.sub("", out.rstrip(" ,;:-(«\""))
        if out == prev:
            break
    return out


def _bad_cut(out, quote):
    """Позиция, к которой надо отступить, если обрезка рвёт число («4 | 210») или оставляет «с 30» без «до»;
    иначе -1"""
    if re.search(r"\d$", out) and re.match(r"[ \u00a0\u202f]\d", quote[len(out):]):
        return len(out)
    last = None
    for m in FROM_NUM_RE.finditer(out):
        last = m
    if last and not TO_RE.search(out, last.end()):
        return last.start()
    return -1


def shorten(quote, limit=None):
    """Длинную строку резюме обрезает до первых предложений, которые влезают в limit символов. Если первое
    предложение не влезает, режет по последней запятой (или границе слова) и убирает повисший предлог.
    Внутри числа и после «с X» без «до Y» не режет: отступает к предыдущей запятой или концу предложения,
    а если их нет, возвращает пустую строку (строку не брать).
    Результат всегда начало строки, то есть дословный кусок резюме"""
    limit = limit or MAX_FACT_LEN
    if len(quote) <= limit:
        return quote
    best = 0
    for m in SENT_END_RE.finditer(quote):
        if m.end() > limit:
            break
        best = m.end()
    if best >= MIN_FACT_CUT:
        return quote[:best]
    head = quote[:limit + 1]
    cut = max(head.rfind(", "), head.rfind("; "), head.rfind(": "))
    if cut < limit * 0.6:
        cut = head.rfind(" ")
    if cut <= 0:
        cut = limit
    out = _trim_tail(quote[:cut])
    while out:
        pos = _bad_cut(out, quote)
        if pos < 0:
            break
        cut = max(out.rfind(", ", 0, pos), out.rfind("; ", 0, pos))
        for m in SENT_END_RE.finditer(out):
            if m.end() <= pos:
                cut = max(cut, m.end())
        out = _trim_tail(out[:cut]) if cut > 0 else ""
    return out


def fact_problem(quote, allowed, nda):
    """Почему строку резюме нельзя ставить в письмо как факт, или пустая строка"""
    if len(quote) > MAX_FACT_LEN:
        return "строка длиннее %d символов" % MAX_FACT_LEN
    if allowed is not None:
        bad = [n for n in dict.fromkeys(numbers(quote)) if n not in allowed]
        if bad:
            return "цифры не из раздела «Цифры»: " + ", ".join(bad[:5])
    q = aitasks.norm(quote)
    for name in nda or ():
        n = aitasks.norm(name)
        if re.search(r"(?<![\w])" + re.escape(n) + r"(?![\w])", q):
            return "название из раздела «NDA»: " + name
    return ""


def pick_facts(resume_texts, skills, tech_re, limit=MAX_FACTS, allowed=None, nda=None, skipped=None):
    """Строки-пункты резюме, где встречаются совпавшие навыки: дословно (длинные обрезаны shorten()), без повторов.
    Сначала короткое резюме, внутри файла сначала строки с цифрами и с большим числом навыков.
    Следующий файл (длинное резюме) читается, только если из предыдущих набралось меньше limit фактов.
    allowed: белый список чисел (allowed_numbers), nda: названия (nda_names); не прошедшие фильтр
    строки и заметки не берутся, причины дописываются в skipped, если передан список.
    resume_texts: [(путь от корня, текст)]. Возвращает [{"line", "quote", "file", "skills"}]"""
    found = []
    seen = set()
    order = 0
    for rank, (rel, text) in enumerate(resume_texts):
        if len(found) >= limit:
            break
        for ln in (text or "").splitlines():
            m = BULLET_RE.match(ln)
            if not m:
                continue
            full = m.group(1).strip()
            key = aitasks.norm(full)
            if len(key) < 15 or key in seen or META_RE.match(full) or STACK_LINE_RE.match(full):
                continue
            quote = shorten(full)
            hits = [s for s in skills if tech_re.get(s) is not None and tech_re[s].search(quote or full)]
            if not hits:
                continue
            seen.add(key)
            why = note_problem(full) or (CUT_WHY if not quote else fact_problem(quote, allowed, nda))
            if why:
                if skipped is not None:
                    skipped.append({"quote": quote or full, "file": rel, "why": why})
                continue
            found.append({"quote": quote, "file": rel, "skills": hits, "digits": bool(re.search(r"\d", quote)),
                          "rank": rank, "order": order})
            order += 1
    found.sort(key=lambda f: (f["rank"], not f["digits"], -len(f["skills"]), f["order"]))
    out = []
    for f in found[:limit]:
        line, _ = aitasks.fix_style(f["quote"])
        line = line.strip()
        if line and line[-1] not in ".!?…":
            line += "."
        out.append({"line": line, "quote": f["quote"], "file": f["file"], "skills": f["skills"]})
    return out


def _split_items(text):
    """[(разделитель перед элементом, элемент)] по запятым и ; вне скобок"""
    out, sep, buf, depth = [], "", "", 0
    for ch in text:
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth = max(0, depth - 1)
        if ch in ",;" and not depth:
            out.append((sep, buf))
            sep, buf = ch, ""
        else:
            buf += ch
    out.append((sep, buf))
    return out


def _cut_not_stack(s):
    """Строка стека без навыков без опыта. Элемент (по запятым и ;) с маркером «изучаю», «не работал», «хочу»,
    «планирую», «пробел», «осваиваю», «(learning)» выкидывается целиком: «Go (изучаю)», «Kafka: не работал».
    Маркер в префиксе или в начале строки после префикса («Изучаю: Kafka, Go», «Стек: изучаю Kafka») относится
    ко всей строке: тогда пустая строка"""
    if not NOT_STACK_RE.search(s):
        return s
    m = STACK_PREFIX_RE.match(s)
    prefix = m.group(0) if m else ""
    body = s[len(prefix):]
    if NOT_STACK_RE.search(prefix) or NOT_STACK_RE.match(body.strip()):
        return ""
    kept = ""
    for sep, item in _split_items(body):
        mk = NOT_STACK_RE.search(item)
        if mk:
            # маркер вне скобок, за которым ещё что-то есть («изучаю: Kafka, Go», «Django. Изучаю Kafka»), открывает
            # перечень без опыта: дальше в строке опыта нет. «Go (изучаю)», «Kafka: не работал» выкидывают только себя
            in_parens = item.count("(", 0, mk.start()) > item.count(")", 0, mk.start())
            if not in_parens and item[mk.end():].strip(" .,;:()-«»\""):
                break
            continue
        if not item.strip():
            continue
        kept += sep + item if kept else item.lstrip()
    kept = kept.rstrip(" ,;:(-«\"")
    return prefix + kept if kept else ""


def _tags(text, item_len=40, item_words=5):
    """Короткие пункты через запятую («Python, Django, DRF.») или одиночный тег («Django REST Framework»)"""
    items = [i.strip(" .()«»\"*_`") for i in re.split(r"[,;]", text)]
    items = [i for i in items if i]
    return bool(items) and all(len(i) <= item_len and len(i.split()) <= item_words for i in items)


def _section_stack_line(s):
    """Строка внутри раздела стека: тег, перечень тегов или «Группа: a, b, c»"""
    m = GROUP_RE.match(s)
    if m and len(m.group(1).split()) <= 4 and _tags(m.group(2), 60, 8):
        return True
    return _tags(s)


def stack_lines(resume_texts):
    """Строки стека из резюме: [(путь, строка)]. «Стек: ...», «Навыки: ...» и строки-теги или «Группа: a, b»
    под заголовком «## Навыки» (в том числе «## 2. Ключевые навыки», «## 4. Стек по группам»).
    Раздел закрывает любой заголовок не про стек. Элементы с «изучаю», «пробелы», «хочу» и т.п. выкидываются
    (_cut_not_stack). rules.md сюда не передаём: там бывают пробелы, а не опыт"""
    out = []
    for rel, text in resume_texts:
        level = 0  # уровень заголовка раздела стека, 0: не в разделе
        for ln in (text or "").splitlines():
            s = ln.strip()
            if s.startswith("#"):
                # любой заголовок не про стек закрывает раздел, «### Изучаю», «### Пробелы», «### Gaps» всегда
                lvl = len(s) - len(s.lstrip("#"))
                level = lvl if STACK_HEAD_RE.match(s) and not GAP_HEAD_RE.search(s) else 0
                continue
            if not s or re.fullmatch(r"`{3,}.*|-{3,}|\*{3,}", s):
                continue
            b = BULLET_RE.match(s)
            body = _cut_not_stack(b.group(1).strip() if b else s)
            if not body:
                continue
            if STACK_LINE_RE.match(body) or (level and _section_stack_line(body)):
                out.append((rel, body))
    return out


def stack_skills(resume_texts, tech_re):
    """Навыки из строк стека резюме (для {совпало}). tech_re: {навык: regex}"""
    lines = " \n".join(ln for _, ln in stack_lines(resume_texts))
    return [s for s, rx in tech_re.items() if rx is not None and rx.search(lines)]


def stack_claims(matched, resume_texts, tech_re):
    """(навыки в порядке для письма, утверждения для .facts.json). Навыки из строк стека идут группами:
    каждая группа confirmed с цитатой своей строки стека; навыки только из строк-фактов в конце,
    отдельным утверждением unconfirmed. Текст каждого утверждения дословный кусок строки {совпало}"""
    lines = stack_lines(resume_texts)
    left, groups = list(matched), []
    while left:
        best, best_hits = None, []
        for rel, ln in lines:
            hits = [s for s in left if tech_re.get(s) is not None and tech_re[s].search(ln)]
            if len(hits) > len(best_hits):
                best, best_hits = (rel, ln), hits
        if not best:
            break
        groups.append((best[0], best[1], best_hits))
        left = [s for s in left if s not in best_hits]
    order = [s for g in groups for s in g[2]] + left
    claims = [{"text": ", ".join(hits), "status": "confirmed", "source": rel, "quote": ln} for rel, ln, hits in groups]
    if left:
        note = ("навыков нет в строке стека резюме, они взяты из строк-фактов письма" if lines else
                "в резюме нет строки стека («Навыки: ...» или раздел «## Навыки»): навыки взяты из строк-фактов")
        claims.append({"text": ", ".join(left), "status": "unconfirmed", "source": "", "quote": "", "note": note})
    return order, claims


LEAD_WORDS = r"(?:в|во|на|из|для|от|к|ко|с|со|у|по|о|об|при|и)"
DANGLING_RE = re.compile(r"\s+(?:в|во|на|из|для|от|к|с|у|по|компании)\s*(?=[.,;:!?]|$)", re.I)


def tidy(line):
    line = re.sub(r"«\s*»|\(\s*\)|\"\s*\"", "", line)
    for _ in range(3):
        line = DANGLING_RE.sub("", line)
        line = re.sub(r"\s+([,.;:!?])", r"\1", line)
        line = re.sub(r"([,;:])\s*([,.;:!?])", r"\2", line)
    line = re.sub(r"^[\s,;:]+", "", line)
    return re.sub(r"[ \t]{2,}", " ", line).rstrip()


def fill(template, values):
    """Подстановка плейсхолдеров. Строка, где все плейсхолдеры пустые, убирается вместе с подводкой «...:» над ней"""
    out = []
    for raw in (template or "").splitlines():
        names = PH_RE.findall(raw)
        if names and not any((values.get(n) or "").strip() for n in names):
            if out and out[-1].rstrip().endswith(":") and not PH_RE.search(out[-1]):
                out.pop()
            continue
        line = raw
        for name in set(names):
            if not (values.get(name) or "").strip():
                # пустое место уходит вместе с предлогом или «и» перед ним: «в {компания}», «и {роль}»
                line = re.sub(r"(?:\s+" + LEAD_WORDS + r"\s+|\s*)\{" + name + r"\}", "", line, flags=re.I)
        line = PH_RE.sub(lambda m: values.get(m.group(1)) or "", line)
        # строки фактов дословные: их не чистим, остальные строки с плейсхолдерами чистим от повисших знаков
        if names and "факты" not in names:
            line = tidy(line)
        out.append(line)
    text = "\n".join(out)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    return text + "\n"


def missing_hints(values, facts, skills_known, has_stack=True, skipped=None):
    hints = []
    who = [n for n in ("имя", "роль", "стаж") if not values.get(n)]
    if who:
        hints.append("В profile/rules.md, раздел «Кто я», нет: " + ", ".join(who) + " (пример: «Имя Фамилия, Python-разработчик, middle, около 3 лет коммерческой разработки.»).")
    if not values.get("контакты"):
        hints.append("В profile/rules.md, раздел «Контакты и подпись», нет контактов.")
    if not skills_known:
        hints.append("В профиле не нашлось навыков: допишите стек в profile/resume-short.md.")
    elif not has_stack:
        hints.append("В резюме нет строки стека («Навыки: Python, Django, ...» или раздел «## Навыки»): "
                     "навыки в письмо берутся только из строк-фактов. Допишите её в profile/resume-short.md.")
    elif not values.get("совпало"):
        hints.append("Навыки из вакансии не совпали со стеком в резюме: строка про стек убрана.")
    reasons = {s["why"].split(":")[0] for s in skipped or ()}
    whys = "; ".join(sorted(reasons))
    if not facts and skipped:
        # совет только по тем разделам, из-за которых строки реально отсеяны
        secs = [name for name in ("Цифры", "NDA") if any(name in r for r in reasons)]
        if secs:
            what = ("разделы " if len(secs) > 1 else "раздел ") + " и ".join("«%s»" % n for n in secs)
            tail = f"проверьте {what} в profile/rules.md или допишите достижения пунктами в profile/resume-short.md."
        else:
            tail = "допишите достижения пунктами в profile/resume-short.md."
        hints.append(f"Пункты резюме с навыками из вакансии есть, но все отсеяны фильтрами: пропущено строк {len(skipped)} "
                     f"({whys}). Факты не вставлены: {tail}")
    elif not facts:
        hints.append("В резюме нет строк-пунктов («- ...») с навыками из вакансии: факты не вставлены. Допишите достижения пунктами в profile/resume-short.md.")
    elif skipped:
        hints.append(f"Пропущено строк резюме: {len(skipped)} ({whys}).")
    if not values.get("компания"):
        hints.append("В вакансии не указана компания.")
    return hints


RESUME_FILES = ("profile/resume-short.md", "profile/resume-long.md")


def build(root, code_root, vacancy_file, match, skills_known, tech_re, me, create_template=True):
    """(текст письма, факты, подсказки, значения). Ничего не пишет, кроме шаблона при первом использовании.
    match: навыки вакансии, найденные в профиле; в {совпало} из них идут только те, что есть в строке
    стека резюме или в выбранных строках-фактах (сначала из строк стека).
    values["_claims"]: утверждения про {совпало} для write()"""
    root = pathlib.Path(root)
    template, _ = template_text(root, code_root, create_template)
    if not template.strip():
        raise ValueError("нет шаблона письма: создайте profile/letter-template.md в настройках")
    rules = read(root / "profile" / "rules.md")
    values = profile_data(rules, me)
    values.update(vacancy_data(read(root / vacancy_file)))
    resumes = [(rel, t) for rel, t in ((rel, read(root / rel)) for rel in RESUME_FILES) if t]
    skipped = []
    facts = pick_facts(resumes, match, tech_re, allowed=allowed_numbers(rules), nda=nda_names(rules), skipped=skipped)
    stack = set(stack_skills(resumes, tech_re))
    from_facts = {s for f in facts for s in f["skills"]}
    matched, stack_cl = stack_claims([s for s in match if s in stack or s in from_facts][:8], resumes, tech_re)
    values["совпало"] = ", ".join(matched)
    values["факты"] = "\n".join(f["line"] for f in facts)
    letter, _ = aitasks.fix_style(fill(template, values))
    claims = []
    if matched and values["совпало"] in letter:
        claims = [c for c in stack_cl if c["text"] in letter]
    values["_claims"] = claims
    hints = missing_hints(values, facts, skills_known, has_stack=bool(stack_lines(resumes)), skipped=skipped)
    return letter, facts, hints, values


def write(root, today, base, kind, letter, facts, hints, contacts, values=None):
    """Письмо в letters/<сегодня>/<источник>-<id>.txt (или -v2) и .facts.json с пометкой generator: template.
    values: четвёртое значение из build(), из него берётся утверждение про {совпало}"""
    root = pathlib.Path(root)

    class _Ctx:
        pass
    ctx = _Ctx()
    ctx.root, ctx.today = root, today
    path = aitasks.letter_name(ctx, base, kind)
    path.parent.mkdir(parents=True, exist_ok=True)
    for _ in range(20):
        try:
            with open(path, "x", encoding="utf-8") as fh:
                fh.write(letter.rstrip() + "\n")
            break
        except FileExistsError:
            path = aitasks.letter_name(ctx, base, kind)
    corpus = aitasks.profile_corpus(root)  # без шаблона письма: заготовки шаблона фактами не считаются
    rules = read(root / "profile" / "rules.md")
    allowed, nda = allowed_numbers(rules), nda_names(rules)
    claims = []
    for c in (values or {}).get("_claims") or []:
        c = dict(c)
        if c.get("status") == "confirmed":
            where = aitasks.find_quote(corpus, c.get("quote", ""))
            if where:
                c["source"] = where
            else:
                c.update(status="unconfirmed", source="", note="цитата не найдена в резюме")
        claims.append(c)
    for f in facts:
        item = {"text": f["line"].rstrip(".!?…"), "status": "confirmed", "source": "", "quote": f["quote"]}
        where = aitasks.find_quote(corpus, f["quote"])
        why = fact_problem(f["quote"], allowed, nda)
        if not where:
            item.update(status="unconfirmed", note="цитата не найдена в резюме")
        elif why:
            item.update(status="unconfirmed", source=where, note=why)
        else:
            item["source"] = where
        claims.append(item)
    data = {"checked": today, "by": "шаблон без ИИ", "generator": "template", "claims": claims,
            "style": aitasks.style_issues(letter, contacts), "hints": hints}
    aitasks.write_atomic(path.with_name(path.stem + ".facts.json"), json.dumps(data, ensure_ascii=False, indent=1) + "\n")
    return path.relative_to(root).as_posix(), data
