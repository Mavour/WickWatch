#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

if [[ -f .env ]]; then
    while IFS='=' read -r name value || [[ -n "$name" ]]; do
        case "$name" in
            TELEGRAM_BOT_TOKEN|TELEGRAM_CHAT_ID|PAPER_CAPITAL|PAPER_RISK|PAPER_MAKER|PAPER_TAKER|PAPER_SLIPPAGE|PAPER_FUNDING_8H|PAPER_TOTAL_RISK|PAPER_DAILY_LOSS|PAPER_DEPTH_FRACTION|PAPER_LATENCY_SECONDS|PAPER_ENTRY_MODEL)
                export "$name=${value%$'\r'}" ;;
        esac
    done < .env
fi
if [[ ! ${TELEGRAM_CHAT_ID:-} =~ ^[1-9][0-9]*$ || -z ${TELEGRAM_BOT_TOKEN:-} ]]; then
    echo 'Isi TELEGRAM_BOT_TOKEN dan TELEGRAM_CHAT_ID pribadi di .env sebelum menjalankan PM2.' >&2
    exit 1
fi
if [[ ${1:-} == --paper-worker ]]; then
    shift
    exec .venv/bin/python -u paper_worker.py "$@"
fi
exec .venv/bin/python -u bot.py --telegram "$@"
