# shellcheck disable=SC2034  # read by lib.sh
# Kindle dashboard settings. Copy this file to config.sh in the same folder
# and fill in the two values below. After changing config.sh, tap
# "Dashboard: Start" again so the change takes effect.

# Your Worker's address, as printed by `npx wrangler deploy`. Nothing after it.
DASHBOARD_URL="https://kindle-dashboard.YOUR-SUBDOMAIN.workers.dev/"

# The ACCESS_TOKEN you stored with `npx wrangler secret put ACCESS_TOKEN`.
DASHBOARD_TOKEN=""

# Refresh times (UK time, clock changes handled): "START-END=MINUTES" bands.
# Default: every 10 min 06:00-10:00, every 30 min 10:00-22:00, every 2 h overnight.
SCHEDULE="06:00-10:00=10 10:00-22:00=30 22:00-06:00=120"

# Keep the time in the top right current: 1 on, 0 off. The Kindle wakes
# briefly each minute to redraw it, without Wi-Fi. With it off, the time
# there is the time of the last update.
CLOCK=1

# Hours to take the clock off the screen, to save battery: no time shows, and
# the Kindle wakes only for refreshes. "" keeps the clock on all night.
CLOCK_OFF="23:00-06:00"

# Seconds to wait after the Kindle goes to sleep before drawing the dashboard,
# so the normal sleep screen has finished. Raise it if the normal sleep screen
# ends up on top.
DRAW_DELAY=2

# If Wi-Fi gets stuck while the Kindle sleeps, the update after a failed one
# wakes the Kindle briefly to reconnect, then puts it back to sleep: 1 on, 0 off.
# The home screen shows for up to a minute while it does, at most once an hour.
WAKE_TO_RECONNECT=1

# Hours when it must never do that, so the screen doesn't light up at night.
# Stuck Wi-Fi then waits until they end. "" allows it at any time.
WAKE_QUIET="22:00-07:00"

# Give up on Wi-Fi or the download after this many seconds (keeps wakes short).
WIFI_TIMEOUT=60
FETCH_TIMEOUT=20
