#!/usr/bin/env bash
# RustBot for Linux: ./rustbot.sh install | start | stop | restart | status | log | login | discord
# Runs the bot in the background through watchdog.py (restarts it after a crash). Log: rustbot.log
set -u
cd "$(dirname "$(readlink -f "$0")")" || exit 1

PY=".venv/bin/python"
LOG="rustbot.log"
WPID="watchdog.pid"

green() { printf '\033[32m%s\033[0m\n' "$*"; }
yellow() { printf '\033[33m%s\033[0m\n' "$*"; }
red() { printf '\033[31m%s\033[0m\n' "$*"; }

running() {   # true if the watchdog (and so the bot) is running
    [ -f "$WPID" ] && kill -0 "$(cat "$WPID")" 2>/dev/null
}

need_install() {
    if [ ! -x "$PY" ]; then
        red "Not installed yet - run: ./rustbot.sh install"
        exit 1
    fi
}

do_install() {
    local sys_py=""
    for p in python3.13 python3.12 python3.11 python3; do
        if command -v "$p" >/dev/null && "$p" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)'; then
            sys_py="$p"; break
        fi
    done
    if [ -z "$sys_py" ]; then
        red "Python 3.11 or newer is needed (e.g. sudo apt install python3 python3-venv)."
        exit 1
    fi
    if [ ! -x "$PY" ]; then
        echo "Creating the Python environment..."
        "$sys_py" -m venv .venv || { red "Failed - you may need: sudo apt install python3-venv"; exit 1; }
    fi
    echo "Installing packages..."
    "$PY" -m pip install -q --upgrade pip
    "$PY" -m pip install -r requirements.txt || { red "Package install failed"; exit 1; }
    echo "Downloading item names..."
    "$PY" fetch_items.py
    echo
    echo "=== Steam login ==="
    echo "A Chrome/Chromium window opens. Log in with Steam and allow Rust+."
    echo "(No screen on this machine? Log in on a PC with a desktop and copy config.json here.)"
    "$PY" setup_pairing.py || yellow "Login didn't finish - run ./rustbot.sh login to try again."
    echo
    read -r -p "Set up the Discord bot now? (y/n): " a
    [ "$a" = "y" ] || [ "$a" = "Y" ] && "$PY" set_discord.py
    echo
    green "Done! Start it with: ./rustbot.sh start   then pair your server in Rust (ESC - Rust+ - Pair)."
}

do_start() {
    need_install
    if running; then
        yellow "The bot is already running. (Use ./rustbot.sh restart to restart it.)"
        return
    fi
    PYTHONUNBUFFERED=1 nohup "$PY" watchdog.py >>"$LOG" 2>&1 &
    echo $! >"$WPID"
    sleep 3
    if running; then
        green "Bot started. Log: ./rustbot.sh log"
    else
        red "Bot didn't start - see $LOG"
        rm -f "$WPID"
    fi
}

do_stop() {
    if ! running; then
        yellow "The bot is not running."
        rm -f "$WPID"
        return
    fi
    kill "$(cat "$WPID")" 2>/dev/null                       # watchdog first, so it doesn't restart the bot
    [ -f bot.pid ] && kill "$(cat bot.pid)" 2>/dev/null
    for _ in 1 2 3 4 5 6 7 8 9 10; do
        running || break
        sleep 0.5
    done
    running && kill -9 "$(cat "$WPID")" 2>/dev/null
    [ -f bot.pid ] && kill -9 "$(cat bot.pid)" 2>/dev/null
    rm -f "$WPID" bot.pid
    green "Bot stopped."
}

case "${1:-}" in
    install) do_install ;;
    start) do_start ;;
    stop) do_stop ;;
    restart) do_stop; sleep 2; do_start ;;
    status)
        if running; then green "The bot is RUNNING (pid $(cat "$WPID"))."; else yellow "The bot is NOT running."; fi ;;
    log) tail -n 50 -f "$LOG" ;;
    login)
        need_install
        was=0; running && was=1
        do_stop
        "$PY" setup_pairing.py && do_start || { [ $was = 1 ] && red "Login failed - bot left stopped."; } ;;
    discord) need_install; "$PY" set_discord.py ;;
    *)
        echo "Usage: ./rustbot.sh install | start | stop | restart | status | log | login | discord"
        echo "  install  set up Python packages, Steam login and (optionally) Discord"
        echo "  start    run the bot in the background (restarts itself after a crash)"
        echo "  log      follow the bot's log (Ctrl+C to stop watching)"
        echo "  login    Steam login again (needed every ~14 days)"
        exit 1 ;;
esac
