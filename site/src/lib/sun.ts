// График включения — таблица контракта: одни часы на каждые пять дней месяца.
// Диспетчер может сдвинуть включение и отключение на 15–20 минут. Это примечание, не сдвиг цифр.

export const KIROV = { lat: 58.6036, lon: 49.668 };
export const TZ = 'Europe/Kirov';
export const ON_AFTER_SUNSET = 15;
export const OFF_BEFORE_SUNRISE = 15;

/** Минуты, которыми пользуется график. Кабинет может подменить их до отрисовки. */
export let onAfterSunset = ON_AFTER_SUNSET;
export let offBeforeSunrise = OFF_BEFORE_SUNRISE;

export function setLightOffsets(afterSunset: number, beforeSunrise: number) {
  onAfterSunset = clampMinutes(afterSunset);
  offBeforeSunrise = clampMinutes(beforeSunrise);
}

function clampMinutes(value: number) {
  if (!Number.isFinite(value)) return 15;
  return Math.min(180, Math.max(0, Math.round(value)));
}

const RAD = Math.PI / 180;
const DAY_MS = 86_400_000;
const J2000 = 2451545.0;
const UNIX_EPOCH_JD = 2440587.5;

const jdToDate = (jd: number) => new Date((jd - UNIX_EPOCH_JD) * DAY_MS);

/** Восход и закат для календарной даты (год, месяц 1–12, день). */
export function sunTimes(y: number, m: number, d: number, lat = KIROV.lat, lon = KIROV.lon) {
  const jdNoon = Date.UTC(y, m - 1, d, 12) / DAY_MS + UNIX_EPOCH_JD;
  const n = Math.round(jdNoon - J2000 + 0.0008);
  const jStar = n - lon / 360;
  const M = (357.5291 + 0.98560028 * jStar) % 360;
  const C = 1.9148 * Math.sin(M * RAD) + 0.02 * Math.sin(2 * M * RAD) + 0.0003 * Math.sin(3 * M * RAD);
  const lambda = (M + C + 180 + 102.9372) % 360;
  const jTransit = J2000 + jStar + 0.0053 * Math.sin(M * RAD) - 0.0069 * Math.sin(2 * lambda * RAD);
  const sinDecl = Math.sin(lambda * RAD) * Math.sin(23.4397 * RAD);
  const cosDecl = Math.cos(Math.asin(sinDecl));
  const cosW = (Math.sin(-0.833 * RAD) - Math.sin(lat * RAD) * sinDecl) / (Math.cos(lat * RAD) * cosDecl);
  const w = Math.acos(Math.min(1, Math.max(-1, cosW))) / RAD;
  return { sunrise: jdToDate(jTransit - w / 360), sunset: jdToDate(jTransit + w / 360) };
}

/** Календарная дата «сейчас» в Кирове. */
export function kirovToday(now = new Date()) {
  const parts = new Intl.DateTimeFormat('en-CA', { timeZone: TZ, year: 'numeric', month: '2-digit', day: '2-digit' })
    .formatToParts(now)
    .reduce<Record<string, string>>((acc, p) => ((acc[p.type] = p.value), acc), {});
  return { y: Number(parts.year), m: Number(parts.month), d: Number(parts.day) };
}

export interface ScheduleRow {
  date: Date; // полдень этой даты (для подписей)
  on: Date; // включение вечером этой даты
  off: Date; // отключение утром следующего дня
}

export interface DayOverride {
  on: string;
  off: string;
}

function atKirovClock(y: number, m: number, d: number, hhmm: string): Date | null {
  const match = /^([01]\d|2[0-3]):([0-5]\d)$/.exec(hhmm);
  if (!match) return null;
  const iso = `${y}-${String(m).padStart(2, '0')}-${String(d).padStart(2, '0')}T${match[1]}:${match[2]}:00+03:00`;
  const date = new Date(iso);
  return Number.isNaN(date.getTime()) ? null : date;
}

// Включение вечером и отключение утром следующего дня. Шесть блоков: 1–5, 6–10, 11–15, 16–20, 21–25, 26–31.
const OFFICIAL: ReadonlyArray<ReadonlyArray<readonly [string, string]>> = [
  [["14:55", "07:55"], ["15:10", "07:50"], ["15:30", "07:45"], ["15:40", "07:45"], ["15:50", "07:40"], ["16:05", "07:25"]],
  [["16:15", "07:25"], ["16:20", "07:15"], ["16:30", "07:00"], ["16:45", "06:55"], ["17:00", "06:45"], ["17:10", "06:35"]],
  [["17:20", "06:20"], ["17:40", "06:05"], ["17:50", "05:50"], ["18:00", "05:35"], ["18:20", "05:20"], ["18:30", "05:05"]],
  [["18:50", "04:50"], ["19:00", "04:30"], ["19:10", "04:15"], ["19:25", "03:55"], ["19:40", "03:45"], ["19:50", "03:25"]],
  [["20:10", "03:05"], ["20:15", "02:50"], ["20:25", "02:30"], ["20:50", "02:20"], ["21:05", "02:10"], ["21:10", "02:00"]],
  [["21:30", "01:50"], ["21:45", "01:30"], ["22:00", "01:15"], ["22:05", "01:10"], ["22:15", "01:10"], ["22:30", "01:15"]],
  [["22:15", "01:15"], ["22:00", "01:15"], ["21:45", "01:30"], ["21:40", "01:45"], ["21:15", "02:10"], ["21:10", "02:20"]],
  [["20:45", "02:45"], ["20:20", "02:55"], ["19:55", "03:10"], ["19:35", "03:20"], ["19:20", "03:30"], ["19:10", "03:50"]],
  [["18:55", "04:00"], ["18:40", "04:20"], ["18:20", "04:35"], ["18:00", "04:45"], ["17:45", "04:55"], ["17:30", "05:10"]],
  [["17:15", "05:25"], ["17:05", "05:35"], ["16:45", "05:50"], ["16:30", "06:00"], ["16:10", "06:10"], ["15:50", "06:25"]],
  [["15:40", "06:40"], ["15:30", "06:45"], ["15:25", "06:55"], ["15:30", "07:10"], ["15:10", "07:25"], ["15:05", "07:30"]],
  [["15:00", "07:40"], ["14:50", "07:55"], ["14:45", "08:05"], ["14:40", "08:10"], ["14:40", "08:15"], ["14:45", "08:10"]],
];

function officialClock(month: number, day: number): readonly [string, string] {
  const block = day <= 5 ? 0 : day <= 10 ? 1 : day <= 15 ? 2 : day <= 20 ? 3 : day <= 25 ? 4 : 5;
  return OFFICIAL[month - 1][block];
}

/** Строки графика на `days` дней, начиная с даты (y, m, d). */
export function schedule(
  y: number,
  m: number,
  d: number,
  days = 7,
  overrides?: Record<string, DayOverride>,
): ScheduleRow[] {
  const rows: ScheduleRow[] = [];
  for (let i = 0; i < days; i++) {
    const day = new Date(Date.UTC(y, m - 1, d + i, 12));
    const next = new Date(Date.UTC(y, m - 1, d + i + 1, 12));
    const key = day.toISOString().slice(0, 10);
    const custom = overrides?.[key];
    const manualOn = custom ? atKirovClock(day.getUTCFullYear(), day.getUTCMonth() + 1, day.getUTCDate(), custom.on) : null;
    const manualOff = custom ? atKirovClock(next.getUTCFullYear(), next.getUTCMonth() + 1, next.getUTCDate(), custom.off) : null;
    if (manualOn && manualOff) {
      rows.push({ date: day, on: manualOn, off: manualOff });
      continue;
    }
    const [on, off] = officialClock(day.getUTCMonth() + 1, day.getUTCDate());
    rows.push({
      date: day,
      on: atKirovClock(day.getUTCFullYear(), day.getUTCMonth() + 1, day.getUTCDate(), on)!,
      off: atKirovClock(next.getUTCFullYear(), next.getUTCMonth() + 1, next.getUTCDate(), off)!,
    });
  }
  return rows;
}

const timeFmt = new Intl.DateTimeFormat('ru-RU', { timeZone: TZ, hour: '2-digit', minute: '2-digit' });
const dayFmt = new Intl.DateTimeFormat('ru-RU', { timeZone: TZ, day: 'numeric', month: 'long' });
const weekdayFmt = new Intl.DateTimeFormat('ru-RU', { timeZone: TZ, weekday: 'short' });

export const fmtTime = (d: Date) => timeFmt.format(d);
export const fmtDay = (d: Date) => dayFmt.format(d);
export const fmtWeekday = (d: Date) => weekdayFmt.format(d).replace('.', '');

/** Длительность горения, например «13 ч 12 мин». */
export function fmtDuration(from: Date, to: Date) {
  const min = Math.round((to.getTime() - from.getTime()) / 60_000);
  return `${Math.floor(min / 60)} ч ${String(min % 60).padStart(2, '0')} мин`;
}
