"""Поддельный сервер нейросети для тестов: отвечает в формате OpenAI chat completions
(/v1/chat/completions) и Anthropic Messages (/v1/messages). Сеть не нужна, ключи не нужны.

Поведение задаётся именем модели:
- bad-key: 401; missing: 404 как у Ollama; slow: ждёт 3 секунды; server-error: 500;
- no-json-mode: 400 на response_format (как LM Studio), без него отвечает нормально;
- crooked: первый JSON-ответ кривой, второй правильный; always-crooked: всегда кривой;
- redirect: 302 на другой адрес; huge: ответ больше лимита;
- любое другое: нормальные ответы по тексту задания.

Запуск отдельно: python3 tests/mock_llm.py --port 8799 --log /tmp/mock.jsonl
(каждый запрос дописывается в лог: путь, заголовки, у ключа только последние 4 символа, тело).
"""
import argparse
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

SECRET_HEADERS = ("authorization", "x-api-key", "api-key", "proxy-authorization")


def mask_secret(value):
    """«Bearer sk-abc...wxyz» -> «Bearer ****wxyz»: в лог мока ключ целиком не попадает"""
    value = str(value)
    prefix = "Bearer " if value.startswith("Bearer ") else ""
    secret = value[len(prefix):]
    return prefix + "****" + (secret[-4:] if len(secret) >= 12 else "")

SCORE = {
    "axes": {"skills": 8, "level": 10, "format": 7, "salary": None, "domain": 6},
    "axes_why": {"skills": "Django и DRF есть", "level": "стаж подходит", "format": "удалёнка",
                 "salary": "не указана", "domain": "обычный"},
    "caps": [], "cap_reason": "", "confidence": "средняя",
    "why": "стек совпадает; Kafka нет; до 10 не хватает Kafka в резюме", "to_ten": "Kafka в резюме",
    "match": ["Python", "Django"], "gaps": ["Kafka"], "pros": ["удалёнка"], "risks": ["Kafka обязательна"],
    "requirements": [{"text": "Django", "kind": "must", "ok": True, "partial": False, "note": "есть"},
                     {"text": "Kafka", "kind": "must", "ok": False, "partial": True, "note": "рядом Celery"}],
    "flags": [],
}
ORDER = {"score": 7, "verdict": "брать", "why": "бот на aiogram по силам", "match": ["aiogram"], "gaps": [],
         "pros": ["понятное ТЗ"], "risks": []}
LETTER = ("Вот письмо:\n\nЗдравствуйте!\n\nМеня зовут [имя], я Python-разработчик — около 3 лет на Django и DRF. "
          "Ускорила отчёт по заказам с 40 до 4 секунд. **Kafka** не использовала, но освою.\n\n"
          "Буду рада обсудить на созвоне. Telegram: [telegram], e-mail: [email]\n\nСпасибо за внимание!\n[имя]")
FACTS = {"claims": [
    {"text": "Ускорила отчёт по заказам с 40 до 4 секунд", "status": "confirmed",
     "source": "profile/resume-short.md", "quote": "Ускорила  отчёт по заказам с 40 до 4 секунд"},
    {"text": "около 3 лет на Django и DRF", "status": "confirmed", "source": "profile/resume-short.md",
     "quote": "работала с Kafka три года"},
    {"text": "Kafka не использовала, но освою", "status": "unconfirmed", "source": "", "quote": ""},
    # «подтверждение» частым словом из резюме: код должен понизить до unconfirmed
    {"text": "Здравствуйте", "status": "confirmed", "source": "profile/resume-short.md", "quote": "Python"},
]}


class State:
    requests = []
    crooked_seen = set()
    log_path = None


def reply_for(task, model):
    if "Проверка связи" in task:
        return "готово"
    if model == "always-crooked" or (model == "crooked" and task[:200] not in State.crooked_seen):
        State.crooked_seen.add(task[:200])
        return '{"axes": {"skills": 8, "level": 10,'  # обрезанный JSON
    if "фриланс-заказ" in task:
        return "```json\n" + json.dumps(ORDER, ensure_ascii=False) + "\n```"
    if "рубрике v1" in task:
        return "Конечно! Вот оценка:\n" + json.dumps(SCORE, ensure_ascii=False) + "\nУдачи."
    if "Проверь письмо" in task:
        return json.dumps(FACTS, ensure_ascii=False)
    if "Напиши" in task:
        return LETTER
    return "не понял задание"


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send(self, code, obj, headers=None):
        data = obj if isinstance(obj, bytes) else json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        rec = {"path": self.path, "headers": {k.lower(): v for k, v in self.headers.items()}, "body": body}
        State.requests.append(rec)
        if State.log_path:
            # в файл ключ не пишем: от значения остаются последние 4 символа
            safe = {**rec, "headers": {k: (mask_secret(v) if k in SECRET_HEADERS else v) for k, v in rec["headers"].items()}}
            with open(State.log_path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(safe, ensure_ascii=False) + "\n")
        model = body.get("model", "")
        anthropic = self.path.endswith("/messages")
        if model == "bad-key":
            if anthropic:
                return self.send(401, {"type": "error", "error": {"type": "authentication_error", "message": "invalid x-api-key"}})
            return self.send(401, {"error": {"message": "Incorrect API key provided: sk-mock-123456789012", "type": "invalid_request_error"}})
        if model == "missing":
            return self.send(404, {"error": {"message": f'model "{model}" not found, try pulling it first'}})
        if model == "server-error":
            return self.send(500, {"error": "boom"})
        if model == "redirect":
            return self.send(302, {}, {"Location": "http://127.0.0.2:9/steal"})
        if model == "slow":
            time.sleep(3)
        if model == "no-json-mode" and "response_format" in body:
            return self.send(400, {"error": {"message": "'response_format.type' must be 'json_schema'"}})
        if model == "huge":
            return self.send(200, b"{" + b" " * (3 * 1024 * 1024) + b"}")
        msgs = body.get("messages") or []
        task = next((m.get("content") for m in msgs if m.get("role") == "user"), "") or ""
        if msgs and msgs[-1].get("role") == "user" and "не прошёл проверку" in str(msgs[-1].get("content")):
            State.crooked_seen.add(task[:200])
            task_reply = reply_for(task, "" if model == "crooked" else model)
        else:
            task_reply = reply_for(task, model)
        if anthropic:
            return self.send(200, {"id": "msg_1", "type": "message", "role": "assistant", "model": model,
                                   "content": [{"type": "text", "text": task_reply}], "stop_reason": "end_turn"})
        return self.send(200, {"id": "c1", "object": "chat.completion", "model": model,
                               "choices": [{"index": 0, "message": {"role": "assistant", "content": task_reply},
                                            "finish_reason": "stop"}]})


def start(port=0):
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8799)
    ap.add_argument("--log")
    args = ap.parse_args()
    State.log_path = args.log
    srv = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    print(f"mock on http://127.0.0.1:{args.port}/v1", flush=True)
    srv.serve_forever()
