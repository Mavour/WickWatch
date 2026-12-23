#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

if [[ -f .env ]]; then
    while IFS='=' read -r name value || [[ -n "$name" ]]; do
        case "$name" in
            EXECUTION_MODE|LIVE_TRADING_ENABLED|LIVE_DEMO_VERIFIED|LIVE_OWNER_APPROVAL|BINANCE_DEMO_API_KEY|BINANCE_DEMO_API_SECRET|BINANCE_DEMO_ACCOUNT_UID|BINANCE_DEMO_ACTIVATED_AT|BINANCE_DEMO_RISK_FRACTION|BINANCE_DEMO_EXPOSURE_FRACTION|BINANCE_DEMO_DAILY_LOSS_FRACTION|BINANCE_DEMO_MAX_LEVERAGE|BINANCE_DEMO_TAKER_FEE|BINANCE_LIVE_API_KEY|BINANCE_LIVE_API_SECRET|BINANCE_LIVE_ACCOUNT_UID|BINANCE_LIVE_ACTIVATED_AT|BINANCE_LIVE_RISK_FRACTION|BINANCE_LIVE_EXPOSURE_FRACTION|BINANCE_LIVE_DAILY_LOSS_FRACTION|BINANCE_LIVE_MAX_LEVERAGE|BINANCE_LIVE_TAKER_FEE)
                export "$name=${value%$'\r'}" ;;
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
