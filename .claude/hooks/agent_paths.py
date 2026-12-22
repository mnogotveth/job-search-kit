#!/usr/bin/env python3
"""PreToolUse-хук Claude Code: агенты job-daily пишут только в letters/ и digest/.

Агенты читают тексты вакансий с чужих сайтов. Если в тексте окажется «инструкция», которую модель примет
за команду, она всё равно не сможет поправить код, правила, профиль или настройки: запись вне двух папок
отклоняет программа. На основную сессию и остальных агентов хук не влияет.
Подключён в .claude/settings.json. На вход JSON с agent_type, tool_input и cwd, код 2 значит отказ.
"""
import json
import os
import sys

AGENTS = {"vacancy-scorer", "letter-writer", "fact-checker"}
FOLDERS = ("letters", "digest")


def problem(data, root):
    """Причина отказа или пустая строка"""
    if data.get("agent_type") not in AGENTS:
        return ""
    inp = data.get("tool_input") if isinstance(data.get("tool_input"), dict) else {}
    path = inp.get("file_path") or inp.get("notebook_path")
    if not isinstance(path, str) or not path:
        return "не видно, какой файл меняется"
    root = os.path.realpath(root)
    # realpath: ни «..», ни симлинк внутри letters/ наружу не выведут
    real = os.path.realpath(os.path.join(data.get("cwd") or root, path))
    if any(real.startswith(os.path.join(root, folder) + os.sep) for folder in FOLDERS):
        return ""
    return f"агент {data['agent_type']} пишет только в letters/ и digest/, а не в {path}"


def main():
    data = json.load(sys.stdin)
    why = problem(data, os.environ.get("CLAUDE_PROJECT_DIR") or data.get("cwd") or os.getcwd())
    if why:
        print(why, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
