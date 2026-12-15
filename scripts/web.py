"""Локальная веб-морда для просмотра вакансий, заказов, оценок, писем и откликов.

Запуск: python3 scripts/web.py  (откроет http://127.0.0.1:8777 или следующий свободный порт)
Читает inbox/, digest/, letters/, tracker.csv. Пишет только tracker.csv
(статусы откликов, заметки) и state/ui.json (просмотрено/скрыто). Никуда не откликается.

Вкладка «Отклики» собирает в один список строки tracker.csv и все письма из letters/<дата>/:
на что письмо готово, но отклика нет, на что откликнулся, где ответили, где отказ.
"""
import argparse
import csv
import datetime as dt
import json
import pathlib
import re
import threading
import urllib.parse
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = pathlib.Path(__file__).resolve().parent.parent
INBOX, DIGEST, LETTERS = ROOT / "inbox", ROOT / "digest", ROOT / "letters"
TRACKER, UI_STATE = ROOT / "tracker.csv", ROOT / "state" / "ui.json"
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


def read_json(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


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


# ---------- оценки ----------

def parse_scores(date, url_to_file):
    """Балл, вердикт, причина, разбор и TOP из digest/<дата>-scores.json или .md"""
    scores, analysis, top = {}, {}, set()
    data = read_json(DIGEST / f"{date}-scores.json", None)
    if isinstance(data, list):
        for row in data:
            if row.get("file"):
                scores[row["file"]] = row
    md_path = DIGEST / f"{date}-scores.md"
    md = md_path.read_text(encoding="utf-8") if md_path.exists() else ""
    if not data and md:
        for line in md.splitlines():
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            if len(cells) < 4 or not re.fullmatch(r"\d+(?:[.,]\d+)?", cells[0]):
                continue
            row = {"score": float(cells[0].replace(",", ".")), "verdict": cells[1], "why": cells[-1]}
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


# ---------- письма ----------

def letters_index():
    out = {}
    if LETTERS.exists():
        for path in sorted(LETTERS.glob("*/*.txt")):
            if not DAY_RE.fullmatch(path.parent.name):
                continue
            out.setdefault(path.stem, []).append(str(path.relative_to(ROOT)))
    return out


def letters_for(item, index):
    base = f"{item['source']}-{item['id']}"
    found = []
    for stem, paths in index.items():
        s = stem[len("zakaz-"):] if stem.startswith("zakaz-") else stem
        if s == base or s.startswith(base + "-"):
            found += paths
    return found


def is_aux(rel):
    """Анкеты и ответы на вопросы: показываем после основного письма"""
    stem = pathlib.Path(rel).stem
    return stem.startswith("anketa-") or stem.endswith("-answers")


def order_letters(paths):
    # свежие сверху, анкеты и ответы после писем
    return sorted(sorted(set(paths), reverse=True), key=is_aux)


def letter_info(rel):
    """Что за отклик, по первым строкам письма: описание, название, ссылка, источник"""
    try:
        text = (ROOT / rel).read_text(encoding="utf-8")
    except OSError:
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
    stem = pathlib.Path(rel).stem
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


def read_letters(paths):
    out, base = [], LETTERS.resolve()
    for rel in paths:
        path = (ROOT / rel).resolve()
        if base not in path.parents or path.suffix != ".txt" or not path.exists():
            continue
        out.append({"name": path.name, "path": str(path), "text": path.read_text(encoding="utf-8")})
    return out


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


def row_letters(row, col):
    return set(PATH_RE.findall(cell(row, col, "письмо") + " " + cell(row, col, "заметки")))


def row_key(row, col):
    return cell(row, col, "компания") + "|" + cell(row, col, "роль")


def find_row(header, rows, url="", letters=(), rowkey=""):
    """Строка трекера по ссылке, по пути к письму или по «компания|роль»"""
    col = {name: i for i, name in enumerate(header)}
    url, letters = (url or "").strip(), set(letters or ())
    if url:
        for row in rows:
            if cell(row, col, "ссылка") == url:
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
    letters = [p for p in payload.get("letters") or [] if isinstance(p, str) and PATH_RE.fullmatch(p)]
    if not url and not letters and not payload.get("rowkey"):
        raise ValueError("нужна ссылка, письмо или строка трекера")
    with LOCK:
        header, rows = read_tracker()
        header = header or HEADER[:]
        for name in HEADER:
            if name not in header:
                header.append(name)
        col = {name: i for i, name in enumerate(header)}
        row = find_row(header, rows, url, letters, payload.get("rowkey", ""))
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
        with TRACKER.open("w", encoding="utf-8", newline="") as fh:
            csv.writer(fh).writerows([header] + rows)
        return dict(zip(header, row))


def set_ui(payload):
    file = payload.get("file", "")
    if not file.startswith("inbox/"):
        raise ValueError("bad file")
    with LOCK:
        state = read_json(UI_STATE, {})
        entry = state.setdefault(file, {})
        for key in ("seen", "hidden", "starred"):
            if key in payload:
                entry[key] = bool(payload[key])
        UI_STATE.parent.mkdir(exist_ok=True)
        UI_STATE.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
        return entry


# ---------- отклики: трекер + письма ----------

def inbox_map():
    by_base, by_url = {}, {}
    for day_dir in sorted(p for p in INBOX.glob("*") if p.is_dir()):
        for item in read_json(day_dir / "index.json", []):
            base = f"{item.get('source')}-{item.get('id')}"
            by_base[base] = {**item, "date": day_dir.name, "kind": kind_of(item)}
            if item.get("url"):
                by_url[item["url"].strip()] = base
    return by_base, by_url


def letter_groups(by_base):
    """Письма, сгруппированные по отклику: hh-123.txt и hh-123-short.txt, x.txt и x-v2.txt, anketa-x.txt"""
    groups, path_base = {}, {}
    if not LETTERS.exists():
        return groups, path_base
    for path in sorted(LETTERS.glob("*/*.txt")):
        if not DAY_RE.fullmatch(path.parent.name):
            continue
        rel, stem = str(path.relative_to(ROOT)), path.stem
        parts = (stem[len("zakaz-"):] if stem.startswith("zakaz-") else stem).split("-")
        base = next(("inbox:" + "-".join(parts[:i]) for i in range(2, len(parts) + 1)
                     if "-".join(parts[:i]) in by_base), None)
        base = base or SUFFIX_RE.sub("", stem) or stem
        groups.setdefault(base, []).append(rel)
        path_base[rel] = base
    for base in [b for b in groups if b.startswith("anketa-")]:
        core = base[len("anketa-"):]
        target = next((b for b in groups if not b.startswith(("anketa-", "inbox:")) and b.startswith(core)), None)
        if target:
            for rel in groups.pop(base):
                groups[target].append(rel)
                path_base[rel] = target
    return groups, path_base


def applications():
    header, rows = read_tracker()
    col = {name: i for i, name in enumerate(header)}
    by_base, by_url = inbox_map()
    groups, path_base = letter_groups(by_base)
    used, apps = set(), []

    def entry(**kw):
        letters = order_letters(kw.pop("letters"))
        info = letter_info(letters[0]) if letters else {}
        inbox = kw.pop("inbox") or {}
        return {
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
            **{k: kw.get(k, "") for k in ("status", "remind", "answer", "notes", "rowkey")},
            "in_tracker": bool(kw.get("in_tracker")),
        }

    for row in rows:
        if not any(c.strip() for c in row):
            continue
        url = cell(row, col, "ссылка")
        bases, extra = set(), []
        if url in by_url:
            bases.add("inbox:" + by_url[url])
        for rel in row_letters(row, col):
            if rel in path_base:
                bases.add(path_base[rel])
            elif (ROOT / rel).exists():
                extra.append(rel)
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

def kind_of(item):
    if item.get("kind"):
        return item["kind"]
    path = ROOT / item.get("file", "")
    try:
        head = path.read_text(encoding="utf-8")[:600]
    except OSError:
        return "вакансия"
    m = re.search(r"^- Тип: (.+)$", head, re.M)
    return m.group(1).strip() if m else "вакансия"


def all_items():
    header, rows = read_tracker()
    col = {name: i for i, name in enumerate(header)}
    applied_companies = {norm_company(cell(r, col, "компания")) for r in rows
                         if cell(r, col, "статус") not in NOT_APPLIED} - {""}
    ui = read_json(UI_STATE, {})
    letters = letters_index()
    items = []
    for day_dir in sorted((p for p in INBOX.glob("*") if p.is_dir()), reverse=True):
        index = read_json(day_dir / "index.json", [])
        url_to_file = {i.get("url"): i.get("file") for i in index}
        scores, analysis, top = parse_scores(day_dir.name, url_to_file)
        for item in index:
            file = item.get("file", "")
            sc = scores.get(file, {})
            item_letters = letters_for(item, letters)
            row = find_row(header, rows, item.get("url"), item_letters)
            st = dict(zip(header, row)) if row else {}
            status = st.get("статус", "")
            items.append({
                **{k: item.get(k, "") for k in ("source", "id", "title", "company", "salary", "city",
                                                 "formats", "experience", "published", "url", "file")},
                "date": day_dir.name,
                "kind": kind_of(item),
                "score": sc.get("score"),
                "verdict": sc.get("verdict", ""),
                "why": sc.get("why", ""),
                "top": file in top,
                "has_analysis": file in analysis,
                "letters": item_letters,
                "status": status,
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
    item = next((i for i in index if i.get("file") == file), {"source": "", "id": ""})
    _, analysis, _ = parse_scores(date, {i.get("url"): i.get("file") for i in index})
    paths = letters_for(item, letters_index()) if item.get("id") else []
    return {
        "text": path.read_text(encoding="utf-8"),
        "analysis": analysis.get(file, ""),
        "letters": read_letters(order_letters(paths)),
        "path": str(path),
    }


# ---------- HTTP ----------

class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send(self, code, body, ctype="application/json; charset=utf-8"):
        data = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        url = urllib.parse.urlparse(self.path)
        qs = urllib.parse.parse_qs(url.query)
        try:
            if url.path == "/":
                self.send(200, PAGE.encode(), "text/html; charset=utf-8")
            elif url.path == "/api/items":
                self.send(200, {"items": all_items(), "statuses": STATUSES})
            elif url.path == "/api/apps":
                self.send(200, {"apps": applications(), "statuses": STATUSES})
            elif url.path == "/api/item":
                self.send(200, item_detail(qs.get("file", [""])[0]))
            elif url.path == "/api/letters":
                self.send(200, {"letters": read_letters(qs.get("p", []))})
            else:
                self.send(404, {"error": "not found"})
        except Exception as exc:
            self.send(400, {"error": str(exc)})

    def do_POST(self):
        # защита от чужих страниц в браузере: принимаем только запросы с нашей же страницы
        origin = self.headers.get("Origin", "")
        host = self.headers.get("Host", "")
        if origin and urllib.parse.urlparse(origin).netloc != host:
            return self.send(403, {"error": "forbidden"})
        try:
            payload = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
            if self.path == "/api/status":
                self.send(200, update_app(payload))
            elif self.path == "/api/ui":
                self.send(200, set_ui(payload))
            else:
                self.send(404, {"error": "not found"})
        except Exception as exc:
            self.send(400, {"error": str(exc)})


PAGE = r"""<!doctype html>
<html lang="ru"><head><meta charset="utf-8"><title>Поиск работы</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
:root{--bg:#f6f7f9;--card:#fff;--line:#e3e6ea;--text:#1d2329;--muted:#6b7480;--acc:#2f6fed;
--good:#1f9d55;--mid:#c98a00;--bad:#9aa3ad;--sus:#d64545}
@media (prefers-color-scheme:dark){:root{--bg:#15181c;--card:#1d2126;--line:#2c3239;--text:#e6e9ed;--muted:#8b95a1;--acc:#5b8dff;--bad:#5d6670}}
*{box-sizing:border-box}html,body{height:100%}
body{margin:0;font:14px/1.45 -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;background:var(--bg);color:var(--text);display:flex;flex-direction:column}
header{display:flex;gap:8px;flex-wrap:wrap;align-items:center;padding:10px 14px;border-bottom:1px solid var(--line);background:var(--card);position:sticky;top:0;z-index:2}
header h1{font-size:16px;margin:0 6px 0 0}
.fset{display:contents}body.m-apps .f-vac,body.m-vac .f-apps{display:none}
input,select,button,textarea{font:inherit;color:inherit;background:var(--bg);border:1px solid var(--line);border-radius:6px;padding:5px 8px}
button{cursor:pointer}button:hover{border-color:var(--acc)}
textarea{width:100%;resize:vertical}
label.chk{display:flex;gap:4px;align-items:center;color:var(--muted)}
#stats{margin-left:auto;color:var(--muted)}
.mode{display:flex;border:1px solid var(--line);border-radius:8px;overflow:hidden;margin-right:6px}
.mode button{border:0;border-radius:0;padding:6px 14px;background:transparent}.mode button.on{background:var(--acc);color:#fff}
main{flex:1;min-height:0;display:grid;grid-template-columns:minmax(360px,40%) 1fr}
#list{overflow:auto;border-right:1px solid var(--line)}
.it{padding:9px 12px;border-bottom:1px solid var(--line);cursor:pointer;display:grid;grid-template-columns:40px 1fr;gap:10px}
.it.ap{grid-template-columns:104px 1fr auto;align-items:start}
.it:hover{background:var(--card)}.it.sel{background:var(--card);box-shadow:inset 3px 0 var(--acc)}
.it.unseen .t{font-weight:600}.it.ap .t{font-weight:600}
.sc{width:36px;height:36px;border-radius:8px;display:grid;place-items:center;font-weight:700;color:#fff;background:var(--bad)}
.sc.g{background:var(--good)}.sc.m{background:var(--mid)}.sc.s{background:var(--sus)}.sc.n{background:transparent;color:var(--muted);border:1px dashed var(--line)}
.pill{font-size:12px;font-weight:600;padding:3px 6px;border-radius:6px;text-align:center;color:#fff;background:var(--bad);line-height:1.25}
.p-todo{background:var(--mid)}.p-wait{background:var(--acc)}.p-remind{background:var(--sus)}.p-active{background:var(--good)}.p-closed{background:var(--bad)}
.pill small{display:block;font-weight:400;opacity:.9}
.sec{position:sticky;top:0;z-index:1;padding:7px 12px;font-size:12px;font-weight:700;text-transform:uppercase;letter-spacing:.03em;color:var(--muted);background:var(--bg);border-bottom:1px solid var(--line)}
.qa{display:flex;flex-direction:column;gap:4px}.qa button{font-size:12px;padding:3px 8px;white-space:nowrap}
.qa button.ok{border-color:var(--good);color:var(--good)}
.t{margin:0 0 2px}.meta{color:var(--muted);font-size:12.5px}
.one{white-space:nowrap;overflow:hidden;text-overflow:ellipsis;max-width:100%}
.chips{display:flex;gap:4px;flex-wrap:wrap;margin-top:4px}
.chip{font-size:11.5px;padding:1px 7px;border-radius:10px;background:var(--bg);border:1px solid var(--line);color:var(--muted)}
.chip.top{color:var(--good);border-color:var(--good)}.chip.st{color:var(--acc);border-color:var(--acc)}.chip.order{color:#a855f7;border-color:#a855f7}
.chip.rem{color:var(--sus);border-color:var(--sus)}.chip.done{color:#fff;background:var(--good);border-color:var(--good)}.chip.todo{color:var(--mid);border-color:var(--mid)}
#detail{overflow:auto;padding:16px 22px}
#detail h2{margin:0 0 6px;font-size:20px}
.bar{display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin:10px 0 14px}
.box{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:12px 14px;margin:0 0 14px}
.box h3{margin:0 0 8px;font-size:14px;display:flex;justify-content:space-between;align-items:center;gap:8px}
details.box summary{cursor:pointer;font-weight:600}
.seg{display:flex;gap:6px;flex-wrap:wrap}.seg button.on{background:var(--acc);border-color:var(--acc);color:#fff}
pre{white-space:pre-wrap;word-wrap:break-word;margin:0;font:inherit}
.empty{color:var(--muted);padding:40px;text-align:center}
a{color:var(--acc)}.muted{color:var(--muted)}
.tabs{display:flex;gap:6px;margin-bottom:8px;flex-wrap:wrap}.tabs button.on{border-color:var(--acc);color:var(--acc)}
</style></head><body class="m-apps">
<header>
 <h1>Поиск работы</h1>
 <div class="mode"><button data-m="apps">Отклики</button><button data-m="vac">Вакансии</button></div>
 <span class="fset f-apps">
  <input id="aq" placeholder="Поиск: компания, роль, заметка" size="26">
  <select id="agroup"><option value="">все</option><option value="todo">не откликался</option><option value="applied">откликнулся (все)</option>
   <option value="wait">ждут ответа</option><option value="active">в работе</option><option value="closed">закрыто</option></select>
  <select id="akind"><option value="вакансия">только вакансии</option><option value="">вакансии и заказы</option><option value="заказ">только заказы</option></select>
 </span>
 <span class="fset f-vac">
  <input id="q" placeholder="Поиск: роль, компания, стек" size="22">
  <select id="date"></select>
  <select id="kind"><option value="вакансия">только вакансии</option><option value="">вакансии и заказы</option><option value="заказ">только заказы</option></select>
  <select id="verdict"><option value="good">откликаться / брать / можно</option><option value="">все вердикты</option>
   <option value="top">только топ</option><option value="none">без оценки</option><option value="bad">мимо и подозрительно</option></select>
  <select id="source"><option value="">все источники</option></select>
  <select id="status"><option value="">любой статус</option></select>
  <select id="sort"><option value="score">по баллу</option><option value="date">по дате</option></select>
  <label class="chk"><input type="checkbox" id="showHidden">скрытые</label>
 </span>
 <span id="stats"></span>
</header>
<main><div id="list"></div><div id="detail"><div class="empty">Выбери слева</div></div></main>
<script>
let ITEMS=[],APPS=[],STATUSES=[],CUR=null,CURA=null,MODE=localStorage.mode||"apps";
const $=id=>document.getElementById(id);
const esc=s=>String(s??"").replace(/[&<>"]/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
const today=()=>new Date().toLocaleDateString("sv-SE");
const vclass=v=>{v=(v||"").toLowerCase();if(/подозр/.test(v))return"s";if(/откликаться|брать/.test(v))return"g";if(/можно/.test(v))return"m";return"b"};
const isBad=v=>/мимо|подозр/i.test(v||"");
async function api(path,body){const r=await fetch(path,body?{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)}:{});const j=await r.json();if(!r.ok)throw new Error(j.error);return j}

/* ---------- общие куски ---------- */
// группа отклика по статусу
function grp(a){const s=(a.status||"").toLowerCase().trim();
 if(!s||s==="к отклику"||s==="письмо готово")return"todo";
 if(/отказ|не интересно/.test(s))return"closed";
 if(s==="откликнулся")return a.remind&&a.remind<=today()?"remind":"wait";
 return"active"}
const APPLIED_G=["remind","wait","active"];
const isApplied=a=>APPLIED_G.includes(grp(a))||/отказ/.test(a.status||"");
const SEG=[["к отклику","Не откликался"],["откликнулся","Откликнулся"],["ответили","Ответили"],["тестовое","Тестовое"],["интервью","Интервью"],["оффер","Оффер"],["отказ","Отказ"],["не интересно","Не буду"]];
function segOf(s){s=(s||"").toLowerCase().trim();if(!s||s==="письмо готово")return"к отклику";const hit=SEG.find(([k])=>s===k||s.startsWith(k));return hit?hit[0]:""}
function lettersBox(letters){
 if(!letters.length)return"";
 return `<div class="box"><h3>Письма<span class="tabs">${letters.map((l,k)=>`<button data-k="${k}" class="lt ${k?"":"on"}">${esc(l.name)}</button>`).join("")}</span></h3>
 <pre id="ltext">${esc(letters[0].text)}</pre><div class="bar"><button id="copy">Скопировать</button><span class="muted" id="lpath">${esc(letters[0].path)}</span></div></div>`}
function bindLetters(letters){
 if(!letters.length)return;let k=0;
 for(const b of document.querySelectorAll(".lt"))b.onclick=()=>{k=+b.dataset.k;$("ltext").textContent=letters[k].text;$("lpath").textContent=letters[k].path;
  document.querySelectorAll(".lt").forEach(x=>x.classList.toggle("on",x===b))};
 $("copy").onclick=async()=>{await navigator.clipboard.writeText(letters[k].text);$("copy").textContent="Скопировано";setTimeout(()=>$("copy").textContent="Скопировать",1500)};
}

/* ---------- режимы ---------- */
async function setMode(m){MODE=m;localStorage.mode=m;document.body.className="m-"+m;
 document.querySelectorAll(".mode button").forEach(b=>b.classList.toggle("on",b.dataset.m===m));
 $("detail").innerHTML='<div class="empty">Выбери слева</div>';CUR=CURA=null;
 if(m==="apps")await loadApps();else await loadVac()}
function render(){MODE==="apps"?renderApps():renderVac()}

/* ---------- отклики ---------- */
const GROUPS=[["remind","Напомнить: отклик без ответа 5 рабочих дней"],["active","В работе: ответили, тестовое, интервью"],["todo","Не откликался: письмо готово"],
 ["wait","Откликнулся, ждём ответа"],["closed","Закрыто: отказ, не буду"]];
async function loadApps(){const d=await api("/api/apps");APPS=d.apps;STATUSES=d.statuses;renderApps();
 const h=decodeURIComponent(location.hash.slice(1));if(h&&!CURA&&APPS.some(a=>a.id===h))openApp(h)}
function appsFiltered(){
 const q=$("aq").value.toLowerCase().trim(),g=$("agroup").value,k=$("akind").value;
 return APPS.filter(a=>{
  if(k&&a.kind!==k)return false;
  if(g==="applied"?!isApplied(a):g==="wait"?!["wait","remind"].includes(grp(a)):g&&grp(a)!==g)return false;
  if(q&&!`${a.title} ${a.company} ${a.summary} ${a.notes} ${a.source} ${a.status}`.toLowerCase().includes(q))return false;
  return true})}
function pill(a){const g=grp(a),s=a.status||"";
 if(g==="todo")return`<div class="pill p-todo">не откликался<small>письмо ${esc((a.date||"").slice(5))}</small></div>`;
 if(g==="wait")return`<div class="pill p-wait">откликнулся<small>${esc((a.date||"").slice(5))}</small></div>`;
 if(g==="remind")return`<div class="pill p-remind">напомнить<small>отклик ${esc((a.date||"").slice(5))}</small></div>`;
 return`<div class="pill p-${g}">${esc(s.split(/[:;,(]/)[0].trim())}${a.answer?`<small>${esc(a.answer.slice(5))}</small>`:""}</div>`}
let ORDER=[];
function renderApps(){
 const k=$("akind").value,base=APPS.filter(a=>!k||a.kind===k),cnt=g=>base.filter(a=>grp(a)===g).length;
 $("stats").textContent=`откликнулся: ${base.filter(isApplied).length} · ждут ответа: ${cnt("wait")+cnt("remind")} · в работе: ${cnt("active")} · не откликался: ${cnt("todo")}`;
 const r=appsFiltered(),byDate=(a,b)=>(b.date||"").localeCompare(a.date||"");
 let html="";ORDER=[];
 for(const [g,title] of GROUPS){
  const xs=r.filter(a=>grp(a)===g).sort(byDate);if(!xs.length)continue;ORDER.push(...xs);
  html+=`<div class="sec">${title} · ${xs.length}</div>`+xs.map(a=>`<div class="it ap ${CURA===a.id?"sel":""}" data-id="${esc(a.id)}">${pill(a)}<div style="min-width:0">
   <div class="t">${esc(a.title||"без названия")}</div>
   <div class="meta">${[a.company,a.salary,a.formats,a.source].filter(Boolean).map(esc).join(" · ")}</div>
   ${a.summary&&!a.company&&!a.summary.includes((a.title||"").replace("…",""))?`<div class="meta one">${esc(a.summary)}</div>`:""}
   ${a.notes?`<div class="meta one">заметка: ${esc(a.notes)}</div>`:""}
   <div class="chips">${a.kind==="заказ"?'<span class="chip order">заказ</span>':""}${a.letters.length?`<span class="chip">✉ ${a.letters.length>1?a.letters.length+" файла":"письмо"}</span>`:'<span class="chip">без письма</span>'}${a.url?"":'<span class="chip">нет ссылки</span>'}</div></div>
   ${g==="todo"?`<div class="qa"><button class="ok" data-act="откликнулся">✓ Откликнулся</button><button data-act="не интересно">Не буду</button></div>`:""}</div>`).join("")}
 $("list").innerHTML=html||'<div class="empty">Ничего не найдено. Ослабь фильтры.</div>';
 for(const el of document.querySelectorAll(".it.ap")){
  el.onclick=()=>openApp(el.dataset.id);
  for(const b of el.querySelectorAll("[data-act]"))b.onclick=e=>{e.stopPropagation();setApp(APPS.find(x=>x.id===el.dataset.id),{status:b.dataset.act})}}
}
async function setApp(a,body){
 try{await api("/api/status",{url:a.url,letters:a.letters,rowkey:a.rowkey,title:a.title,company:a.company,source:a.source,date:a.date,...body})}
 catch(err){alert(err.message);return}
 await loadApps();if(CURA)openApp(CURA,true)}
async function openApp(id,keepScroll){
 CURA=id;const a=APPS.find(x=>x.id===id);if(!a){$("detail").innerHTML='<div class="empty">Выбери слева</div>';return}
 renderApps();
 const [d,vac]=await Promise.all([api("/api/letters?"+a.letters.map(p=>"p="+encodeURIComponent(p)).join("&")),
  a.file?api("/api/item?file="+encodeURIComponent(a.file)).catch(()=>null):null]);
 if(CURA!==id)return;
 const g=grp(a),cur=segOf(a.status),scroll=$("detail").scrollTop;
 const info=g==="todo"?`Письмо готово ${esc(a.date)}, отклика пока нет.`:
  [a.status&&!cur?`Статус: ${esc(a.status)}`:"",isApplied(a)||g==="closed"?`Дата в трекере: ${esc(a.date)}`:"",a.remind?`напомнить ${esc(a.remind)}`:"",a.answer?`ответ ${esc(a.answer)}`:""].filter(Boolean).join(" · ");
 $("detail").innerHTML=`<h2>${esc(a.title||"без названия")}</h2>
  <div class="meta">${[a.company,a.salary,a.formats,a.source,a.kind].filter(Boolean).map(esc).join(" · ")}</div>
  <div class="bar">${a.url?`<a href="${esc(a.url)}" target="_blank" rel="noopener"><button>Открыть вакансию ↗</button></a>`:'<span class="muted">ссылки нет</span>'}
   ${a.in_tracker?'<span class="chip st">в tracker.csv</span>':'<span class="chip">в трекере пока нет, появится после смены статуса</span>'}</div>
  <div class="box"><h3>Статус</h3><div class="seg">${SEG.map(([s,l])=>`<button data-s="${s}" class="${cur===s?"on":""}">${l}</button>`).join("")}</div>
   ${info?`<div class="muted" style="margin-top:8px">${info}</div>`:""}</div>
  <div class="box"><h3>Заметка</h3><textarea id="notes" rows="2" placeholder="рекрутер, куда отправил, что спросить">${esc(a.notes)}</textarea>
   <div class="bar" style="margin-bottom:0"><button id="savenotes">Сохранить</button><span class="muted" id="nsaved"></span></div></div>
  ${a.summary?`<div class="box"><h3>Кратко</h3><pre>${esc(a.summary)}</pre></div>`:""}
  ${lettersBox(d.letters)}
  ${vac?`<details class="box"><summary>Текст вакансии</summary><pre style="margin-top:8px">${esc(vac.text)}</pre></details>`:""}`;
 for(const b of document.querySelectorAll(".seg button"))b.onclick=()=>setApp(a,{status:b.dataset.s});
 $("savenotes").onclick=async()=>{await setApp(a,{notes:$("notes").value});};
 bindLetters(d.letters);
 $("detail").scrollTop=keepScroll?scroll:0;
}

/* ---------- вакансии ---------- */
async function loadVac(){
 const d=await api("/api/items");ITEMS=d.items;STATUSES=d.statuses;
 const dates=[...new Set(ITEMS.map(i=>i.date))];
 $("date").innerHTML='<option value="">все даты</option>'+dates.map(x=>`<option>${x}</option>`).join("");
 $("date").value=localStorage.f_date!==undefined&&(localStorage.f_date===""||dates.includes(localStorage.f_date))?localStorage.f_date:(dates[0]||"");
 const srcs=[...new Set(ITEMS.map(i=>i.source.startsWith("tg-")?"telegram":i.source))].sort();
 $("source").innerHTML='<option value="">все источники</option>'+srcs.map(x=>`<option>${x}</option>`).join("");
 $("status").innerHTML='<option value="">любой статус</option><option value="none">без статуса</option><option value="applied">откликнулся</option><option value="notapplied">не откликался</option>'+STATUSES.map(x=>`<option>${x}</option>`).join("");
 restore();renderVac();
}
const FKEYS=["q","date","kind","verdict","source","status","sort"];
function save(){for(const k of FKEYS)localStorage["f_"+k]=$(k).value;localStorage.f_hidden=$("showHidden").checked;localStorage.a_q=$("aq").value;localStorage.a_group=$("agroup").value;localStorage.a_kind=$("akind").value}
function restore(){for(const k of FKEYS)if(k!=="date"&&localStorage["f_"+k]!==undefined)$(k).value=localStorage["f_"+k];$("showHidden").checked=localStorage.f_hidden==="true";
 // по умолчанию лента показывает вакансии, заказы включаются фильтром «тип»
 if(!localStorage.kind_v2){$("kind").value="вакансия";localStorage.f_kind="вакансия";localStorage.kind_v2="1"}}
function vacApplied(i){return i.status&&!["к отклику","письмо готово","не интересно"].includes(i.status)}
function filtered(){
 const q=$("q").value.toLowerCase().trim(),date=$("date").value,kind=$("kind").value,ver=$("verdict").value,src=$("source").value,st=$("status").value;
 let r=ITEMS.filter(i=>{
  if(date&&i.date!==date)return false;
  if(kind&&i.kind!==kind)return false;
  if(src&&(i.source.startsWith("tg-")?"telegram":i.source)!==src)return false;
  if(st==="none"){if(i.status)return false}else if(st==="applied"){if(!vacApplied(i))return false}else if(st==="notapplied"){if(vacApplied(i))return false}else if(st&&i.status!==st)return false;
  if(i.hidden&&!$("showHidden").checked)return false;
  if(ver==="good"&&(isBad(i.verdict)))return false;
  if(ver==="top"&&!i.top)return false;
  if(ver==="none"&&i.score!=null)return false;
  if(ver==="bad"&&!isBad(i.verdict))return false;
  if(q&&!`${i.title} ${i.company} ${i.why} ${i.city} ${i.formats} ${i.salary}`.toLowerCase().includes(q))return false;
  return true});
 const byDate=(a,b)=>(b.date+b.published).localeCompare(a.date+a.published);
 r.sort($("sort").value==="date"?byDate:(a,b)=>(b.starred-a.starred)||((b.score??-1)-(a.score??-1))||byDate(a,b));
 return r}
function renderVac(){
 const r=filtered();
 const total=ITEMS.filter(i=>(!$("date").value||i.date===$("date").value)&&(!$("kind").value||i.kind===$("kind").value));
 $("stats").textContent=`показано ${r.length} из ${total.length} · непросмотренных ${total.filter(i=>!i.seen).length}`;
 $("list").innerHTML=r.length?r.map(i=>{
  const sc=i.score==null?'<div class="sc n">?</div>':`<div class="sc ${vclass(i.verdict)}">${Math.round(i.score)}</div>`;
  const applied=vacApplied(i);
  const chips=[i.kind==="заказ"?'<span class="chip order">заказ</span>':"",i.top?'<span class="chip top">топ</span>':"",i.starred?'<span class="chip top">★</span>':"",
   applied?`<span class="chip done">✓ ${esc(i.status)}${i.applied_date?" "+esc(i.applied_date.slice(5)):""}</span>`:i.status?`<span class="chip st">${esc(i.status)}</span>`:"",
   i.remind&&i.remind<=today()&&i.status==="откликнулся"?`<span class="chip rem">напомнить ${esc(i.remind)}</span>`:"",
   i.letters.length&&!applied?'<span class="chip todo">✉ письмо есть, не откликался</span>':"",
   i.company_applied?'<span class="chip rem">в эту компанию уже откликался</span>':"",
   `<span class="chip">${esc(i.source)}</span>`].join("");
  return `<div class="it ${i.seen?"":"unseen"} ${CUR===i.file?"sel":""}" data-f="${esc(i.file)}">${sc}<div>
   <div class="t">${esc(i.title)}</div>
   <div class="meta">${esc(i.company||"компания не указана")} · ${esc(i.salary||"")}${i.formats?" · "+esc(i.formats):""}${i.city?" · "+esc(i.city):""}</div>
   ${i.why?`<div class="meta">${esc(i.why)}</div>`:""}<div class="chips">${chips}</div></div></div>`}).join(""):'<div class="empty">Ничего не найдено. Ослабь фильтры.</div>';
 for(const el of document.querySelectorAll(".it[data-f]"))el.onclick=()=>open(el.dataset.f);
}
async function open(file){
 CUR=file;const i=ITEMS.find(x=>x.file===file);
 if(!i.seen){i.seen=true;api("/api/ui",{file,seen:true})}
 renderVac();
 const d=await api("/api/item?file="+encodeURIComponent(file));
 if(CUR!==file)return;
 const statusSel=`<select id="st"><option value="">статус: нет</option>${STATUSES.map(s=>`<option ${s===i.status?"selected":""}>${s}</option>`).join("")}${i.status&&!STATUSES.includes(i.status)?`<option selected>${esc(i.status)}</option>`:""}</select>`;
 $("detail").innerHTML=`<h2>${esc(i.title)}</h2>
  <div class="meta">${esc(i.company||"компания не указана")} · ${esc(i.salary)} · ${esc(i.formats||"формат не указан")} ${i.city?"· "+esc(i.city):""} · ${esc(i.date)}</div>
  <div class="bar"><a href="${esc(i.url)}" target="_blank" rel="noopener"><button>Открыть вакансию ↗</button></a>${statusSel}
   ${vacApplied(i)?"":'<button id="applied" style="border-color:var(--good);color:var(--good)">✓ Откликнулся</button>'}
   <button id="star">${i.starred?"★ в избранном":"☆ в избранное"}</button><button id="hide">${i.hidden?"Вернуть":"Скрыть"}</button>
   ${i.score!=null?`<span class="chip ${vclass(i.verdict)==="g"?"top":""}">${esc(i.score)}/10 · ${esc(i.verdict)}</span>`:""}</div>
  ${i.company_applied?'<div class="box" style="border-color:var(--sus)">В эту компанию ты уже откликался, смотри вкладку «Отклики».</div>':""}
  ${i.why?`<div class="box"><h3>Почему</h3><pre>${esc(i.why)}</pre></div>`:""}
  ${d.analysis?`<div class="box"><h3>Разбор</h3><pre>${esc(d.analysis)}</pre></div>`:""}
  ${lettersBox(d.letters)}
  <div class="box"><h3>Текст<span class="muted" style="font-weight:400">${esc(d.path)}</span></h3><pre>${esc(d.text)}</pre></div>`;
 const setSt=async s=>{try{const row=await api("/api/status",{url:i.url,letters:i.letters,status:s,title:i.title,company:i.company,source:i.source});
  i.status=s;i.remind=row["напомнить"]||"";i.applied_date=vacApplied(i)?row["дата"]||"":"";open(file)}catch(err){alert(err.message)}};
 $("st").onchange=e=>setSt(e.target.value);
 if($("applied"))$("applied").onclick=()=>setSt("откликнулся");
 $("star").onclick=async()=>{i.starred=!i.starred;await api("/api/ui",{file,starred:i.starred});open(file)};
 $("hide").onclick=async()=>{i.hidden=!i.hidden;await api("/api/ui",{file,hidden:i.hidden});open(file)};
 bindLetters(d.letters);
 $("detail").scrollTop=0;
}

/* ---------- события ---------- */
for(const k of FKEYS.concat(["showHidden"]))$(k).addEventListener(k==="q"?"input":"change",()=>{save();renderVac()});
for(const k of["aq","agroup","akind"])$(k).addEventListener(k==="aq"?"input":"change",()=>{save();renderApps()});
for(const b of document.querySelectorAll(".mode button"))b.onclick=()=>setMode(b.dataset.m);
document.addEventListener("keydown",e=>{if(["INPUT","SELECT","TEXTAREA"].includes(e.target.tagName))return;
 const down=e.key==="j"||e.key==="ArrowDown",up=e.key==="k"||e.key==="ArrowUp";if(!down&&!up)return;e.preventDefault();
 if(MODE==="apps"){const idx=ORDER.findIndex(x=>x.id===CURA),n=ORDER[down?idx+1:idx-1];if(n)openApp(n.id)}
 else{const r=filtered(),idx=r.findIndex(x=>x.file===CUR),n=r[down?idx+1:idx-1];if(n)open(n.file)}});
if(localStorage.a_q!==undefined)$("aq").value=localStorage.a_q;
if(localStorage.a_group!==undefined)$("agroup").value=localStorage.a_group;
if(localStorage.a_kind!==undefined)$("akind").value=localStorage.a_kind;
setMode(MODE);
</script></body></html>
"""


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8777)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    # если порт занят другой программой, берём следующий свободный
    for port in range(args.port, args.port + 20):
        try:
            server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
            break
        except OSError:
            continue
    else:
        raise SystemExit(f"порты {args.port}-{args.port + 19} заняты")
    url = f"http://127.0.0.1:{port}"
    print(f"Открыто: {url}  (Ctrl+C чтобы остановить)", flush=True)
    if not args.no_browser:
        threading.Timer(0.5, webbrowser.open, [url]).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
