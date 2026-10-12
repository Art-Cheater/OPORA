// Поиск и сортировка открытых заявок для страницы «Ремонты». Только чистые функции без DOM: их проверяют тесты.
// Файл без импортов и без enum: Node запускает его напрямую (npm test).

export interface Repair {
  address: string;
  status: string;
  district?: string;
  lat?: number;
  lon?: number;
}

export interface RepairView extends Repair {
  /** Метры до пользователя. Нет, если неизвестна позиция пользователя или у заявки нет точки. */
  distance?: number;
}

export interface Filters {
  query: string;
  /** Пустая строка — любой район. */
  district: string;
  /** Пустая строка — любой статус. */
  status: string;
}

// Слова, которые не помогают искать: «улица Ленина» и «Ленина» — один и тот же запрос
const STOP = new Set(['ул', 'улица', 'пр', 'проспект', 'пер', 'переулок', 'бульвар', 'ш', 'шоссе', 'наб', 'набережная', 'д', 'дом']);
const DISTRICT_ORDER = ['Ленинский', 'Октябрьский', 'Первомайский', 'Нововятский'];
const STATUS_ORDER = ['Новая', 'В работе'];

export function normalize(text: string): string {
  return text
    .toLowerCase()
    .replace(/ё/g, 'е')
    .replace(/б-р/g, 'бульвар')
    .replace(/пр-(?:кт|т)/g, 'проспект')
    .replace(/[^a-zа-я0-9]+/g, ' ')
    .trim();
}

export function tokens(text: string): string[] {
  return normalize(text).split(' ').filter((word) => word && !STOP.has(word));
}

// Число из запроса — номер дома: 5 находит «5» и «5а», но не «50». Остальные слова — начало слова адреса.
function tokenMatches(query: string, word: string): boolean {
  if (/^\d+$/.test(query)) return word === query || (word.startsWith(query) && /^[а-я]$/.test(word.slice(query.length)));
  return word.startsWith(query);
}

/** -1 — не подходит, 0 — запрос открывает название улицы, 1 — слова нашлись где-то в адресе. */
function rankOf(address: string, query: string[]): number {
  if (!query.length) return 0;
  const words = tokens(address);
  if (!query.every((q) => words.some((w) => tokenMatches(q, w)))) return -1;
  return tokenMatches(query[0], words[0] ?? '') ? 0 : 1;
}

export function distanceMeters(aLat: number, aLon: number, bLat: number, bLon: number): number {
  const rad = Math.PI / 180;
  const dLat = (bLat - aLat) * rad;
  const dLon = (bLon - aLon) * rad;
  const h = Math.sin(dLat / 2) ** 2 + Math.cos(aLat * rad) * Math.cos(bLat * rad) * Math.sin(dLon / 2) ** 2;
  return 2 * 6371000 * Math.asin(Math.min(1, Math.sqrt(h)));
}

export function formatDistance(meters: number): string {
  const rounded = Math.round(meters / 10) * 10;
  if (rounded < 1000) return `${Math.max(rounded, 10)} м`;
  return `${(meters / 1000).toFixed(1).replace('.', ',')} км`;
}

export function applyFilters(items: Repair[], f: Filters, me?: { lat: number; lon: number }): RepairView[] {
  const query = tokens(f.query);
  const out: { view: RepairView; rank: number; index: number }[] = [];
  items.forEach((item, index) => {
    if (f.district && item.district !== f.district) return;
    if (f.status && item.status !== f.status) return;
    const rank = rankOf(item.address, query);
    if (rank < 0) return;
    const view: RepairView = { ...item };
    if (me && item.lat != null && item.lon != null) view.distance = distanceMeters(me.lat, me.lon, item.lat, item.lon);
    out.push({ view, rank, index });
  });
  out.sort((a, b) => {
    if (me) {
      const da = a.view.distance;
      const db = b.view.distance;
      if (da != null && db != null) return da - db || a.index - b.index;
      if (da != null) return -1;
      if (db != null) return 1;
    }
    return a.rank - b.rank || a.index - b.index;
  });
  return out.map((x) => x.view);
}

/** «Октябрьский район» и «Октябрьский» — один район. */
export function normalizeDistrict(value?: string): string | undefined {
  const text = (value ?? '').replace(/район/gi, '').replace(/\s+/g, ' ').trim();
  return text || undefined;
}

export function districtOptions(items: Repair[]): string[] {
  const seen = new Set(items.map((i) => i.district).filter((d): d is string => !!d));
  return [...DISTRICT_ORDER.filter((d) => seen.has(d)), ...[...seen].filter((d) => !DISTRICT_ORDER.includes(d)).sort()];
}

export function statusOptions(items: Repair[]): string[] {
  const seen = [...new Set(items.map((i) => i.status))];
  return [...STATUS_ORDER.filter((s) => seen.includes(s)), ...seen.filter((s) => !STATUS_ORDER.includes(s))];
}
