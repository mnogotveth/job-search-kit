"""Подключение своей нейросети: OpenAI-совместимый API (Ollama, LM Studio, OpenAI, OpenRouter,
DeepSeek, свой адрес) и Anthropic Messages API. Только стандартная библиотека (urllib).

Безопасность:
- адрес только https:// или http:// на 127.0.0.1 / localhost / ::1, без логина и пароля в адресе;
- редиректы не выполняются: ключ уходит только на заданный адрес;
- к локальному адресу ходим без прокси из окружения;
- ответ больше MAX_RESPONSE не читаем, у каждого запроса таймаут;
- ключ не попадает в текст ошибок (scrub) и никуда не пишется этим модулем.
"""
import json
import re
import socket
import ssl
import urllib.error
import urllib.parse
import urllib.request

MAX_RESPONSE = 2 * 1024 * 1024  # ответ модели больше 2 МБ не читаем
ANTHROPIC_VERSION = "2023-06-01"
LOOPBACK = ("127.0.0.1", "localhost", "::1")
MODEL_RE = re.compile(r"[\w.:/@+\-]{1,160}")
KEY_RE = re.compile(r"[\x21-\x7e]{8,400}")  # печатные ASCII без пробелов: в заголовок без сюрпризов
UA = "prichal-job-search/1.0"

# kind: формат API; mode: в каком режиме интерфейса пресет показывать; key: нужен ли ключ
PRESETS = {
    "ollama": {"label": "Ollama", "kind": "openai", "base_url": "http://127.0.0.1:11434/v1",
               "model": "qwen2.5:7b", "key": "no", "modes": ["local"]},
    "lmstudio": {"label": "LM Studio", "kind": "openai", "base_url": "http://127.0.0.1:1234/v1",
                 "model": "", "key": "optional", "modes": ["local"]},
    "openai": {"label": "OpenAI", "kind": "openai", "base_url": "https://api.openai.com/v1",
               "model": "gpt-4.1-mini", "key": "yes", "modes": ["api"]},
    "openrouter": {"label": "OpenRouter", "kind": "openai", "base_url": "https://openrouter.ai/api/v1",
                   "model": "deepseek/deepseek-chat", "key": "yes", "modes": ["api"]},
    "deepseek": {"label": "DeepSeek", "kind": "openai", "base_url": "https://api.deepseek.com/v1",
                 "model": "deepseek-chat", "key": "yes", "modes": ["api"]},
    "anthropic": {"label": "Anthropic", "kind": "anthropic", "base_url": "https://api.anthropic.com/v1",
                  "model": "claude-sonnet-5-5", "key": "yes", "modes": ["api"]},
    "custom": {"label": "Другой", "kind": "openai", "base_url": "", "model": "", "key": "optional",
               "modes": ["local", "api"]},
}
DEFAULT_PRESET = {"local": "ollama", "api": "openai"}
# сколько ждём ответа: локальная модель на ноутбуке думает долго, особенно первый запрос
TIMEOUT = {"local": 600, "api": 180}


class LLMError(Exception):
    """Понятная человеку ошибка запроса к модели (без ключа и без лишних деталей)"""


def host_of(url):
    try:
        return (urllib.parse.urlsplit(url).hostname or "").lower()
    except ValueError:
        return ""


def is_loopback(url):
    return host_of(url) in LOOPBACK


def origin(url):
    """scheme://host:port: ключ привязан к нему, на другой адрес он не уйдёт"""
    p = urllib.parse.urlsplit(url)
    port = p.port or (443 if p.scheme == "https" else 80)
    host = (p.hostname or "").lower()
    if ":" in host:
        host = "[" + host + "]"
    return f"{p.scheme.lower()}://{host}:{port}"


def check_url(url, mode="api"):
    """Проверенный адрес API без хвостового слэша. mode=local: только 127.0.0.1/localhost;
    mode=api: https на любой хост или http на 127.0.0.1/localhost (свой шлюз, прокси вроде LiteLLM)"""
    url = str(url or "").strip().rstrip("/")
    if not url:
        raise LLMError("укажите адрес API")
    if len(url) > 300 or any(c.isspace() for c in url):
        raise LLMError("адрес API выглядит неправильно")
    try:
        p = urllib.parse.urlsplit(url)
        p.port  # noqa: B018  неверный порт даёт ValueError
    except ValueError:
        raise LLMError("адрес API выглядит неправильно")
    scheme, host = p.scheme.lower(), (p.hostname or "").lower()
    if scheme not in ("http", "https") or not host:
        raise LLMError("адрес API должен начинаться с https:// (или http:// для 127.0.0.1 и localhost)")
    if p.username or p.password or "@" in p.netloc:
        raise LLMError("логин и пароль в адресе не поддерживаются: ключ укажите в поле «Ключ»")
    if p.query or p.fragment:
        raise LLMError("в адресе API не нужны ? и #: только https://хост/путь")
    local = host in LOOPBACK
    if mode == "local" and not local:
        raise LLMError("локальная модель должна работать на этом компьютере: адрес http://127.0.0.1:<порт>/... "
                       "или http://localhost:<порт>/... Внешний сервис выберите в режиме «Облачный API»")
    if scheme == "http" and not local:
        raise LLMError("по http:// можно только к 127.0.0.1 и localhost, внешний адрес только https://")
    return url


KEY_PART_MIN = 6  # кусок ключа такой длины и больше в тексте ошибки тоже прячем


def _scrub_parts(text, secret):
    """Вырезает из текста любые куски ключа от KEY_PART_MIN символов, без учёта регистра"""
    low_t, low_k = text.lower(), secret.lower()
    if len(low_k) < KEY_PART_MIN:
        return text
    out, i, n = [], 0, len(text)
    while i < n:
        size = 0
        if n - i >= KEY_PART_MIN and low_t[i:i + KEY_PART_MIN] in low_k:
            size = KEY_PART_MIN
            while i + size < n and low_t[i:i + size + 1] in low_k:
                size += 1
        if size:
            out.append("****")
            i += size
        else:
            out.append(text[i])
            i += 1
    return "".join(out)


def scrub(text, *secrets):
    text = str(text or "")
    for s in secrets:
        if s and len(s) >= 4:
            text = text.replace(s, "****")
            text = _scrub_parts(text, s)
    # на всякий случай: похожие на ключи строки тоже прячем
    return re.sub(r"\b(sk-[\w-]{6})[\w-]{10,}", r"\1****", text)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Редиректы не выполняем: иначе заголовок с ключом ушёл бы на чужой адрес"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, "redirect", headers, fp)


def _opener(url):
    handlers = [_NoRedirect()]
    if is_loopback(url):
        # к своему компьютеру без прокси из HTTP_PROXY: прокси не должен видеть запрос
        handlers.append(urllib.request.ProxyHandler({}))
    return urllib.request.build_opener(*handlers)


def _provider_message(raw):
    """Текст ошибки из ответа провайдера: {"error": {"message"}}, {"error": "..."}, {"message"}"""
    try:
        data = json.loads(raw.decode("utf-8", "replace"))
    except ValueError:
        text = raw.decode("utf-8", "replace").strip()
        return re.sub(r"<[^>]+>", " ", text)[:300]
    if isinstance(data, dict):
        err = data.get("error")
        if isinstance(err, dict):
            return str(err.get("message") or err.get("type") or "")[:300]
        if isinstance(err, str):
            return err[:300]
        if data.get("message"):
            return str(data["message"])[:300]
        if data.get("detail"):
            return str(data["detail"])[:300]
    return ""


def _http_error(code, msg, url, model, has_key):
    host = host_of(url)
    tail = f" Ответ сервера: {msg}" if msg else ""
    if code == 401:
        return LLMError(("Ключ не подошёл (401): проверьте ключ в настройках." if has_key
                         else "Сервер просит ключ (401): укажите его в настройках.") + tail)
    if code == 403:
        return LLMError("Доступ запрещён (403): у ключа нет прав на эту модель, или сервис недоступен из вашей страны." + tail)
    if code == 404:
        hint = f" Если это Ollama, скачайте модель: ollama pull {model}" if host_of(url) in LOOPBACK and model else ""
        return LLMError(f"Не найдено (404): проверьте адрес API и имя модели «{model}».{hint}" + tail)
    if code == 402:
        return LLMError("Нужна оплата (402): пополните баланс у провайдера." + tail)
    if code == 429:
        return LLMError("Слишком много запросов или кончился лимит (429): подождите минуту или проверьте баланс." + tail)
    if code == 413:
        return LLMError("Запрос слишком большой для этой модели (413)." + tail)
    if code in (301, 302, 303, 307, 308):
        return LLMError(f"Сервер {host} ответил перенаправлением ({code}). Ключ на другой адрес не отправляем: "
                        "укажите точный адрес API.")
    if code >= 500:
        return LLMError(f"Сервер {host} ответил ошибкой ({code}), попробуйте позже." + tail)
    return LLMError(f"Запрос отклонён ({code})." + tail)


def post_json(url, headers, body, timeout, secret="", model=""):
    """POST JSON и разбор ответа. Ошибки превращаются в LLMError с понятным текстом без ключа"""
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, method="POST",
                                 headers={"Content-Type": "application/json", "Accept": "application/json",
                                          "User-Agent": UA, **headers})
    local = is_loopback(url)
    host = host_of(url)
    try:
        with _opener(url).open(req, timeout=timeout) as resp:
            raw = resp.read(MAX_RESPONSE + 1)
    except urllib.error.HTTPError as exc:
        try:
            raw = exc.read(64 * 1024) if exc.fp else b""
        except (OSError, ValueError):
            raw = b""
        err = _http_error(exc.code, scrub(_provider_message(raw), secret), url, model, bool(secret))
        err.code = exc.code
        err.detail = scrub(_provider_message(raw), secret)
        raise err from None
    except urllib.error.URLError as exc:
        reason = exc.reason
        if isinstance(reason, socket.timeout) or "timed out" in str(reason):
            raise LLMError(f"Модель не ответила за {timeout} с ({host}).") from None
        if isinstance(reason, ConnectionRefusedError) or "refused" in str(reason).lower():
            hint = " Для Ollama: откройте приложение Ollama или выполните ollama serve." if local else ""
            raise LLMError(f"Нет соединения с {host}: сервер не запущен или адрес неверный.{hint}") from None
        if isinstance(reason, socket.gaierror):
            raise LLMError(f"Не удалось найти сервер {host}: проверьте адрес и интернет.") from None
        if isinstance(reason, ssl.SSLError):
            raise LLMError(f"Ошибка защищённого соединения с {host}: {scrub(reason, secret)[:200]}") from None
        raise LLMError(f"Нет соединения с {host}: {scrub(reason, secret)[:200]}") from None
    except socket.timeout:
        raise LLMError(f"Модель не ответила за {timeout} с ({host}).") from None
    except (ConnectionError, OSError) as exc:
        raise LLMError(f"Соединение с {host} оборвалось: {scrub(exc, secret)[:200]}") from None
    if len(raw) > MAX_RESPONSE:
        raise LLMError(f"Ответ сервера больше {MAX_RESPONSE // (1024 * 1024)} МБ, отброшен.")
    try:
        out = json.loads(raw.decode("utf-8", "replace"))
    except ValueError:
        raise LLMError(f"Сервер {host} ответил не JSON: это точно адрес API? Обычно он заканчивается на /v1.") from None
    if not isinstance(out, dict):
        raise LLMError(f"Сервер {host} ответил в неожиданном формате.")
    return out


THINK_RE = re.compile(r"<think>.*?</think>", re.S | re.I)
# что умеет сервер: response_format, max_tokens, temperature. Запоминаем, чтобы не переспрашивать
_ADAPT = {}


def _openai_text(content):
    if isinstance(content, list):
        return "".join(str(p.get("text") or "") for p in content if isinstance(p, dict))
    return str(content or "")


def chat(cfg, key, system, messages, json_mode=False, max_tokens=2000, timeout=None):
    """Один запрос к модели. cfg: {"kind": "openai"|"anthropic", "base_url", "model", "mode"}.
    messages: [{"role": "user"|"assistant", "content": str}]. Возвращает {"text", "truncated", "model"}"""
    kind, model = cfg.get("kind", "openai"), str(cfg.get("model") or "").strip()
    mode = cfg.get("mode", "api")
    base = check_url(cfg.get("base_url"), mode)
    if not model or not MODEL_RE.fullmatch(model):
        raise LLMError("укажите имя модели (например, qwen2.5:7b или gpt-4.1-mini)")
    timeout = timeout or TIMEOUT.get(mode, 180)
    key = (key or "").strip()
    if kind == "anthropic":
        if not key:
            raise LLMError("нет ключа Anthropic: добавьте его в настройках")
        body = {"model": model, "max_tokens": max_tokens, "system": system, "messages": messages}
        out = post_json(base + "/messages", {"x-api-key": key, "anthropic-version": ANTHROPIC_VERSION},
                        body, timeout, key, model)
        if out.get("type") == "error":
            raise LLMError("Anthropic: " + scrub(_provider_message(json.dumps(out).encode()), key))
        parts = out.get("content") if isinstance(out.get("content"), list) else []
        text = "".join(str(p.get("text") or "") for p in parts if isinstance(p, dict) and p.get("type") == "text")
        truncated = out.get("stop_reason") == "max_tokens"
        return _result(text, truncated, out.get("model") or model)

    url = base + "/chat/completions"
    headers = {"Authorization": "Bearer " + key} if key else {}
    adapt = _ADAPT.setdefault((base, model), {"json": True, "tokens": "max_tokens", "temperature": True})
    for _ in range(4):
        body = {"model": model, "messages": [{"role": "system", "content": system}] + messages,
                adapt["tokens"]: max_tokens}
        if adapt["temperature"]:
            body["temperature"] = 0.2
        if json_mode and adapt["json"]:
            body["response_format"] = {"type": "json_object"}
        try:
            out = post_json(url, headers, body, timeout, key, model)
            break
        except LLMError as exc:
            detail = (getattr(exc, "detail", "") or "").lower()
            if getattr(exc, "code", 0) not in (400, 422):
                raise
            # сервер не знает параметр: убираем его и повторяем (LM Studio без json_object,
            # модели с рассуждением без temperature и с max_completion_tokens)
            if "response_format" in detail or "json_object" in detail or "json_schema" in detail:
                if not (json_mode and adapt["json"]):
                    raise
                adapt["json"] = False
            elif "max_completion_tokens" in detail and adapt["tokens"] == "max_tokens":
                adapt["tokens"] = "max_completion_tokens"
            elif "temperature" in detail and adapt["temperature"]:
                adapt["temperature"] = False
            else:
                raise
    else:
        raise LLMError("сервер отклоняет запрос, даже без необязательных параметров")
    choices = out.get("choices") if isinstance(out.get("choices"), list) else []
    if not choices or not isinstance(choices[0], dict):
        msg = _provider_message(json.dumps(out).encode())
        raise LLMError("Ответ без текста модели." + (f" Сервер: {scrub(msg, key)}" if msg else ""))
    msg = choices[0].get("message") or {}
    text = _openai_text(msg.get("content") if isinstance(msg, dict) else "")
    return _result(text, choices[0].get("finish_reason") == "length", out.get("model") or model)


def _result(text, truncated, model):
    text = THINK_RE.sub("", text or "").strip()
    if not text:
        raise LLMError("Модель вернула пустой ответ" + (": не хватило лимита токенов." if truncated else "."))
    return {"text": text, "truncated": bool(truncated), "model": str(model)[:160]}


FENCE_RE = re.compile(r"^```[\w-]*\s*\n?|\n?```\s*$")


def strip_fences(text):
    text = (text or "").strip()
    if text.startswith("```"):
        text = FENCE_RE.sub("", text).strip()
    return text


def extract_json(text):
    """JSON-объект из ответа модели: целиком, из ```json ...```, или первый сбалансированный {...}"""
    text = THINK_RE.sub("", text or "").strip()
    for candidate in (text, strip_fences(text)):
        try:
            data = json.loads(candidate)
            if isinstance(data, dict):
                return data
        except ValueError:
            pass
    m = re.search(r"```(?:json)?\s*\n(.*?)\n```", text, re.S)
    if m:
        try:
            data = json.loads(m.group(1))
            if isinstance(data, dict):
                return data
        except ValueError:
            pass
    start = text.find("{")
    while start >= 0:
        depth, in_str, esc = 0, False, False
        for i in range(start, len(text)):
            ch = text[i]
            if in_str:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_str = False
            elif ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    try:
                        data = json.loads(text[start:i + 1])
                        if isinstance(data, dict):
                            return data
                    except ValueError:
                        pass
                    break
        start = text.find("{", start + 1)
    raise ValueError("в ответе нет JSON-объекта")


def key_hint(key):
    key = key or ""
    return "****" + key[-4:] if len(key) >= 12 else "****"
