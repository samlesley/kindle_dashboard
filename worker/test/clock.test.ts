import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
import { clockFiles } from "../src/clock";
import { loadConfig } from "../src/config";
import { gatherDashboard, type DashboardModel } from "../src/dashboard";
import { clockBlanks, clockCells, drawClockDigit, drawDashboard, drawOfflineDigit, drawOfflineNote, offlineNote, WIDTH } from "../src/layout";
import { loadFont } from "../src/render";
import { londonTime } from "../src/time";
import { fixtureFetch, SAMPLE_TIME } from "../scripts/fixtures";

const font = loadFont(readFileSync(new URL("../fonts/VT323-Regular.ttf", import.meta.url)));
const FOOTER_RULE = 1398; // the footer below it also shows the update time

async function model(): Promise<DashboardModel> {
  return gatherDashboard(loadConfig({}), { fetch: fixtureFetch() }, SAMPLE_TIME, { battery: "82", next: "06:54" });
}

function render(m: DashboardModel, hhmm: string, offlineSince?: string): Uint8Array {
  const [h, mi] = hhmm.split(":").map(Number);
  const now = { ...londonTime(SAMPLE_TIME), hour: h, minute: mi, minutes: h * 60 + mi, hhmm };
  return drawDashboard(font, { ...m, now, offlineSince }).data.slice(); // the frame buffer is reused, so copy it
}

/** Paste an image (a canvas's pixels) at x, y, as FBInk does on the Kindle. */
function paste(px: Uint8Array, img: { width: number; height: number; data: Uint8Array }, x: number, y: number): void {
  for (let row = 0; row < img.height; row++) {
    px.set(img.data.subarray(row * img.width, (row + 1) * img.width), (y + row) * WIDTH + x);
  }
}

/** What the Kindle does: paste one digit image per cell of HH:MM. */
function pasteClock(px: Uint8Array, hhmm: string): void {
  const cells = clockCells(font);
  hhmm.replace(":", "").split("").forEach((ch, i) => {
    const digit = drawClockDigit(font, Number(ch)).data;
    for (let y = 0; y < cells.height; y++) {
      const row = (cells.top + y) * WIDTH + cells.xs[i];
      px.set(digit.subarray(y * cells.width, (y + 1) * cells.width), row);
    }
  });
}

describe("clock digits for the Kindle", () => {
  it("pasting them gives exactly the dashboard the Worker would draw at that time", async () => {
    const m = await model();
    const shown = render(m, "06:44");
    for (const later of ["06:45", "13:57", "20:08", "09:59", "00:00", "23:11"]) {
      const pasted = shown.slice();
      pasteClock(pasted, later);
      const expected = render(m, later);
      const end = FOOTER_RULE * WIDTH;
      expect(Buffer.from(pasted.subarray(0, end)).equals(Buffer.from(expected.subarray(0, end))), later).toBe(true);
    }
  });

  it("the offline note pasted over TIME gives exactly the dashboard drawn with it", async () => {
    const m = await model();
    const note = offlineNote(font);
    for (const since of ["07:30", "00:00", "23:59", "18:46"]) {
      const pasted = render(m, "06:44");
      paste(pasted, drawOfflineNote(font), note.left, note.top);
      since.replace(":", "").split("").forEach((ch, i) => paste(pasted, drawOfflineDigit(font, Number(ch)), note.xs[i], note.top));
      expect(Buffer.from(pasted).equals(Buffer.from(render(m, "06:44", since))), since).toBe(true);
    }
  });

  it("the night-time boxes leave nothing of the clock or its label", async () => {
    const m = await model();
    const { time, label } = clockBlanks(font);
    const box = (b: typeof time) => ({ width: b.width, height: b.height, data: new Uint8Array(b.width * b.height) });
    const blanked = (hhmm: string) => {
      const px = render(m, hhmm);
      paste(px, box(time), time.left, time.top);
      paste(px, box(label), label.left, label.top);
      return px;
    };
    const px = blanked("20:58");
    // The right half of the black band, away from its edges, is all black...
    for (let y = 66; y < 188; y++) {
      expect(px.subarray(y * WIDTH + 600, y * WIDTH + 1026).every((v) => v === 0), `row ${y}`).toBe(true);
    }
    // ...and nothing outside the boxes changed.
    const before = render(m, "20:58");
    const inside = (b: typeof time, x: number, y: number) => x >= b.left && x < b.left + b.width && y >= b.top && y < b.top + b.height;
    let changed = 0;
    px.forEach((v, i) => {
      if (v !== before[i] && !inside(time, i % WIDTH, Math.floor(i / WIDTH)) && !inside(label, i % WIDTH, Math.floor(i / WIDTH))) changed++;
    });
    expect(changed).toBe(0);
  });

  it("the offline note stays clear of the clock digits", () => {
    const note = offlineNote(font);
    const cells = clockCells(font);
    expect(note.top + note.height).toBeLessThanOrEqual(cells.top);
  });

  it("are up to date in kindle/dashboard/clock (run `npm run clock` if not)", () => {
    for (const [name, data] of clockFiles(font)) {
      const committed = readFileSync(new URL(`../../kindle/dashboard/clock/${name}`, import.meta.url));
      const fresh = typeof data === "string" ? Buffer.from(data) : Buffer.from(data);
      expect(committed.equals(fresh), name).toBe(true);
    }
  });
});
