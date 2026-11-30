// Little messages shown between the first and second train, and a birthday
// card that takes over the screen for one day a year.
//
// The words live in a file in the private training repository
// (MESSAGES_FILE in PLAN_REPO), never in this public one:
//
//   chance: 40%
//
//   ## 08:00-11:00
//   - good morning
//   - hello
//
//   ## 14 feb           (shown all day, every year)
//   - happy valentines day
//
//   ## birthday 12 jun  (the card: the first line is the title,
//   - happy birthday    any more lines take turns underneath)
//
// Each time window gets one roll a day, so a message stays put across
// refreshes and then goes when its window ends. Nothing is stored: the
// date and the window decide whether a message shows and which one.

import { addDays } from "./training";
import type { LondonTime } from "./time";

export interface MessageWindow {
  /** As written in the heading, e.g. "08:00-11:00". Part of each day's roll. */
  label: string;
  /** Minutes since midnight; `to` may be less than `from` to run past midnight. */
  from: number;
  to: number;
  lines: string[];
}

export interface MessageDay {
  /** MM-DD */
  date: string;
  lines: string[];
}

export interface MessageBook {
  /** 0 to 1: how likely each window is to show a message on a given day. */
  chance: number;
  windows: MessageWindow[];
  days: MessageDay[];
  birthday: { date: string; title: string; lines: string[] } | null;
}

export type Surprise =
  | { kind: "note"; text: string }
  | { kind: "birthday"; title: string; line: string | null };

/** `?message=` on the image URL, for checking how things look. */
export type MessageForce = "show" | "birthday";

export const DEFAULT_CHANCE = 0.4;
const BIRTHDAY_TITLE = "happy birthday";
/**
 * Picks are worked out forward from this day, so each day knows what its
 * window showed last time and never repeats it. A few hundred rolls a year.
 */
const EPOCH = Date.UTC(2026, 0, 1);
const DAY_MS = 86_400_000;

const MONTHS = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"];

function parseClock(s: string): number | null {
  const m = /^(\d{1,2}):(\d{2})$/.exec(s);
  if (!m) return null;
  const mins = Number(m[1]) * 60 + Number(m[2]);
  return Number(m[2]) < 60 && mins <= 1440 ? mins : null;
}

/** "12 jun" or "jun 12" to "06-12". */
function parseDayMonth(s: string): string | null {
  const m = /^(\d{1,2})\s+([a-z]+)$/.exec(s) ?? /^([a-z]+)\s+(\d{1,2})$/.exec(s);
  if (!m) return null;
  const [day, month] = /^\d/.test(m[1]) ? [Number(m[1]), m[2]] : [Number(m[2]), m[1]];
  const mi = MONTHS.indexOf(month.slice(0, 3));
  if (mi < 0 || day < 1 || day > 31) return null;
  return `${String(mi + 1).padStart(2, "0")}-${String(day).padStart(2, "0")}`;
}

export function parseMessages(md: string): MessageBook {
  const book: MessageBook = { chance: DEFAULT_CHANCE, windows: [], days: [], birthday: null };
  let lines: string[] | null = null;
  let birthday: { date: string; lines: string[] } | null = null;

  for (const raw of md.split(/\r?\n/)) {
    const line = raw.trim();
    const chance = /^chance\s*:?\s*(\d+(?:\.\d+)?)\s*%$/i.exec(line);
    if (chance) {
      book.chance = Math.min(1, Math.max(0, Number(chance[1]) / 100));
      continue;
    }
    const heading = /^##\s+(.+)$/.exec(line);
    if (heading) {
      const h = heading[1].trim().toLowerCase();
      lines = null;
      const span = /^(\d{1,2}:\d{2})\s*-\s*(\d{1,2}:\d{2})$/.exec(h);
      const birthdayDate = /^birthday\s+(.+)$/.exec(h);
      if (span) {
        const from = parseClock(span[1]);
        const to = parseClock(span[2]);
        if (from !== null && to !== null && from !== to) {
          lines = [];
          book.windows.push({ label: `${span[1]}-${span[2]}`, from, to: to % 1440, lines });
        }
      } else if (birthdayDate) {
        const date = parseDayMonth(birthdayDate[1].trim());
        if (date) {
          lines = [];
          birthday = { date, lines };
        }
      } else {
        const date = parseDayMonth(h);
        if (date) {
          lines = [];
          book.days.push({ date, lines });
        }
      }
      continue;
    }
    const item = /^[-*]\s+(.+)$/.exec(line);
    if (item && lines) lines.push(item[1].trim());
  }

  book.windows = book.windows.filter((w) => w.lines.length > 0);
  book.days = book.days.filter((d) => d.lines.length > 0);
  if (birthday) {
    const [title = BIRTHDAY_TITLE, ...rest] = birthday.lines;
    book.birthday = { date: birthday.date, title, lines: rest };
  }
  return book;
}

/** FNV-1a hash of a string. */
function hashString(s: string): number {
  let h = 0x811c9dc5;
  for (let i = 0; i < s.length; i++) {
    h ^= s.charCodeAt(i);
    h = Math.imul(h, 0x01000193);
  }
  return h;
}

/** A number in [0, 1) from a seed, a day number and a purpose (murmur3's final mix). */
function roll(seed: number, day: number, purpose: number): number {
  let h = seed ^ Math.imul(day, 0x9e3779b1) ^ Math.imul(purpose, 0x7feb352d);
  h ^= h >>> 16;
  h = Math.imul(h, 0x85ebca6b);
  h ^= h >>> 13;
  h = Math.imul(h, 0xc2b2ae35);
  h ^= h >>> 16;
  return (h >>> 0) / 0x100000000;
}

const SHOW = 1;
const PICK = 2;
const SKIP = 3;

const inWindow = (w: MessageWindow, minutes: number) =>
  w.from < w.to ? minutes >= w.from && minutes < w.to : minutes >= w.from || minutes < w.to;

/**
 * Which line a window shows on a day (YYYY-MM-DD), or null for none that day.
 * The same line never shows twice in a row.
 */
export function windowPick(w: MessageWindow, chance: number, day: string, force = false): number | null {
  const n = w.lines.length;
  const today = Math.round((Date.parse(`${day}T00:00:00Z`) - EPOCH) / DAY_MS);
  const seed = hashString(w.label);
  let last = -1;
  for (let d = Math.min(0, today); d <= today; d++) {
    const shows = (d === today && force) || roll(seed, d, SHOW) < chance;
    if (!shows) {
      if (d === today) return null;
      continue;
    }
    let i = Math.floor(roll(seed, d, PICK) * n);
    if (i === last && n > 1) i = (i + 1 + Math.floor(roll(seed, d, SKIP) * (n - 1))) % n;
    last = i;
  }
  return last;
}

/** What to show at this moment, if anything. */
export function chooseSurprise(book: MessageBook, now: LondonTime, force?: MessageForce): Surprise | null {
  const mmdd = now.date.slice(5);

  if ((book.birthday && book.birthday.date === mmdd) || force === "birthday") {
    const b = book.birthday ?? { title: BIRTHDAY_TITLE, lines: [] };
    // Any extra lines take equal turns through the day.
    const line = b.lines.length ? b.lines[Math.floor((now.minutes * b.lines.length) / 1440)] : null;
    return { kind: "birthday", title: b.title, line };
  }

  const special = book.days.find((d) => d.date === mmdd);
  if (special) {
    const day = Math.round((Date.parse(`${now.date}T00:00:00Z`) - EPOCH) / DAY_MS);
    return { kind: "note", text: special.lines[Math.floor(roll(hashString(special.date), day, PICK) * special.lines.length)] };
  }

  const w = book.windows.find((x) => inWindow(x, now.minutes)) ?? (force === "show" ? book.windows[0] : undefined);
  if (!w) return null;
  // After midnight, a window that started the evening before keeps that day's roll.
  const day = w.from > w.to && now.minutes < w.to ? addDays(now.date, -1) : now.date;
  const i = windowPick(w, book.chance, day, force === "show");
  return i === null ? null : { kind: "note", text: w.lines[i] };
}

export function parseForce(v: unknown): MessageForce | undefined {
  const s = String(v ?? "").trim().toLowerCase();
  return s === "show" || s === "birthday" ? s : undefined;
}
