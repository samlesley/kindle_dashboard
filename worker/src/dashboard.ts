// Gathers everything the dashboard shows. Each section succeeds or fails on
// its own, so one broken upstream never stops the image being drawn.

import { cached, type WaitUntil } from "./cache";
import type { Config, KVLike, MockScenario } from "./config";
import { fetchTopStory } from "./headline";
import { londonTime, parseHhmm, formatMinutes, type LondonTime } from "./time";
import {
  BOARD_WINDOW,
  buildDepartures,
  fetchLiveBoard,
  LATER_OFFSET,
  mergeBoards,
  serviceMessage,
  type Departure,
} from "./trains/ldb";
import { mockBoard } from "./trains/mock";
import { chooseSurprise, parseMessages, type MessageForce, type Surprise } from "./messages";
import { addDays, buildTraining, fetchRepoFile, fetchWeekPlan, isoWeekId, type TrainingView } from "./training";
import { buildWeather, fetchForecast, type WeatherView } from "./weather";

export type Section<T> = { ok: true; data: T; asOf?: string } | { ok: false; error: string };

export interface TrainsData {
  departures: Departure[];
  message: string | null;
  /** Minutes ahead the boards covered, for "NAE TRAINS IN THE NEXT 4 HOURS". */
  horizon: number;
}

export interface DashboardModel {
  now: LondonTime;
  stationName: string;
  headingTo: string;
  walkMinutes: number;
  trainSource: "live" | "mock";
  mockScenario?: MockScenario;
  trains: Section<TrainsData>;
  weather: Section<WeatherView>;
  /** null when the headline is switched off. */
  headline: Section<string> | null;
  /** null when no training repository is configured. */
  training: Section<TrainingView> | null;
  /** A message between the first two trains, or the birthday card. */
  surprise: Surprise | null;
  battery: number | null;
  nextRefresh: string | null;
  /**
   * Never set by the Worker: while its updates fail, the Kindle shows
   * "OFFLINE SINCE HH:MM" in place of the TIME label, pasted from images made
   * by `npm run clock`. Set in tests to check those images.
   */
  offlineSince?: string;
}

export interface Deps {
  fetch: typeof fetch;
  rdmKey?: string;
  githubToken?: string;
  kv?: KVLike;
  ctx?: WaitUntil;
}

export interface ClientParams {
  battery?: string | null;
  next?: string | null;
  scenario?: MockScenario;
  message?: MessageForce;
}

const WEATHER_FRESH_MS = 3 * 60 * 60 * 1000;
const WEATHER_KEEP_MS = 24 * 60 * 60 * 1000;
const HEADLINE_FRESH_MS = 30 * 60 * 1000;
const HEADLINE_KEEP_MS = 12 * 60 * 60 * 1000;
// A plan change shows within half an hour; if GitHub is down, the last copy
// is used for up to a week (the file only ever covers one week anyway).
const PLAN_FRESH_MS = 30 * 60 * 1000;
const PLAN_KEEP_MS = 7 * 24 * 60 * 60 * 1000;
const MESSAGES_FRESH_MS = 30 * 60 * 1000;
const MESSAGES_KEEP_MS = 7 * 24 * 60 * 60 * 1000;

export function errorText(err: unknown): string {
  const text = err instanceof Error ? err.message : String(err);
  return text.toUpperCase().slice(0, 80);
}

export function parseBattery(v: string | null | undefined): number | null {
  if (v === null || v === undefined || !/^\s*\d{1,3}\s*$/.test(v)) return null;
  const n = Number(v);
  return n >= 0 && n <= 100 ? n : null;
}

export function parseNext(v: string | null | undefined): string | null {
  const m = parseHhmm(v);
  return m === null ? null : formatMinutes(m);
}

export async function gatherDashboard(cfg: Config, deps: Deps, at: Date, params: ClientParams = {}): Promise<DashboardModel> {
  const now = londonTime(at);
  const nowMs = at.getTime();
  const live = cfg.liveTrains && !!deps.rdmKey;
  const scenario = params.scenario ?? cfg.mockScenario;

  const trainsTask = (async (): Promise<TrainsData> => {
    const opts = { filterCrs: cfg.filterCrs, leaveByMinutes: cfg.leaveByMinutes, now: now.minutes };
    if (!live) {
      const board = mockBoard(scenario, now.minutes);
      return { departures: buildDepartures(board, opts), message: serviceMessage(board), horizon: BOARD_WINDOW };
    }
    const fetchBoard = (offset: number) =>
      fetchLiveBoard(cfg.ldbUrl, cfg.stationCrs, cfg.filterCrs, deps.rdmKey!, deps.fetch, offset);
    let board = await fetchBoard(0);
    let departures = buildDepartures(board, opts);
    let horizon = BOARD_WINDOW;
    // A board only reaches two hours ahead. If that leaves rows empty, fetch
    // the next two hours too. If that fails, show what the first board had.
    if (departures.length < 3) {
      try {
        board = mergeBoards(board, await fetchBoard(LATER_OFFSET));
        departures = buildDepartures(board, opts);
        horizon = LATER_OFFSET + BOARD_WINDOW;
      } catch (err) {
        console.warn("later board failed", err);
      }
    }
    return { departures, message: serviceMessage(board), horizon };
  })();

  const weatherTask = (async () => {
    const forecast = await cached({
      key: `wx:v1:${cfg.lat.toFixed(3)},${cfg.lon.toFixed(3)}`,
      freshMs: WEATHER_FRESH_MS,
      keepMs: WEATHER_KEEP_MS,
      now: nowMs,
      kv: deps.kv,
      ctx: deps.ctx,
      fetcher: () => fetchForecast(cfg.lat, cfg.lon, deps.fetch),
    });
    return { view: buildWeather(forecast.value, now, cfg), stale: forecast.stale, fetchedAt: forecast.fetchedAt };
  })();

  const headlineTask = cfg.showHeadline
    ? cached({
        key: "bbc:v1",
        freshMs: HEADLINE_FRESH_MS,
        keepMs: HEADLINE_KEEP_MS,
        now: nowMs,
        kv: deps.kv,
        ctx: deps.ctx,
        fetcher: () => fetchTopStory(deps.fetch),
      })
    : null;

  // Today's sessions, or tomorrow's once the weather box has moved on to tomorrow.
  const trainingTask = cfg.planRepo
    ? (async () => {
        const tomorrow = now.minutes >= cfg.tomorrowFrom;
        const day = tomorrow ? addDays(now.date, 1) : now.date;
        const week = isoWeekId(day);
        const src = { repo: cfg.planRepo, branch: cfg.planBranch, dir: cfg.planDir, token: deps.githubToken };
        const md = await cached({
          key: `plan:v1:${cfg.planRepo}:${cfg.planBranch}:${cfg.planDir}:${week}`,
          freshMs: PLAN_FRESH_MS,
          keepMs: PLAN_KEEP_MS,
          now: nowMs,
          kv: deps.kv,
          ctx: deps.ctx,
          fetcher: () => fetchWeekPlan(src, week, deps.fetch),
        });
        return buildTraining(md.value, week, day, tomorrow ? "TOMORROW" : "TODAY");
      })()
    : null;

  // Messages are a nice extra: if the file can't be read, nothing shows.
  const messagesTask = (async (): Promise<Surprise | null> => {
    if (!cfg.planRepo || !cfg.messagesFile) return params.message ? chooseSurprise(parseMessages(""), now, params.message) : null;
    const src = { repo: cfg.planRepo, branch: cfg.planBranch, token: deps.githubToken };
    let md: string | null = null;
    try {
      md = (
        await cached({
          key: `msg:v1:${cfg.planRepo}:${cfg.planBranch}:${cfg.messagesFile}`,
          freshMs: MESSAGES_FRESH_MS,
          keepMs: MESSAGES_KEEP_MS,
          now: nowMs,
          kv: deps.kv,
          ctx: deps.ctx,
          fetcher: () => fetchRepoFile(src, cfg.messagesFile, deps.fetch),
        })
      ).value;
    } catch (err) {
      console.warn("messages unavailable:", errorText(err));
    }
    return chooseSurprise(parseMessages(md ?? ""), now, params.message);
  })();

  const [trains, weather, headline, training, surprise] = await Promise.allSettled([
    trainsTask,
    weatherTask,
    headlineTask ?? Promise.resolve(null),
    trainingTask ?? Promise.resolve(null),
    messagesTask,
  ]);

  return {
    now,
    stationName: cfg.stationName,
    headingTo: cfg.headingTo,
    walkMinutes: cfg.walkMinutes,
    trainSource: live ? "live" : "mock",
    mockScenario: live ? undefined : scenario,
    trains: trains.status === "fulfilled" ? { ok: true, data: trains.value } : { ok: false, error: errorText(trains.reason) },
    weather:
      weather.status === "fulfilled"
        ? {
            ok: true,
            data: weather.value.view,
            asOf: weather.value.stale ? londonTime(new Date(weather.value.fetchedAt)).hhmm : undefined,
          }
        : { ok: false, error: errorText(weather.reason) },
    headline: !headlineTask
      ? null
      : headline.status === "fulfilled" && headline.value
        ? { ok: true, data: headline.value.value }
        : { ok: false, error: headline.status === "rejected" ? errorText(headline.reason) : "NAE HEADLINE" },
    training: !trainingTask
      ? null
      : training.status === "fulfilled" && training.value
        ? { ok: true, data: training.value }
        : { ok: false, error: training.status === "rejected" ? errorText(training.reason) : "NAE PLAN" },
    surprise: surprise.status === "fulfilled" ? surprise.value : null,
    battery: parseBattery(params.battery),
    nextRefresh: parseNext(params.next),
  };
}
