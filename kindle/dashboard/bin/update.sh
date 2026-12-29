#!/bin/sh
# Fetch a fresh dashboard image and, if the Kindle is asleep, show it.
#
#   update.sh scheduled   woken by the timer (or just went to sleep)
#   update.sh manual      "Dashboard: Update Now"
#   update.sh start       first fetch after "Dashboard: Start"
#
# When asleep, Wi-Fi is switched off afterwards. Otherwise Wi-Fi is left as
# it was found. On any failure the previous image stays.

. "$(dirname "$0")/lib.sh"
load_config
MODE=${1:-scheduled}
CURL_PID=""
NO_NETWORK=0
# The bundled curl (copied in by ctl.sh) if it runs here, else the Kindle's.
if [ -x "$DASH_RUN/curl" ]; then CURL="$DASH_RUN/curl"; else CURL=curl; fi

# One update at a time.
if ! mkdir "$DASH_RUN/lock" 2>/dev/null; then
    if update_running; then
        log "update ($MODE): another update is running"
        rm -f "$DASH_RUN/pending"
        exit 0
    fi
    rm -f "$DASH_RUN/lock/pid"
    rmdir "$DASH_RUN/lock" 2>/dev/null
    mkdir "$DASH_RUN/lock" || exit 0
fi
echo $$ > "$DASH_RUN/lock/pid"
rm -f "$DASH_RUN/pending"
release() {
    rm -f "$DASH_RUN/lock/pid" "$DASH_RUN/fetch.png" "$DASH_RUN/waking"
    rmdir "$DASH_RUN/lock" 2>/dev/null
}
trap release EXIT
trap 'log "update ($MODE): interrupted"; [ -n "$CURL_PID" ] && kill "$CURL_PID" 2>/dev/null; exit 1' TERM INT

wifi_enabled
WIFI_BEFORE=$WIFI

# The next refresh time goes into the request so it can be shown on screen.
next_slot "$(date +%s)"
echo "$NEXT_EPOCH" > "$DASH_RUN/next_epoch"
battery

redact() { # keep the token out of logs
    if [ -n "$DASHBOARD_TOKEN" ]; then sed "s/$DASHBOARD_TOKEN/<token>/g"; else cat; fi
}

fetch() {
    local sep='?' url rc size sig
    case "$DASHBOARD_URL" in *\?*) sep='&' ;; esac
    url="$DASHBOARD_URL${sep}k=$DASHBOARD_TOKEN&batt=$BATT&next=$NEXT_HHMM"
    rm -f "$DASH_RUN/fetch.png"
    "$CURL" -sS --fail --connect-timeout 10 --max-time "$FETCH_TIMEOUT" --retry 1 \
        --cacert "$CA_BUNDLE" -o "$DASH_RUN/fetch.png" "$url" 2> "$DASH_RUN/curl.err" &
    CURL_PID=$!
    # Watchdog in case curl gets stuck where its own --max-time can't act.
    # It only kills if the marker still names this curl, so a watchdog that
    # outlives the fetch can never hit an unrelated process that later
    # reuses the PID.
    echo "$CURL_PID" > "$DASH_RUN/fetching"
    (
        sleep $((FETCH_TIMEOUT + 10))
        [ "$(cat "$DASH_RUN/fetching" 2> /dev/null)" = "$CURL_PID" ] && kill -KILL "$CURL_PID"
    ) 2> /dev/null &
    WATCHDOG=$!
    wait "$CURL_PID"
    rc=$?
    rm -f "$DASH_RUN/fetching"
    kill "$WATCHDOG" 2> /dev/null
    CURL_PID=""
    if [ "$rc" -ne 0 ]; then
        host=${DASHBOARD_URL#https://}
        # No address, no connection or no answer in time: "connected" or not,
        # Wi-Fi isn't working. Anything else means the Worker was reached.
        case "$rc" in 6 | 7 | 28) NO_NETWORK=1 ;; esac
        log "fetch failed (curl exit $rc) from ${host%%[/?]*}: $(head -c 300 "$DASH_RUN/curl.err" | tr '\n' ' ' | redact)"
        return 1
    fi
    size=$(wc -c < "$DASH_RUN/fetch.png")
    sig=$(dd if="$DASH_RUN/fetch.png" bs=1 skip=1 count=3 2>/dev/null)
    if [ "$sig" != PNG ] || [ "$size" -lt 1000 ]; then
        log "fetch returned something that is not a dashboard image ($size bytes)"
        return 1
    fi
    mv "$DASH_RUN/fetch.png" "$DASH_RUN/dashboard.png"
    log "fetched new image ($size bytes, next $NEXT_HHMM, battery ${BATT:-?}%)"
    # Keep a copy on the USB storage so it survives a restart.
    if userstore_ok; then
        mkdir -p "$DASH_HOME/cache" && cp "$DASH_RUN/dashboard.png" "$DASH_HOME/cache/dashboard.png"
    fi
    return 0
}

power_state
log "update ($MODE): starting (state $PSTATE, wifi $WIFI_BEFORE)"
if clock_on; then
    log "clock: redrawn $(cat "$DASH_RUN/clock_count" 2>/dev/null || echo 0) times since the last update"
    rm -f "$DASH_RUN/clock_count"
fi

# Wi-Fi failures in a row. In the log of 26-29 Dec 2026, restarting Wi-Fi
# while asleep cleared 1 failure in 17, and waking the Kindle as well cleared
# 9 out of 9. So the update after a failure wakes it straight away, at most
# once an hour, and never during WAKE_QUIET (the home screen shows meanwhile,
# and the front light can come on).
FAILS=$(cat "$DASH_RUN/wifi_failures" 2>/dev/null)
case "$FAILS" in '' | *[!0-9]*) FAILS=0 ;; esac
should_wake() {
    local last now
    [ "$MODE" = scheduled ] && [ "$WAKE_TO_RECONNECT" = 1 ] && [ "$FAILS" -ge 1 ] && asleep || return 1
    last=$(cat "$DASH_RUN/last_wake" 2>/dev/null)
    case "$last" in '' | *[!0-9]*) last=0 ;; esac
    now=$(date +%s)
    # A minute ahead, as the timer can start the update that's due when the
    # quiet hours end a little early.
    if in_hours "$WAKE_QUIET" $((now + 60)); then
        log "not waking the Kindle to reconnect until ${WAKE_QUIET#*-}"
        return 1
    fi
    if [ $((now - last)) -lt 3600 ]; then
        hhmm $((last + 3600))
        log "not waking the Kindle to reconnect again until $HHMM"
        return 1
    fi
}

OK=0
WOKE=0
if [ -z "$DASHBOARD_URL" ] || [ -z "$DASHBOARD_TOKEN" ]; then
    log "update ($MODE): DASHBOARD_URL or DASHBOARD_TOKEN missing from config.sh"
else
    if should_wake; then
        log "waking the Kindle to reconnect (Wi-Fi failures in a row: $FAILS)"
        if wake_up; then
            WOKE=1
        else
            power_state
            log "could not wake the Kindle (state $PSTATE)"
        fi
    fi
    if wifi_connect; then
        fetch && OK=1
    else
        NO_NETWORK=1
        log "Wi-Fi did not connect within ${WIFI_TIMEOUT}s ($WIFI_STATE)"
    fi
    if [ "$NO_NETWORK" = 1 ]; then
        echo $((FAILS + 1)) > "$DASH_RUN/wifi_failures"
    else
        rm -f "$DASH_RUN/wifi_failures"
    fi
    if [ "$WOKE" = 1 ]; then
        if back_to_sleep; then
            log "back to sleep after waking to reconnect"
        else
            power_state
            log "could not put the Kindle back to sleep (state $PSTATE)"
        fi
    fi
fi

# Shown on screen while updates keep failing (see draw_offline).
if [ "$OK" = 1 ]; then
    rm -f "$DASH_RUN/offline_since"
elif [ ! -f "$DASH_RUN/offline_since" ]; then
    date +%s > "$DASH_RUN/offline_since"
fi

if asleep; then
    wifi_set 0
    show_dashboard
    set_wake_timer
    # The daemon holds off sleep while we work; let the Kindle sleep again now.
    if [ -f "$DASH_RUN/deferred" ]; then
        rm -f "$DASH_RUN/deferred"
        lipc-set-prop -i com.lab126.powerd deferSuspend 2 2>/dev/null
    fi
else
    [ "$WIFI_BEFORE" = 1 ] || wifi_set 0
fi

if [ "$OK" = 1 ]; then
    hhmm "$(date +%s)"
    echo "OK at $HHMM" > "$DASH_RUN/last_result"
else
    hhmm "$(date +%s)"
    echo "FAILED at $HHMM (see log.txt)" > "$DASH_RUN/last_result"
fi
log "update ($MODE): done"
flush_log
[ "$OK" = 1 ]
