# Kindle dashboard: Cloudflare Worker

Returns a freshly drawn 1072×1448, 8-bit greyscale PNG on every request: the
next three trains from Alexandra Parade towards Queen St / Partick, today's
weather, the day's training from your training plan, the BBC top story, and a footer showing when it was drawn, the
Kindle's next refresh time and its battery level. The time in the top right is
kept current by the Kindle between fetches (see [The clock](#the-clock)). The layout follows [`docs/mockup.png`](../docs/mockup.png).

| Normal | Delayed | Cancelled | Upstreams down |
| --- | --- | --- | --- |
| ![](preview/normal.png) | ![](preview/delayed.png) | ![](preview/cancelled.png) | ![](preview/unavailable.png) |

## How the image is drawn

Workers have no canvas, no native graphics libraries and, on the free plan,
only **10 ms of CPU per request**. The usual options don't fit:

- **Satori + resvg-wasm** (what `@vercel/og` uses) ships about 2 MB of
  WebAssembly. It also renders through SVG to an RGBA PNG, which would need
  converting to greyscale afterwards. Typical renders take tens to hundreds
  of ms of CPU.
- **Browser Rendering** (headless Chrome) is slow and costs extra.
- **Pre-rendered bitmap fonts** would work, but would not use the font file itself.

So the Worker draws the image itself in plain TypeScript, with no
dependencies (bundle: 61 KB gzipped):

1. **Font:** `fonts/VT323-Regular.ttf` (SIL OFL 1.1, licence in
   `fonts/OFL.txt`) is bundled as a binary module. A small TrueType reader
   (`src/render/ttf.ts`) reads the glyph outlines.
2. **Glyphs:** an anti-aliased scanline rasteriser (`src/render/raster.ts`)
   turns each outline into a coverage mask, cached per size.
3. **Layout:** text, rules, boxes and reversed-out panels are drawn into a
   one-byte-per-pixel buffer (`src/layout.ts`, `src/render/canvas.ts`).
4. **PNG:** `src/render/png.ts` writes an 8-bit greyscale PNG (colour type 0,
   which `eips -g` displays directly). Instead of zlib, it uses a small deflate
   encoder made for this kind of image. Blank rows, solid rows and rows
   identical to the row above are written in one step, and only the rest are
   scanned. zlib took 20–40 ms per frame; this takes about 5 ms and gives a
   100–130 KB file.

At startup the Worker parses the font, rasterises every glyph it can need and
renders one sample frame. Startup has its own time limit, separate from the
per-request CPU limit.

**CPU figures** (measured locally on Node/V8; Cloudflare's machines will
differ): about 7–8 ms per request once the isolate is warm, and about 20 ms
for the first request after a fresh start. The free plan allows an
occasional overrun of the 10 ms limit, but not consistent ones. After deploying, check CPU time under
**Workers & Pages → kindle-dashboard → Logs** (observability is switched
on in `wrangler.toml`). If you see `Error 1102 Worker exceeded resource limits`,
either move to Workers Paid ($5/month, 30 s CPU limit) or live with it: the
Kindle keeps its last image when a fetch fails.

## Image URL

```
https://kindle-dashboard.<your-subdomain>.workers.dev/?k=<ACCESS_TOKEN>&batt=<0-100>&next=<HH:MM>
```

| Parameter | Meaning |
| --- | --- |
| `k` | Required. Must match the `ACCESS_TOKEN` secret, otherwise the response is `403`. |
| `batt` | Battery %, shown in the footer (`BATT 82%`). Optional. |
| `next` | Next refresh time, shown in the footer (`NEXT 06:54`). Optional. |
| `mock` | `normal`, `delayed` or `cancelled`. Overrides `MOCK_SCENARIO` while trains are in mock mode. |
| `message` | `show` shows a message now even if today's roll says no; `birthday` shows the birthday card. For checking how they look (see [Messages](#messages-and-the-birthday-card)). |
| `format=json` | Returns the data behind the image instead of the PNG, for debugging. |

The footer also shows when the image was drawn (`UPDATED 06:44`).

Responses are `image/png` with `cache-control: no-store`. If an upstream API
fails, its section is marked as unavailable and the rest is drawn as normal
(the status is still `200`). Only a failure to draw the image at all returns
`500`, so the Kindle can keep its previous image.

## The clock

The top right shows the current time. The Worker draws it as at the moment of
the request. Between fetches the Kindle keeps it current without Wi-Fi: each
minute it pastes in the digits that changed, from ten small images in
[`kindle/dashboard/clock/`](../kindle/dashboard/clock). Each image is cut from
the dashboard exactly as the Worker draws that digit, and `clock.sh` there
records where the digits go.

The same folder holds the note the Kindle shows while its updates fail:
`OFFLINE SINCE HH:MM` in a white box in place of the `TIME` label
(`offline.png`, plus smaller digits `offline0.png`-`offline9.png`). The Worker
never draws it itself; `offlineSince` in the dashboard model exists so the
tests can check the images.

If you change the clock's or the label's font, size or position in
`src/layout.ts`, run `npm run clock` to remake those files, then reinstall them
on the Kindle. `test/clock.test.ts` checks three things: pasting the images
gives exactly the image the Worker would draw at that time (or with that
note), the note stays clear of the clock digits, and the files in the
repository are up to date.

## Preview locally

Needs Node.js 22 or later (Wrangler requires it).

```sh
cd worker
npm install
npm run preview        # writes preview/normal.png, delayed.png, cancelled.png, unavailable.png,
                       # message.png and birthday.png
```

The preview uses offline sample data (Fri 09 Oct, 06:44, the same numbers as
the mockup). `npm run preview:live` instead fetches real Open-Meteo and BBC
data for the current time and writes `preview/live.png`. Trains stay mock
unless `RDM_KEY` is set in your shell.

To run the actual Worker locally: copy `.dev.vars.example` to `.dev.vars`,
choose any local test token, run `npm run dev`, then open
`http://localhost:8787/?k=<that token>&batt=82&next=06:54`.

Tests and type checks: `npm test` and `npm run typecheck`.

## Deploy

Things to do by hand (on your own computer, with Node.js 22 or later installed):

Already deployed once? To deploy a later change, run `git pull` in
`kindle_dashboard`, then `npm install` and `npx wrangler deploy` in `worker/`.
Secrets you set earlier stay in place. The first time, follow these steps:

1. Get the code and install dependencies:
   ```sh
   git clone https://github.com/samlesley/kindle_dashboard.git
   cd kindle_dashboard/worker
   npm install
   ```
2. Log in to Cloudflare: `npx wrangler login` (opens a browser).
3. Deploy: `npx wrangler deploy`. On the first deploy, Wrangler creates the
   `CACHE` KV namespace and writes its id back into `wrangler.toml`. If it asks,
   choose to create a new namespace. Commit the updated `wrangler.toml` if you like;
   the namespace stays linked either way. The output ends with your URL,
   `https://kindle-dashboard.<your-subdomain>.workers.dev`.
4. Make an access token on your own machine and keep it somewhere safe, for example with
   `node -e "console.log(require('crypto').randomBytes(24).toString('hex'))"`.
5. Store it as a secret: `npx wrangler secret put ACCESS_TOKEN`, then paste
   the token when Wrangler prompts for it. Until this is set, every request gets `403`.
6. Check it in a browser: open
   `https://kindle-dashboard.<your-subdomain>.workers.dev/?k=<token>&batt=82&next=06:54`.
   You should see the dashboard with mock trains (top right says `MOCK TRAINS`).

For the training section (its repository is private, so the Worker needs a
read-only token):

1. On GitHub, go to **Settings → Developer settings → Personal access tokens →
   Fine-grained tokens → Generate new token**. Choose **Only select
   repositories** and pick `training`. Under **Repository permissions**, set
   **Contents** to **Read-only**, and leave everything else as it is. Pick an
   expiry date you'll remember (GitHub emails you before it runs out).
2. Store it: `npx wrangler secret put GITHUB_TOKEN`, then paste the token.
   No redeploy is needed for a secret.
3. Check `…/?k=<token>&format=json`: `training.ok` should be `true` and
   `training.data.sessions` should list today's sessions. `GITHUB TOKEN CAN'T
   READ PLAN_REPO` means the token wasn't given access to the repository (or
   `PLAN_REPO` is misspelt); `GITHUB HTTP 401` means the token is wrong or has
   expired. Either way the screen shows the reason after `TODAY'S TRAINING`.

When Rail Data Marketplace approves your account:

7. On raildata.org.uk, subscribe to the **Live Departure Board** product.
   On its **Specification** tab, copy the consumer key, and check that the
   endpoint URL matches `LDB_URL` in `wrangler.toml` (everything before
   `/{crs}`). If the URL differs, update `LDB_URL`.
8. Store the key: `npx wrangler secret put RDM_KEY`, then paste the key when prompted.
9. Run `npx wrangler deploy`. (`LIVE_TRAINS` is already `"true"` in `wrangler.toml`;
   until `RDM_KEY` is set, the Worker uses mock trains.)
10. Check `…/?k=<token>&format=json`: `trainSource` should be `"live"` and
    `trains.ok` should be `true`. Top right of the image now says `NRE DARWIN`.

Secrets live only in Cloudflare (and in your local `.dev.vars`, which git
ignores). Neither is ever written to `wrangler.toml`.

## Configuration (`wrangler.toml` `[vars]`)

| Variable | Default | |
| --- | --- | --- |
| `LAT`, `LON` | `55.8637`, `-4.2107` | Forecast location (Alexandra Parade station). |
| `STATION_CRS` | `AXP` | Alexandra Parade. |
| `STATION_NAME` | `ALEXANDRA PARADE` | Shown in the departures heading. |
| `FILTER_CRS` | `PTK` | Only services calling at Partick. |
| `HEADING_TO` | `QUEEN ST / PARTICK` | Shown after the station name. |
| `WALK_MINUTES` | `4` | Shown in the heading (`WALK 4 MIN`). |
| `LEAVE_BY_MINUTES` | `5` | Leave-by = scheduled time − this. It stays put when a train runs late. |
| `LIVE_TRAINS` | `true` | `true` uses live data, but only when `RDM_KEY` is set. Otherwise, or when `false`, mock data is used. |
| `MOCK_SCENARIO` | `normal` | `normal`, `delayed` or `cancelled`. |
| `LDB_URL` | `https://api1.raildata.org.uk/1010-live-departure-board-dep1_2/LDBWS/api/20220120/GetDepartureBoard` | Live Departure Board endpoint, without `/{crs}`. |
| `RAIN_CHANCE_PCT` | `50` | Rain warning threshold… |
| `RAIN_FROM_HOUR`, `RAIN_TO_HOUR` | `7`, `22` | …within these hours (inclusive). |
| `COLD_BELOW_C` | `3` | `WRAP UP WARM.` when the low is below this (`BALTIC, WRAP UP.` below 0°). |
| `HOT_ABOVE_C` | `22` | `TAKE WATER.` when the high is above this (`TAPS AFF. TAKE WATER.` with no rain warning). |
| `EVENING_FROM` | `15:00` | The box under the strip switches to this evening… |
| `TOMORROW_FROM` | `18:30` | …and then to tomorrow. |
| `SHOW_HEADLINE` | `true` | `false` hides the BBC line. |
| `PLAN_REPO` | `samlesley/training` | GitHub repository holding the training plan. Empty hides the training section. |
| `PLAN_BRANCH` | `main` | Branch to read it from. |
| `PLAN_DIR` | `training-hq/plan/weeks` | Folder of weekly plan files, one per ISO week (`2026-W48.md`). |
| `MESSAGES_FILE` | `messages.md` | The messages file in `PLAN_REPO` (see [Messages](#messages-and-the-birthday-card)). Empty switches messages off. |

Secrets: `ACCESS_TOKEN` (required), `RDM_KEY` (for live trains), `GITHUB_TOKEN`
(for the training plan and messages, because their repository is private).

## What each section shows

**Trains.** The Worker asks the Live Departure Board for Alexandra Parade with
`filterCrs=PTK&filterType=to`, so only services calling at Partick come back.
It also drops any service whose calling points show it doesn't call there;
the mock relies on that check. It shows the first three trains that haven't
left yet. One request only reaches two hours ahead, so when that gives fewer
than three trains the Worker asks again for the two hours after that
(`timeOffset=119`), and shows the next train even when it's up to 4 hours away.
Beyond that the rows say `NAE TRAINS IN THE NEXT 4 HOURS`, or `NAE MAIR TRAINS
IN THE NEXT 4 HOURS` after the last one (the API can't look
further), so late at night the first morning train appears from the 02:00 or
04:00 refresh. A train stays until the minute after its scheduled time, or after its
expected time if it's running late. Cancelled trains, and "Delayed" ones with
no estimate, go after their scheduled time. Each row shows:

- the scheduled time;
- the status: `ON TIME`, `EXP hh:mm` (boxed if late), `DELAYED` (boxed) or
  `CANCELLED` (reversed out);
- leave-by: the scheduled time minus `LEAVE_BY_MINUTES` (5). It doesn't move
  when a train runs late, since a delay can shrink again. `--:--` when cancelled;
- the destination underneath.

A service message (`INFO`) appears only when the feed includes one. It takes
space from the rows and is cut to two lines. The mock board runs trains
half-hourly each way all day: towards Milngavie at :26 and :56, and towards
Springburn at :11 and :41. The Springburn trains are there to be filtered out.

**Weather** (Open-Meteo, cached 3 h in KV; if a refresh fails, the last
forecast is kept for up to 24 h and the heading says `AS OF hh:mm`):

- The boxes cover today only. High and low are for the whole day
  (midnight to midnight). Rain total and window, and peak gusts, are for
  what is still to come today.
- The summary line looks 18 hours ahead.
- The hourly strip starts with `NOW`, then every 3 hours on the 00/03/06…
  grid. Each gauge segment is 20% chance of rain.
- The box under the strip always has one line, which moves on through the day:

  | From | Shows | Covers |
  | --- | --- | --- |
  | Midnight | `TODAY: …` | the rest of today (after midnight, the new day) |
  | 15:00 | `THIS EVENING: …` | now until midnight |
  | 18:30 | `TOMORROW: …` | the whole of tomorrow |

  Each line gives the usual weather between 07:00 and 22:00, the low and high,
  then rain (or `DRY.`), then `WRAP UP WARM.` if the low is below 3°
  (`BALTIC, WRAP UP.` below 0°) or `TAKE WATER.` if the high is above 22°
  (`TAPS AFF. TAKE WATER.` with no rain warning). Rain counts when its chance is ≥ 50%
  between 07:00 and 22:00. When most hours are wet, the rain warning leads
  instead of the usual weather. For example:
  - `TODAY: CLOUDY, 7° TO 13°. RAIN FROM 15:00, PEAK 18:00. TAKE A BROLLY.`
  - `THIS EVENING: 8° TO 13°. RAIN NOW, PEAK 18:00. TAKE A BROLLY.`
  - `TOMORROW: PARTLY CLOUDY, 1° TO 9°. DRY. WRAP UP WARM.`

**Training** (GitHub, cached 30 min; if a refresh fails, the last copy is
kept for up to a week): one line under the weather, `TODAY'S TRAINING` and
the day's sessions in a few words. From `TOMORROW_FROM` (18:30) it shows
`TOMORROW'S TRAINING`, as the weather box does, and goes back to today's at
midnight. For example:

| Plan says | Line shows |
| --- | --- |
| easy, 8 km, "8 km easy at 5:00 to 5:10" | `EASY 8 KM AT 5:00/KM` |
| long, 14 km, "14 km easy at 4:50 to 5:05" | `LONG RUN 14 KM AT 4:50/KM` |
| club, 12 km | `CLUB SESSION 12 KM` |
| session "6x2 min, short and sharp", 8.5 km | `SESSION 8.5 KM: 6X2 MIN AT 3:10/KM` |
| race "West District Championships" | `RACE: WEST DISTRICT CHAMPIONSHIPS` |
| a run and a gym session | `EASY 6 KM AT 5:00/KM + STRIDES + GYM` |

The pace is the quickest one the prescription gives, ignoring the warm-up
and jog home. Gym sessions are just `GYM`: the details are in the training
app. A long line steps down a font size or two before it's cut short. A day
with nothing planned says `REST DAY`, and a week with no file yet says `NAE
PLAN FOR WEEK 51 YET`. Only the YAML front matter's `sessions` list is read
(`date`, `kind`, `title`, `target_km`, `prescription`).

**Headline:** the first `<item>` title from `feeds.bbci.co.uk/news/rss.xml`,
cached for 30 minutes. It wraps onto two lines when there's room.

**Times:** all times are Europe/London, with BST handled automatically.

## Messages and the birthday card

| Message | Birthday card |
| --- | --- |
| ![](preview/message.png) | ![](preview/birthday.png) |

Now and then a short message shows between the first and second trains,
between two small hearts. The messages are in `MESSAGES_FILE` in the
private training repository, so they never appear in this public one, and
editing them needs no redeploy (changes show within half an hour):

```markdown
chance: 40%

## 08:00-11:00
- good morning
- hello

## 21:00-24:00
- sleep well

## 14 feb
- happy valentines day

## birthday 1 apr
- happy birthday
- a line under the picture
```

- **`## HH:MM-HH:MM`** is a time window. Each window gets one roll a day, with
  the `chance` given (40% if left out). If it comes up, one of its lines
  shows from the first refresh in the window until the window ends, the same
  on every refresh. A window can run past midnight (`22:00-02:00`). A window
  never shows the same line twice in a row.
- **`## 14 feb`** shows its line all day, every year, in place of the windows.
- **`## birthday 12 jun`** replaces the whole screen for the day with a card:
  bunting, balloons, cake and a calico cat in a party hat. The first line is
  the title. Any further lines take turns underneath through the day. The
  date and time band stays, because the Kindle pastes the clock into it.
- Lines are drawn as written, in lowercase if written that way (the rest of
  the dashboard is upper case). Anything that isn't a heading, a `- ` line or
  `chance:` is ignored.

Nothing is stored: the date and the window decide whether a message shows
and which one. If the file can't be read, no message shows and the rest of
the screen is drawn as normal. Rows squeezed by a message (and a service
message) get smaller text.

The card's picture is `assets/birthday-cat.svg`. After editing it, run `npm
run art` to remake `assets/birthday-cat.bin`, the greyscale copy the Worker
draws (this needs Playwright and Chromium; see `scripts/art.ts`). The card
takes about 12 ms of CPU to draw, a little over the free plan's 10 ms, but
only on that one day.

## Files

```
src/index.ts          Worker entry: loads the font, warms up, handles requests
src/handler.ts        token check, query parameters, PNG / JSON response
src/dashboard.ts      gathers trains, weather, headline, messages; each can fail alone
src/trains/ldb.ts     Live Departure Board client and row selection
src/trains/mock.ts    sample boards (normal / delayed / cancelled)
src/weather.ts        Open-Meteo client, summary, boxes, strip, outlook
src/headline.ts       BBC RSS
src/training.ts       training plan: GitHub fetch, front matter reader, the day's line
src/messages.ts       messages file reader, the daily rolls, the birthday card
src/cache.ts          memory → KV (or Cache API) read-through cache
src/layout.ts         all positions and sizes
src/clock.ts          clock digit and offline note images and positions for the Kindle
src/render/*          TrueType reader, rasteriser, canvas, PNG encoder, pictures, warm-up
scripts/preview.ts    npm run preview
scripts/clock.ts      npm run clock: writes kindle/dashboard/clock/
scripts/art.ts        npm run art: assets/birthday-cat.svg -> .bin
assets/               the birthday card's picture
scripts/fixtures.ts   offline sample data (also used by tests)
```
