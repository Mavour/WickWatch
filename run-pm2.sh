#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

if [[ -f .env ]]; then
    while IFS='=' read -r name value || [[ -n "$name" ]]; do
        case "$name" in
            TELEGRAM_BOT_TOKEN|TELEGRAM_CHAT_ID|PAPER_CAPITAL|PAPER_RISK|PAPER_MAKER|PAPER_TAKER|PAPER_SLIPPAGE|PAPER_FUNDING_8H)
                export "$name=${value%$'\r'}" ;;
        esac
    done < .env
fi
if [[ ! ${TELEGRAM_CHAT_ID:-} =~ ^[1-9][0-9]*$ || -z ${TELEGRAM_BOT_TOKEN:-} ]]; then
    echo 'Isi TELEGRAM_BOT_TOKEN dan TELEGRAM_CHAT_ID pribadi di .env sebelum menjalankan PM2.' >&2
    exit 1
fi
exec .venv/bin/python -u bot.py --telegram "$@"
