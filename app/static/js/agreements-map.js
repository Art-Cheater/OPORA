/* Карта договоров на общем MapLibre. Leaflet больше не используется. */
window.OporaAgreementMap = {
  _map: null,
  _abort: null,
  _timer: 0,
  init() {
    const mapNode = document.getElementById("agreementMap");
    if (!mapNode || mapNode.dataset.bound === "1") return;
    const src = mapNode.getAttribute("data-src");
    if (!src || !window.OporaMapKit?.createMap) return;
    mapNode.dataset.bound = "1";
    const token = {};
    this._token = token;
    const statusNode = document.getElementById("agreementMapStatus");
    const setStatus = (text) => { if (statusNode) statusNode.textContent = text; };
    const colors = ["#c45c26", "#1d4ed8", "#0f766e", "#7c3aed", "#b45309", "#be123c", "#0369a1"];
    const colorByCustomer = new Map();
    let lastRemaining = null;
    let stalled = 0;
    const colorFor = (customer) => {
      const key = customer || "—";
      if (!colorByCustomer.has(key)) colorByCustomer.set(key, colors[colorByCustomer.size % colors.length]);
      return colorByCustomer.get(key);
    };
    const esc = window.OporaMapKit.escapeHtml;
    const popupHtml = (point) => {
      const style = window.OporaMapKit.markerStyle({ ...point, type: "agreement" });
      const number = point.number ? `№ ${esc(point.number)}` : esc(point.title || "Договор");
      const fileLink = point.file_url ? `<a class="opora-pin__btn" href="${esc(point.file_url)}">Скачать договор</a>` : "";
      const open = point.url ? `<a class="opora-pin__btn" href="${esc(point.url)}">Открыть договор</a>` : "";
      return `<div class="opora-pin"><div class="opora-pin__head"><span class="opora-pin__dot" style="background:${esc(style.color)};border-color:${esc(style.stroke)};box-shadow:0 0 0 4px ${esc(style.halo)}"></span><strong>${esc(point.customer || number)}</strong></div><div class="opora-pin__addr">${number}</div>${point.subject ? `<div class="opora-pin__addr">${esc(point.subject)}</div>` : ""}<div class="opora-pin__meta">Срок: ${esc(point.period || "—")}</div><div class="opora-pin__addr">${esc(point.address || "")}</div><div class="opora-pin__meta">Крепления: ${esc(point.mounts ?? "—")} · Опоры: ${esc(point.poles ?? "—")}</div>${point.note ? `<div class="opora-pin__meta">${esc(point.note)}</div>` : ""}<div class="opora-pin__actions">${open}${fileLink}</div></div>`;
    };
    const paint = (data) => {
      if (!this._map?.getSource("agreements")) return;
      const placed = new Map();
      const features = [];
      (data.points || []).forEach((point) => {
        const lat = Number(point.lat);
        const lng = Number(point.lng);
        if (!Number.isFinite(lat) || !Number.isFinite(lng)) return;
        const key = `${lat.toFixed(5)},${lng.toFixed(5)}`;
        const n = placed.get(key) || 0;
        placed.set(key, n + 1);
        const angle = n * 0.9;
        const dist = 0.0002 * n;
        features.push({
          type: "Feature",
          geometry: { type: "Point", coordinates: [lng + Math.sin(angle) * dist, lat + Math.cos(angle) * dist] },
          properties: { ...point, color: colorFor(point.customer) },
        });
      });
      this._map.getSource("agreements").setData({ type: "FeatureCollection", features });
      if (features.length === 1) this._map.jumpTo({ center: features[0].geometry.coordinates, zoom: 15 });
      else if (features.length > 1) {
        const bounds = features.reduce((value, feature) => value.extend(feature.geometry.coordinates), new window.maplibregl.LngLatBounds(features[0].geometry.coordinates, features[0].geometry.coordinates));
        this._map.fitBounds(bounds, { padding: 28, maxZoom: 15, duration: 0 });
      }
      this._map.resize();
    };
    const load = async () => {
      this._abort?.abort();
      this._abort = new AbortController();
      try {
        const response = await fetch(src, { headers: { Accept: "application/json" }, signal: this._abort.signal });
        if (!response.ok) {
          setStatus("Не удалось загрузить карту.");
          return;
        }
        const data = await response.json();
        paint(data);
        const count = (data.points || []).length;
        const remaining = Number(data.remaining || 0);
        if (remaining > 0) {
          stalled = remaining === lastRemaining ? stalled + 1 : 0;
          lastRemaining = remaining;
          setStatus(`На карте ${count}. Координаты догружаются: ещё ${remaining}.`);
          if (stalled >= 8) {
            setStatus(`На карте ${count}. Без точки: ${remaining}.`);
            return;
          }
          this._timer = window.setTimeout(load, 8000);
        } else if (count) setStatus(`Отметок: ${count}. Нажмите точку — откроется договор.`);
        else setStatus("Пока нет точек — загрузите договор с адресной программой.");
      } catch (error) {
        if (error?.name !== "AbortError") setStatus("Не удалось загрузить карту.");
      }
    };
    window.OporaMapKit.createMap(mapNode, { onError: () => setStatus("Не удалось загрузить карту.") }).then((map) => {
      if (this._token !== token) {
        window.OporaMapKit.destroyMap(map);
        return;
      }
      this._map = map;
      map.addSource("agreements", { type: "geojson", data: { type: "FeatureCollection", features: [] } });
      map.addLayer({
        id: "agreements-halo",
        type: "circle",
        source: "agreements",
        paint: { "circle-radius": 15, "circle-color": "rgba(255, 184, 28, 0.28)" },
      });
      map.addLayer({
        id: "agreements-points",
        type: "circle",
        source: "agreements",
        paint: {
          "circle-radius": 8,
          "circle-color": ["get", "color"],
          "circle-stroke-width": 3,
          "circle-stroke-color": "#14213d",
        },
      });
      let card = null;
      let opening = false;
      const openAgreement = (event) => {
        if (opening) return;
        opening = true;
        queueMicrotask(() => { opening = false; });
        const feature = event.features?.[0];
        if (!feature) return;
        card?.remove();
        card = new window.maplibregl.Popup({ maxWidth: "320px", offset: 16, className: "opora-pin-popup" })
          .setLngLat(feature.geometry.coordinates)
          .setHTML(popupHtml(feature.properties))
          .addTo(map);
      };
      map.on("click", "agreements-points", openAgreement);
      map.on("click", "agreements-halo", openAgreement);
      map.on("mouseenter", "agreements-points", () => { map.getCanvas().style.cursor = "pointer"; });
      map.on("mouseenter", "agreements-halo", () => { map.getCanvas().style.cursor = "pointer"; });
      map.on("mouseleave", "agreements-points", () => { map.getCanvas().style.cursor = ""; });
      map.on("mouseleave", "agreements-halo", () => { map.getCanvas().style.cursor = ""; });
      load();
    }).catch(() => setStatus("Карта недоступна: не удалось загрузить MapLibre."));
  },
  destroy() {
    this._abort?.abort();
    window.clearTimeout(this._timer);
    this._token = null;
    window.OporaMapKit?.destroyMap?.(this._map);
    this._map = null;
    const mapNode = document.getElementById("agreementMap");
    if (mapNode) delete mapNode.dataset.bound;
  },
};
(() => {
  const boot = () => window.OporaAgreementMap.init();
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", boot);
  else boot();
  window.addEventListener("opora:navigated", boot);
  window.addEventListener("opora:before-navigate", () => window.OporaAgreementMap.destroy());
})();
