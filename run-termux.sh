#!/data/data/com.termux/files/usr/bin/sh
cd "$(dirname "$0")" || exit 1
umask 077
trap 'exit 0' INT TERM
delay=5
while true; do
    started=$(date +%s)
    python -u server.py </dev/null
    status=$?
    printf '%s exit=%s\n' "$(date -Iseconds)" "$status" | tee -a termux-exits.log
    case "$status" in
        0|2|130|143) exit "$status" ;;
    esac
    if [ $(($(date +%s) - started)) -ge 120 ]; then delay=5; fi
    echo "Restarting in ${delay}s..."
    sleep "$delay"
    if [ "$delay" -lt 60 ]; then delay=$((delay * 2)); fi
    if [ "$delay" -gt 60 ]; then delay=60; fi
done
