// Карта на Leaflet + OpenStreetMap. В рабочей версии по ТЗ — Яндекс Карты и геокодер:
// замените createMap/marker, остальной код страниц от этого не зависит.
import type { Map as LMap, Marker, LatLngExpression, MarkerClusterGroup } from 'leaflet';
import { CITY } from '../data/site';

export const KIROV_CENTER: [number, number] = [58.6036, 49.668];

export type MarkerKind = 'fault' | 'alarm' | 'ticket' | 'planned' | 'construction' | 'done' | 'me' | 'office';

let leafletPromise: Promise<typeof import('leaflet')> | null = null;

export function loadLeaflet() {
  if (!leafletPromise) {
    // Кластеры подключаем вместе с Leaflet: им нужен тот же экземпляр библиотеки.
    leafletPromise = import('leaflet').then(async (m) => {
      const L = (m.default ?? m) as typeof import('leaflet');
      (globalThis as unknown as { L: typeof L }).L = L;
      await import('leaflet.markercluster');
      await import('leaflet/dist/leaflet.css');
      return L;
    });
  }
  return leafletPromise;
}

export async function createMap(el: HTMLElement, opts: { center?: LatLngExpression; zoom?: number; scrollWheel?: boolean } = {}) {
  const L = await loadLeaflet();
  const [s, w, n, e] = CITY?.bbox ?? [58.43, 49.11, 58.74, 49.82];
  const map = L.map(el, {
    center: opts.center ?? KIROV_CENTER,
    zoom: opts.zoom ?? 13,
    minZoom: 10,
    maxBounds: L.latLngBounds([s - 0.15, w - 0.3], [n + 0.15, e + 0.3]),
    scrollWheelZoom: opts.scrollWheel ?? false,
    attributionControl: true,
  });
  L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png', {
    maxZoom: 19,
    // Retina: на экранах 2x и выше запрашиваем тайлы следующего уровня (в 4 раза больше пикселей), иначе карта «мыльная».
    detectRetina: true,
    attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>',
  }).addTo(map);
  map.attributionControl.setPrefix(false);
  // Контейнер может поменять размер уже после создания карты (шрифты, боковые панели, поворот телефона) —
  // без этого справа и снизу остаются серые пустые полосы без тайлов.
  let raf = 0;
  new ResizeObserver(() => { cancelAnimationFrame(raf); raf = requestAnimationFrame(() => map.invalidateSize({ animate: false })); }).observe(el);
  return { L, map };
}

export function markerIcon(L: typeof import('leaflet'), kind: MarkerKind, label = '') {
  const safe = label.replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' })[c]!);
  return L.divIcon({
    className: `mk mk--${kind}`,
    html: `<span class="mk__dot" aria-hidden="true"></span>${safe ? `<span class="visually-hidden">${safe}</span>` : ''}`,
    iconSize: [28, 28],
    iconAnchor: [14, 14],
    popupAnchor: [0, -14],
  });
}

/** Текст подписи из HTML подсказки: маркер — это кнопка, и у неё должно быть имя для скринридера. */
const textFromHtml = (html?: string) =>
  html ? new DOMParser().parseFromString(html.replace(/<br\s*\/?>/gi, '. '), 'text/html').body.textContent?.trim() ?? '' : '';

export function addMarker(
  L: typeof import('leaflet'), map: LMap, lat: number, lon: number, kind: MarkerKind, popupHtml?: string,
  opts: { draggable?: boolean; label?: string } = {},
): Marker {
  const label = opts.label ?? textFromHtml(popupHtml);
  const m = L.marker([lat, lon], { icon: markerIcon(L, kind, label), draggable: opts.draggable ?? false, keyboard: true, title: label }).addTo(map);
  if (popupHtml) m.bindPopup(popupHtml);
  return m;
}

/** Кластер маркеров в фирменных цветах: «Натриевый свет» с числом заявок; при сильном приближении раскрывается. */
export function createClusterGroup(L: typeof import('leaflet'), opts: { alarm?: boolean } = {}): MarkerClusterGroup {
  return L.markerClusterGroup({
    showCoverageOnHover: false,
    spiderfyOnMaxZoom: true,
    disableClusteringAtZoom: 17,
    maxClusterRadius: 48,
    iconCreateFunction: (cluster) => {
      const n = cluster.getChildCount();
      const size = n < 10 ? 36 : n < 100 ? 44 : 52;
      return L.divIcon({
        html: `<span class="cl${opts.alarm ? ' cl--alarm' : ''}" style="width:${size}px;height:${size}px"><b>${n}</b></span>`,
        className: 'cl-wrap',
        iconSize: [size, size],
      });
    },
  });
}

/**
 * Подогнать карту по «ядру» точек: 10 % самых далёких отбрасываем.
 * Иначе одна заявка из соседнего района растягивает вид до масштаба области, а город сжимается в пятно.
 */
export function fitCore(L: typeof import('leaflet'), map: LMap, pts: [number, number][], opts: { maxZoom?: number; keep?: number } = {}) {
  if (!pts.length) return;
  const med = (a: number[]) => [...a].sort((x, y) => x - y)[Math.floor(a.length / 2)];
  const c: [number, number] = [med(pts.map((p) => p[0])), med(pts.map((p) => p[1]))];
  const k = Math.cos((c[0] * Math.PI) / 180);
  const ranked = pts
    .map((p) => ({ p, d: Math.hypot(p[0] - c[0], (p[1] - c[1]) * k) }))
    .sort((a, b) => a.d - b.d);
  const keep = ranked.slice(0, Math.max(3, Math.ceil(ranked.length * (opts.keep ?? 0.9)))).map((x) => x.p);
  map.fitBounds(L.latLngBounds(keep), { padding: [30, 30], maxZoom: opts.maxZoom ?? 15 });
}
