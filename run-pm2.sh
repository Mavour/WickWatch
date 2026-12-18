#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

if [[ ${1:-} == --telegram ]]; then
    if [[ -f .env ]]; then
        while IFS='=' read -r name value || [[ -n "$name" ]]; do
            case "$name" in
                TELEGRAM_BOT_TOKEN|TELEGRAM_CHAT_ID) export "$name=${value%$'\r'}" ;;
            esac
        done < .env
    fi
fi
exec .venv/bin/python -u bot.py "$@"
