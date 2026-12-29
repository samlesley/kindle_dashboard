# Shared helpers for the Kindle dashboard client. Sourced by daemon.sh,
# update.sh and ctl.sh. Written for the Kindle's BusyBox ash: no bashisms,
# and helpers set global variables instead of echoing, to avoid forking.
# shellcheck disable=SC2034  # those globals are read by the sourcing scripts

DASH_HOME=${DASH_HOME:-/mnt/us/dashboard}   # install folder on the USB storage
DASH_RUN=${DASH_RUN:-/tmp/kindle-dashboard} # working copy and state, in RAM
FBINK=${FBINK:-/mnt/us/libkh/bin/fbink}     # installed by the jailbreak hotfix

# ---------------------------------------------------------------- config

load_config() {
    DASHBOARD_URL=""
    DASHBOARD_TOKEN=""
    SCHEDULE="06:00-10:00=10 10:00-22:00=30 22:00-06:00=120"
    DRAW_DELAY=2
    WIFI_TIMEOUT=60
    FETCH_TIMEOUT=20
    CLOCK=1
    CLOCK_OFF="23:00-06:00"
    WAKE_TO_RECONNECT=1
    WAKE_QUIET="22:00-07:00"
    TICK=30 # seconds between checks while on the sleep screen without deep sleep
    # The working copy is used once running, so the USB storage can be
    # unavailable (e.g. plugged into a computer) without breaking anything.
    if [ -f "$DASH_RUN/config.sh" ]; then
        . "$DASH_RUN/config.sh"
    elif [ -f "$DASH_HOME/config.sh" ]; then
        . "$DASH_HOME/config.sh"
    fi
    CA_BUNDLE="$DASH_RUN/cacert.pem"
    # Where the clock digits and the offline note go (generated from the
    # Worker's layout).
    CLOCK_Y=""
    OFFLINE_Y=""
    NOCLOCK_Y=""
    [ -f "$DASH_RUN/clock/clock.sh" ] && . "$DASH_RUN/clock/clock.sh"
}

# ---------------------------------------------------------------- logging

log() {
    london "$(date +%s)"
    fmt2 "$L_H"; _h=$P2
    fmt2 "$L_MI"; _m=$P2
    fmt2 "$L_S"; _s=$P2
    fmt2 "$L_M"; _mo=$P2
    fmt2 "$L_D"; _d=$P2
    printf '%s-%s-%s %s:%s:%s %s\n' "$L_Y" "$_mo" "$_d" "$_h" "$_m" "$_s" "$*" >> "$DASH_RUN/log.txt"
}

# Move the RAM log onto the USB storage when it is safe to write there.
flush_log() {
    [ -s "$DASH_RUN/log.txt" ] || return 0
    userstore_ok || return 0
    cat "$DASH_RUN/log.txt" >> "$DASH_HOME/log.txt" 2>/dev/null && : > "$DASH_RUN/log.txt"
    # Keep the log to roughly the last 1000 lines.
    if [ "$(wc -l < "$DASH_HOME/log.txt")" -gt 1500 ]; then
        tail -n 1000 "$DASH_HOME/log.txt" > "$DASH_HOME/log.tmp" && mv "$DASH_HOME/log.tmp" "$DASH_HOME/log.txt"
    fi
}

# ---------------------------------------------------------------- time
# All schedule times are Europe/London. The Kindle's clock runs on UTC, so
# the UK offset is worked out here: BST runs from 01:00 UTC on the last
# Sunday in March to 01:00 UTC on the last Sunday in October.

fmt2() { # number -> P2, zero-padded to two digits
    if [ "$1" -lt 10 ]; then P2="0$1"; else P2="$1"; fi
}

days_from_civil() { # year month day -> R, days since 1970-01-01
    local y=$1 m=$2 d=$3 era yoe mp doy doe
    [ "$m" -le 2 ] && y=$((y - 1))
    era=$((y / 400))
    yoe=$((y - era * 400))
    if [ "$m" -gt 2 ]; then mp=$((m - 3)); else mp=$((m + 9)); fi
    doy=$(((153 * mp + 2) / 5 + d - 1))
    doe=$((yoe * 365 + yoe / 4 - yoe / 100 + doy))
    R=$((era * 146097 + doe - 719468))
}

civil_from_days() { # days since 1970-01-01 -> CY CM CD
    local z era doe yoe doy mp
    z=$(($1 + 719468))
    era=$((z / 146097))
    doe=$((z - era * 146097))
    yoe=$(((doe - doe / 1460 + doe / 36524 - doe / 146096) / 365))
    CY=$((yoe + era * 400))
    doy=$((doe - (365 * yoe + yoe / 4 - yoe / 100)))
    mp=$(((5 * doy + 2) / 153))
    CD=$((doy - (153 * mp + 2) / 5 + 1))
    if [ "$mp" -lt 10 ]; then CM=$((mp + 3)); else CM=$((mp - 9)); fi
    [ "$CM" -le 2 ] && CY=$((CY + 1))
}

uk_offset() { # epoch -> OFF, seconds ahead of UTC (0 or 3600)
    local start end
    civil_from_days $(($1 / 86400))
    days_from_civil "$CY" 3 31
    start=$(((R - (R + 4) % 7) * 86400 + 3600))
    days_from_civil "$CY" 10 31
    end=$(((R - (R + 4) % 7) * 86400 + 3600))
    if [ "$1" -ge "$start" ] && [ "$1" -lt "$end" ]; then OFF=3600; else OFF=0; fi
}

london() { # epoch -> L_Y L_M L_D L_H L_MI L_S, and L_MOD (minute of day)
    local t s
    uk_offset "$1"
    t=$(($1 + OFF))
    civil_from_days $((t / 86400))
    L_Y=$CY
    L_M=$CM
    L_D=$CD
    s=$((t % 86400))
    L_H=$((s / 3600))
    L_MI=$((s % 3600 / 60))
    L_S=$((s % 60))
    L_MOD=$((s / 60))
}

hhmm() { # epoch -> HHMM, London time as HH:MM
    london "$1"
    fmt2 "$L_H"; HHMM=$P2
    fmt2 "$L_MI"; HHMM="$HHMM:$P2"
}

# ---------------------------------------------------------------- schedule
# SCHEDULE is a list of "HH:MM-HH:MM=MINUTES" bands. Refreshes happen at
# the start of each band and every MINUTES after, until the band ends.

clock_minutes() { # HH:MM -> R, minutes since midnight
    local h=${1%:*} m=${1#*:}
    case "$h" in ?) h="0$h" ;; esac
    R=$(((1$h - 100) * 60 + (1$m - 100)))
}

in_hours() { # HH:MM-HH:MM epoch -> success if it's within those hours; then HOURS_LEFT, minutes until they end
    local start end
    case "$1" in
        [0-9]:[0-9][0-9]-* | [0-9][0-9]:[0-9][0-9]-*) ;;
        *) return 1 ;;
    esac
    case "${1#*-}" in
        [0-9]:[0-9][0-9] | [0-9][0-9]:[0-9][0-9]) ;;
        *) return 1 ;;
    esac
    clock_minutes "${1%-*}"; start=$R
    clock_minutes "${1#*-}"; end=$R
    london "$2"
    [ $(((L_MOD - start + 1440) % 1440)) -lt $(((end - start + 1440) % 1440)) ] || return 1
    HOURS_LEFT=$(((end - L_MOD + 1440) % 1440))
}

is_slot() { # minute-of-day -> success if a refresh is due then
    local band iv start end off len
    # With the clock on, always refresh at midnight so the date changes with it.
    [ "$1" -eq 0 ] && [ "$CLOCK" = 1 ] && return 0
    for band in $SCHEDULE; do
        iv=${band#*=}
        band=${band%%=*}
        clock_minutes "${band%-*}"; start=$R
        clock_minutes "${band#*-}"; end=$R
        off=$((($1 - start + 1440) % 1440))
        len=$(((end - start + 1440) % 1440))
        [ "$len" -eq 0 ] && len=1440
        if [ "$off" -lt "$len" ]; then
            [ $((off % iv)) -eq 0 ]
            return
        fi
    done
    return 1
}

next_slot() { # epoch -> NEXT_EPOCH and NEXT_HHMM, the next refresh at least a minute away
    local t i=0
    t=$((($1 + 119) / 60 * 60))
    while [ "$i" -lt 1440 ]; do
        london "$t"
        if is_slot "$L_MOD"; then
            NEXT_EPOCH=$t
            hhmm "$t"
            NEXT_HHMM=$HHMM
            return 0
        fi
        t=$((t + 60))
        i=$((i + 1))
    done
    NEXT_EPOCH=$(($1 + 3600))
    hhmm "$NEXT_EPOCH"
    NEXT_HHMM=$HHMM
}

# ---------------------------------------------------------------- device

prop() { # service property -> value on stdout (empty if unavailable)
    lipc-get-prop "$1" "$2" 2>/dev/null
}

userstore_ok() { # the USB storage is mounted on the Kindle (not lent to a computer)
    [ "$(prop com.lab126.volumd userstoreIsAvailable)" = 1 ]
}

power_state() { # -> PSTATE, e.g. active, screenSaver, readyToSuspend
    PSTATE=$(prop com.lab126.powerd state)
    if [ -z "$PSTATE" ]; then
        case "$(prop com.lab126.powerd status)" in
            *"Screen Saver"*) PSTATE=screenSaver ;;
            *"Ready to suspend"*) PSTATE=readyToSuspend ;;
            *Active*) PSTATE=active ;;
            *) PSTATE=unknown ;;
        esac
    fi
}

asleep() { # the sleep screen is showing
    power_state
    case "$PSTATE" in
        active | unknown) return 1 ;;
        *) return 0 ;;
    esac
}

wifi_enabled() { # -> WIFI (1 on, 0 off)
    WIFI=$(prop com.lab126.cmd wirelessEnable)
    [ "$WIFI" = 1 ] || WIFI=0
}

wifi_set() { # 1 or 0
    lipc-set-prop com.lab126.cmd wirelessEnable "$1" 2>/dev/null
}

# Switch Wi-Fi fully off and on again: the Wi-Fi service (wifid) as well as
# the setting, then ask for the network last used. On a Paperwhite 10, Wi-Fi
# once stopped connecting while asleep for ten hours, with the usual on and
# off every update not helping, until the Kindle was woken by hand.
wifi_restart() {
    local net
    lipc-set-prop -i com.lab126.wifid enable 0 2>/dev/null
    wifi_set 0
    sleep 2
    wifi_set 1
    lipc-set-prop -i com.lab126.wifid enable 1 2>/dev/null
    net=$(cat "$DASH_RUN/wifi_network" 2>/dev/null)
    [ -n "$net" ] && lipc-set-prop -s com.lab126.cmd ensureConnection "wifi:$net" 2>/dev/null
}

# Switch Wi-Fi on (restarting it if the last update failed) and wait up to
# WIFI_TIMEOUT seconds for a connection. Success if connected; otherwise
# WIFI_STATE describes the Wi-Fi state, for the log.
wifi_connect() {
    local end net st sw sv
    end=$(($(date +%s) + WIFI_TIMEOUT))
    if [ -f "$DASH_RUN/offline_since" ]; then
        log "restarting Wi-Fi, as the last update failed"
        wifi_restart
    else
        wifi_set 1
    fi
    while [ "$(prop com.lab126.wifid cmState)" != CONNECTED ]; do
        if [ "$(date +%s)" -ge "$end" ]; then
            st=$(prop com.lab126.wifid cmState)
            sw=$(prop com.lab126.cmd wirelessEnable)
            sv=$(prop com.lab126.wifid enable)
            wpa_state
            WIFI_STATE="cmState ${st:-?}, wirelessEnable ${sw:-?}, wifid enable ${sv:-?}, wpa_state ${WPA:-?}"
            return 1
        fi
        sleep 1
    done
    # The network to ask for if Wi-Fi ever needs restarting.
    net=$(prop com.lab126.wifid currentEssid)
    [ -n "$net" ] && printf '%s' "$net" > "$DASH_RUN/wifi_network"
    return 0
}

wpa_state() { # -> WPA, what the Wi-Fi driver's supplicant is doing (empty if unknown)
    WPA=""
    command -v wpa_cli > /dev/null 2>&1 || return 0
    WPA=$(run_with_timeout 3 wpa_cli -i wlan0 status 2>/dev/null | sed -n 's/^wpa_state=//p')
}

# Wake the Kindle as if the power button had been pressed, and put it back
# to sleep afterwards. While asleep, Wi-Fi on a Paperwhite 10 can get stuck
# for hours (cmState NA, restarts not helping), yet it connects within
# seconds once the Kindle is awake. "waking" tells the daemon that the wake
# and the sleep that follows are ours, so it leaves them alone.
wake_up() { # -> success once awake
    local i=0
    : > "$DASH_RUN/waking"
    date +%s > "$DASH_RUN/last_wake" # tried at most once an hour, even if it fails
    lipc-set-prop -i com.lab126.powerd wakeUp 1 2>/dev/null
    while asleep; do
        if [ "$i" -ge 10 ]; then
            rm -f "$DASH_RUN/waking"
            return 1
        fi
        sleep 1
        i=$((i + 1))
    done
}

back_to_sleep() { # -> success once the sleep screen is showing and has finished drawing
    local i=0
    lipc-set-prop -i com.lab126.powerd powerButton 1 2>/dev/null
    until asleep; do
        [ "$i" -ge 10 ] && return 1
        sleep 1
        i=$((i + 1))
    done
    sleep "$DRAW_DELAY"
}

battery() { # -> BATT, percent
    BATT=$(prop com.lab126.powerd battLevel)
    case "$BATT" in
        '' | *[!0-9]*) BATT="" ;;
    esac
}

set_wake_timer() { # arm the RTC wake for the next refresh, or the next clock minute if sooner
    local now next secs tick
    now=$(date +%s)
    next=$(cat "$DASH_RUN/next_epoch" 2>/dev/null)
    case "$next" in '' | *[!0-9]*) next=0 ;; esac
    if [ "$next" -eq 0 ]; then
        next_slot "$now"
        next=$NEXT_EPOCH
        echo "$next" > "$DASH_RUN/next_epoch"
    fi
    # Only an update moves the refresh time on. A refresh that is moments
    # away or has just passed (the Kindle is about to sleep a few seconds
    # after it) gets the shortest wake below, never skipped.
    secs=$((next - now))
    if clock_on; then
        # Wake at the start of the next minute. If that's too close to go to
        # sleep and wake for, show it now, a few seconds early, and wake for
        # the minute after.
        tick=$((now / 60 * 60 + 60))
        if [ $((tick - now)) -lt 20 ]; then
            draw_clock "$tick"
            tick=$((tick + 60))
        fi
        # Once the clock is off for the night there's nothing to redraw until
        # it comes back.
        if clock_is_off && clock_hidden "$tick"; then
            tick=$((tick + HIDDEN_MINS * 60))
        fi
        if [ "$tick" -lt "$next" ]; then
            # Just the clock: that's every minute, so not logged.
            lipc-set-prop -i com.lab126.powerd rtcWakeup $((tick - now)) 2>/dev/null
            return 0
        fi
        [ "$secs" -lt 20 ] && secs=20
    else
        [ "$secs" -lt 60 ] && secs=60
    fi
    lipc-set-prop -i com.lab126.powerd rtcWakeup "$secs" 2>/dev/null
    hhmm "$next"
    log "wake timer set for $HHMM (${secs}s)"
}

draw_image() { # show the latest dashboard image full screen; fails if there is none
    local img="$DASH_RUN/dashboard.png"
    [ -s "$img" ] || return 1
    if [ -x "$FBINK" ] && "$FBINK" -q -c -f -g file="$img" >/dev/null 2>&1; then
        return 0
    fi
    eips -f -g "$img" >/dev/null 2>&1
}

show_dashboard() { # [epoch] -> the latest image, with the clock brought up to that time (default now)
    draw_image || return 1
    draw_offline
    clock_on || return 0
    echo "- - - -" > "$DASH_RUN/clock_shown"
    draw_clock "$1"
}

# ---------------------------------------------------------------- clock
# With CLOCK=1 the time in the top right is kept current between fetches,
# without Wi-Fi: the Kindle wakes each minute and pastes in the digits that
# changed. The digit images in clock/ are cut from the dashboard by the
# Worker (`npm run clock`), so they match it exactly. "clock_shown" holds the
# digits on screen, and exists only while our dashboard is showing.
#
# During CLOCK_OFF (overnight) the time and its TIME label are painted over in
# black instead, so no old time is left showing, and the Kindle only wakes for
# refreshes. "clock_shown" then holds "off".

clock_on() {
    [ "$CLOCK" = 1 ] && [ -n "$CLOCK_Y" ] && [ -s "$DASH_RUN/clock/0.png" ]
}

clock_hidden() { # epoch -> success if that's within CLOCK_OFF; then HIDDEN_MINS, minutes until it ends
    [ -n "$NOCLOCK_Y" ] && [ -s "$DASH_RUN/clock/noclock.png" ] && in_hours "$CLOCK_OFF" "$1" || return 1
    HIDDEN_MINS=$HOURS_LEFT
}

clock_is_off() { # the clock has been painted over
    [ "$(cat "$DASH_RUN/clock_shown" 2>/dev/null)" = off ]
}

hide_clock() { # paint over the time, and the TIME label unless the offline note has replaced it
    clock_is_off && return 0
    # If it fails to draw, it's tried again next time.
    draw_at "$DASH_RUN/clock/noclock.png" "$NOCLOCK_X" "$NOCLOCK_Y" || return 0
    if [ ! -f "$DASH_RUN/offline_since" ]; then
        draw_at "$DASH_RUN/clock/notime.png" "$NOTIME_X" "$NOTIME_Y" || return 0
    fi
    [ -f "$DASH_RUN/clock_shown" ] && echo off > "$DASH_RUN/clock_shown"
    log "clock: off until ${CLOCK_OFF#*-}"
}

draw_at() { # image x y -> paste a small image at that position
    if [ -x "$FBINK" ] && "$FBINK" -q -g file="$1",x="$2",y="$3" >/dev/null 2>&1; then
        return 0
    fi
    eips -g "$1" -x "$2" -y "$3" >/dev/null 2>&1
}

draw_digit() { # digit x -> paste one clock digit at that position
    draw_at "$DASH_RUN/clock/$1.png" "$2" "$CLOCK_Y"
}

draw_clock() { # [epoch] -> show that time (default now) on the dashboard's clock
    local s1 s2 s3 s4 w1 w2 w3 w4
    clock_on && [ -f "$DASH_RUN/clock_shown" ] || return 0
    set -- "${1:-$(date +%s)}"
    if clock_hidden "$1"; then
        hide_clock
        return 0
    elif clock_is_off; then
        # Back on: the whole screen again, for the label and the colon.
        show_dashboard "$1"
        return 0
    fi
    london "$1"
    w1=$((L_H / 10)) w2=$((L_H % 10)) w3=$((L_MI / 10)) w4=$((L_MI % 10))
    read -r s1 s2 s3 s4 < "$DASH_RUN/clock_shown"
    [ "$w1$w2$w3$w4" = "$s1$s2$s3$s4" ] && return 0
    # A digit that fails to draw is marked "-", so it's tried again next time.
    [ "$w1" = "$s1" ] || draw_digit "$w1" "$CLOCK_X1" || w1=-
    [ "$w2" = "$s2" ] || draw_digit "$w2" "$CLOCK_X2" || w2=-
    [ "$w3" = "$s3" ] || draw_digit "$w3" "$CLOCK_X3" || w3=-
    [ "$w4" = "$s4" ] || draw_digit "$w4" "$CLOCK_X4" || w4=-
    # Unless woken to read meanwhile (then it stays gone).
    [ -f "$DASH_RUN/clock_shown" ] && echo "$w1 $w2 $w3 $w4" > "$DASH_RUN/clock_shown"
    echo $(($(cat "$DASH_RUN/clock_count" 2>/dev/null || echo 0) + 1)) > "$DASH_RUN/clock_count"
}

# ---------------------------------------------------------------- offline note
# While updates fail, "OFFLINE SINCE HH:MM" replaces the TIME label above the
# clock, so a dashboard that has stopped updating doesn't look current just
# because the clock still ticks. "offline_since" holds the time of the first
# failure (update.sh keeps it); the next successful update redraws the whole
# screen without the note. Its images are made by the Worker like the digits.

# shellcheck disable=SC2153  # OFFLINE_X* come from clock/clock.sh
draw_offline() {
    local since
    since=$(cat "$DASH_RUN/offline_since" 2>/dev/null)
    case "$since" in '' | *[!0-9]*) return 0 ;; esac
    [ -n "$OFFLINE_Y" ] && [ -s "$DASH_RUN/clock/offline.png" ] || return 0
    london "$since"
    draw_at "$DASH_RUN/clock/offline.png" "$OFFLINE_X" "$OFFLINE_Y"
    draw_at "$DASH_RUN/clock/offline$((L_H / 10)).png" "$OFFLINE_X1" "$OFFLINE_Y"
    draw_at "$DASH_RUN/clock/offline$((L_H % 10)).png" "$OFFLINE_X2" "$OFFLINE_Y"
    draw_at "$DASH_RUN/clock/offline$((L_MI / 10)).png" "$OFFLINE_X3" "$OFFLINE_Y"
    draw_at "$DASH_RUN/clock/offline$((L_MI % 10)).png" "$OFFLINE_X4" "$OFFLINE_Y"
}

run_with_timeout() { # seconds command... -> the command's status, or 124 if it overran
    local limit=$1 i=0 pid
    shift
    "$@" &
    pid=$!
    while kill -0 "$pid" 2>/dev/null; do
        if [ "$i" -ge "$limit" ]; then
            kill -KILL "$pid" 2>/dev/null
            wait "$pid" 2>/dev/null
            return 124
        fi
        sleep 1
        i=$((i + 1))
    done
    wait "$pid"
}

update_running() {
    [ -d "$DASH_RUN/lock" ] && kill -0 "$(cat "$DASH_RUN/lock/pid" 2>/dev/null)" 2>/dev/null
}

due() { # [early-seconds] -> success if the next refresh time has (nearly) arrived
    local now next
    now=$(date +%s)
    next=$(cat "$DASH_RUN/next_epoch" 2>/dev/null)
    case "$next" in '' | *[!0-9]*) return 0 ;; esac
    [ "$now" -ge $((next - ${1:-60})) ]
}
