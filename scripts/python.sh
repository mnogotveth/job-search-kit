#!/bin/sh
# Запускает самый новый Python из установленных (3.11 и новее), а если такого нет, обычный python3.
# На macOS python3 это часто системный 3.9: он работает, но обновлений безопасности уже не получает.
# Пример: sh scripts/python.sh scripts/fetch.py
for v in 3.14 3.13 3.12 3.11; do
  for d in "" /opt/homebrew/bin/ /usr/local/bin/; do
    p=$(command -v "${d}python$v" 2>/dev/null) || continue
    "$p" -c 'import ssl' >/dev/null 2>&1 && exec "$p" "$@"
  done
done
exec python3 "$@"
