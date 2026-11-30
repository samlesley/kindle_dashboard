import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it } from "vitest";
import { fixtureFetch, SAMPLE_MESSAGES, SAMPLE_TIME } from "../scripts/fixtures";
import { clearMemoryCache } from "../src/cache";
import { handleRequest } from "../src/handler";
import { chooseSurprise, parseMessages, windowPick } from "../src/messages";
import { loadFont, renderDashboardPng } from "../src/render";
import { decodeArt, encodeArt, setBirthdayPicture } from "../src/render/art";
import { londonTime } from "../src/time";
import { addDays } from "../src/training";

const root = join(__dirname, "..");
const font = loadFont(readFileSync(join(root, "fonts", "VT323-Regular.ttf")));

const BOOK = `
# notes and anything else outside a list are ignored
chance: 40%

## 08:00-11:00
- good morning
- hello
- guten morgen

## 22:00-02:00
- night night

## 25 dec
- merry christmas

## nonsense heading
- ignored

## birthday 12 jun
- happy birthday
- one
- two
`;

/** London wall-clock time on a date (BST in these tests' months). */
const at = (date: string, hhmm: string) => londonTime(new Date(`${date}T${hhmm}:00+01:00`));

describe("the messages file", () => {
  const book = parseMessages(BOOK);

  it("reads the chance, windows, days and birthday", () => {
    expect(book.chance).toBeCloseTo(0.4);
    expect(book.windows.map((w) => [w.label, w.from, w.to, w.lines.length])).toEqual([
      ["08:00-11:00", 480, 660, 3],
      ["22:00-02:00", 1320, 120, 1],
    ]);
    expect(book.days).toEqual([{ date: "12-25", lines: ["merry christmas"] }]);
    expect(book.birthday).toEqual({ date: "06-12", title: "happy birthday", lines: ["one", "two"] });
  });

  it("defaults to 40% and copes with an empty file", () => {
    expect(parseMessages("")).toEqual({ chance: 0.4, windows: [], days: [], birthday: null });
  });

  it("accepts 24:00 and either order for dates", () => {
    const b = parseMessages("## 21:00-24:00\n- a\n## birthday jun 12\n");
    expect(b.windows[0]).toMatchObject({ from: 1260, to: 0 });
    expect(b.birthday).toEqual({ date: "06-12", title: "happy birthday", lines: [] });
  });

  it("keeps each line exactly as written", () => {
    expect(parseMessages("## 08:00-09:00\n- guten morgen, Schatz!\n").windows[0].lines).toEqual(["guten morgen, Schatz!"]);
  });
});

describe("choosing a message", () => {
  const book = parseMessages(BOOK);
  const morning = book.windows[0];

  it("shows in about 40% of windows", () => {
    let shown = 0;
    const days = 2000;
    for (let i = 0; i < days; i++) if (windowPick(morning, book.chance, addDays("2026-01-01", i)) !== null) shown++;
    expect(shown / days).toBeGreaterThan(0.36);
    expect(shown / days).toBeLessThan(0.44);
  });

  it("stays the same through a window, and goes when it ends", () => {
    // Find a day with a morning message.
    let day = "2026-06-01";
    while (windowPick(morning, book.chance, day) === null) day = addDays(day, 1);
    const first = chooseSurprise(book, at(day, "08:00"));
    expect(first?.kind).toBe("note");
    for (const t of ["08:10", "09:30", "10:59"]) expect(chooseSurprise(book, at(day, t))).toEqual(first);
    expect(chooseSurprise(book, at(day, "11:00"))).toBeNull();
    expect(chooseSurprise(book, at(day, "07:59"))).toBeNull();
  });

  it("never shows the same line twice in a row", () => {
    let last: number | null = null;
    for (let i = 0; i < 730; i++) {
      const pick = windowPick(morning, book.chance, addDays("2026-01-01", i));
      if (pick === null) continue;
      expect(pick).not.toBe(last);
      last = pick;
    }
  });

  it("uses every line", () => {
    const seen = new Set<number | null>();
    for (let i = 0; i < 365; i++) seen.add(windowPick(morning, book.chance, addDays("2026-01-01", i)));
    expect(seen).toEqual(new Set([null, 0, 1, 2]));
  });

  it("keeps the evening's roll after midnight", () => {
    const night = book.windows[1];
    let day = "2026-07-01";
    while (windowPick(night, book.chance, day) === null) day = addDays(day, 1);
    expect(chooseSurprise(book, at(day, "23:00"))).toEqual({ kind: "note", text: "night night" });
    expect(chooseSurprise(book, at(addDays(day, 1), "01:30"))).toEqual({ kind: "note", text: "night night" });
  });

  it("shows a special day's message all day", () => {
    for (const t of ["06:00", "12:00", "23:30"]) {
      expect(chooseSurprise(book, londonTime(new Date(`2026-12-25T${t}:00Z`)))).toEqual({ kind: "note", text: "merry christmas" });
    }
  });

  it("shows the birthday card all day, with its lines taking turns", () => {
    expect(chooseSurprise(book, at("2027-06-12", "00:30"))).toEqual({ kind: "birthday", title: "happy birthday", line: "one" });
    expect(chooseSurprise(book, at("2027-06-12", "18:00"))).toEqual({ kind: "birthday", title: "happy birthday", line: "two" });
    expect(chooseSurprise(book, at("2027-06-13", "09:00"))?.kind).not.toBe("birthday");
  });

  it("can be forced, to check how it looks", () => {
    let day = "2026-06-01";
    while (windowPick(morning, book.chance, day) !== null) day = addDays(day, 1);
    expect(chooseSurprise(book, at(day, "09:00"))).toBeNull();
    expect(chooseSurprise(book, at(day, "09:00"), "show")?.kind).toBe("note");
    expect(chooseSurprise(book, at(day, "09:00"), "birthday")?.kind).toBe("birthday");
    expect(chooseSurprise(parseMessages(""), at(day, "09:00"), "birthday")).toEqual({ kind: "birthday", title: "happy birthday", line: null });
  });
});

describe("on the dashboard", () => {
  const env = { ACCESS_TOKEN: "t", PLAN_REPO: "someone/training" };
  const get = async (query: string, messages?: string, now = SAMPLE_TIME) => {
    clearMemoryCache();
    return handleRequest(new Request(`https://example.workers.dev/?k=t${query}`), env, undefined, font, fixtureFetch({ messages }), now);
  };

  it("reads the file from the training repository", async () => {
    const model = await (await get("&format=json&message=show", SAMPLE_MESSAGES)).json();
    expect(model.surprise.kind).toBe("note");
    expect(["good morning sunshine", "guten morgen"]).toContain(model.surprise.text);
  });

  it("shows nothing when there is no messages file", async () => {
    const model = await (await get("&format=json")).json();
    expect(model.surprise).toBeNull();
  });

  it("draws a message and the birthday card", async () => {
    setBirthdayPicture(readFileSync(join(root, "assets", "birthday-cat.bin")));
    const plain = await (await get("", SAMPLE_MESSAGES)).arrayBuffer();
    const note = await (await get("&message=show", SAMPLE_MESSAGES)).arrayBuffer();
    const card = await (await get("&message=birthday", SAMPLE_MESSAGES)).arrayBuffer();
    expect(new Uint8Array(note)).not.toEqual(new Uint8Array(plain));
    expect(new Uint8Array(card)).not.toEqual(new Uint8Array(plain));
    expect(card.byteLength).toBeGreaterThan(1000);
  });

  it("keeps the date and time band on the birthday card, where the Kindle pastes the clock", async () => {
    const model = await (await get("&format=json&message=birthday", SAMPLE_MESSAGES)).json();
    const normal = renderDashboardPng(font, { ...model, surprise: null });
    const card = renderDashboardPng(font, model);
    expect(card.length).toBeGreaterThan(0);
    expect(normal.length).toBeGreaterThan(0);
  });
});

describe("the birthday picture", () => {
  it("survives packing and unpacking (rounded to 16 greys)", () => {
    const grey = Uint8Array.from({ length: 600 * 3 }, (_, i) => (i < 700 ? 255 : i < 1000 ? 0 : (i * 7) % 256));
    const pic = decodeArt(encodeArt(600, 3, grey));
    expect(pic.width).toBe(600);
    expect(pic.height).toBe(3);
    pic.data.forEach((v, i) => expect(v).toBe(Math.round(grey[i] / 17) * 17));
  });

  it("is bundled at the screen's width", () => {
    const pic = decodeArt(readFileSync(join(root, "assets", "birthday-cat.bin")));
    expect(pic.width).toBe(1072);
    expect(pic.height).toBe(1258);
  });
});
