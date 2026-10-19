/* Точки в стиле карты Кировсвета: кружок, толстая обводка, цветной ореол. */
window.OporaMapKit = window.OporaMapKit || {};

window.OporaMapKit.markerStyle = function markerStyle(point) {
  const code = String(point.status_code || "");
  const result = String(point.result || "");
  const inPlan = point.in_plan === true || point.in_plan === "true";
  const nearby = point.nearby === true || point.nearby === "true";
  const type = point.type || point.entity_type || "request";
  const custom = String(point.color || "");
  if (type === "agreement" && custom.startsWith("#")) {
    return { kind: "ticket", color: custom, stroke: "#14213d", halo: "rgba(255,184,28,0.28)" };
  }
  if (code === "cancelled" || result === "excluded") {
    return { kind: "muted", color: "#8d96a3", stroke: "#ffffff", halo: "rgba(141,150,163,0.22)" };
  }
  if (code === "completed" || code === "fixed" || result === "completed") {
    return { kind: "done", color: "#2a9d6f", stroke: "#ffffff", halo: "rgba(42,157,111,0.22)" };
  }
  if (inPlan) return { kind: "planned", color: "#3d5a80", stroke: "#ffffff", halo: "rgba(61,90,128,0.30)" };
  if (nearby) return { kind: "nearby", color: "#14213d", stroke: "#ffb81c", halo: "rgba(255,184,28,0.35)" };
  if (point.kind === "village" || type === "village") {
    return { kind: "construction", color: "#ffffff", stroke: "#3d5a80", halo: "rgba(61,90,128,0.20)" };
  }
  if (type === "defect") return { kind: "alarm", color: "#d7263d", stroke: "#ffffff", halo: "rgba(215,38,61,0.28)" };
  if (type === "object") return { kind: "office", color: "#14213d", stroke: "#ffb81c", halo: "rgba(20,33,61,0.18)" };
  return { kind: "ticket", color: "#ffb81c", stroke: "#14213d", halo: "rgba(255,184,28,0.28)" };
};

window.OporaMapKit.markerColor = function markerColor(point) {
  return window.OporaMapKit.markerStyle(point).color;
};

window.OporaMapKit.openLabel = function openLabel(type) {
  const kind = String(type || "");
  if (kind === "defect") return "Открыть дефект";
  if (kind === "task") return "Открыть задачу";
  if (kind === "object") return "Открыть объект";
  if (kind === "agreement") return "Открыть договор";
  return "Открыть заявку";
};

window.OporaMapKit.pointFeature = function pointFeature(point) {
  const lat = Number(point.lat);
  const lng = Number(point.lng);
  if (!Number.isFinite(lat) || !Number.isFinite(lng)) return null;
  const type = point.type || point.entity_type || "request";
  const inPlan = point.in_plan === true || point.in_plan === "true";
  const style = window.OporaMapKit.markerStyle({ ...point, type, in_plan: inPlan });
  return {
    type: "Feature",
    geometry: { type: "Point", coordinates: [lng, lat] },
    properties: {
      ...point,
      type,
      id: String(point.id || point.entity_id || ""),
      in_plan: inPlan,
      color: style.color,
      stroke: style.stroke,
      halo: style.halo,
      pin: style.kind,
    },
  };
};

window.OporaMapKit.escapeHtml = function escapeHtml(value) {
  return String(value ?? "").replace(/[&<>"']/g, (char) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[char]));
};

window.OporaMapKit.popupHtml = function popupHtml(point) {
  const esc = window.OporaMapKit.escapeHtml;
  const style = window.OporaMapKit.markerStyle(point);
  const title = point.number ? `№ ${esc(point.number)}` : esc(point.address || point.title || "Точка");
  const address = point.address && point.number ? `<div class="opora-pin__addr">${esc(point.address)}</div>` : "";
  const status = point.status ? `<div class="opora-pin__status">${esc(point.status)}</div>` : "";
  const quality = point.quality ? `<div class="opora-pin__meta">Точность: ${esc(point.quality)}</div>` : "";
  const href = point.url ? String(point.url) : "";
  const button = href
    ? `<a class="opora-pin__btn" href="${esc(href)}">${esc(window.OporaMapKit.openLabel(point.type || point.entity_type))}</a>`
    : "";
  return `<div class="opora-pin"><div class="opora-pin__head"><span class="opora-pin__dot" style="background:${esc(style.color)};border-color:${esc(style.stroke)};box-shadow:0 0 0 4px ${esc(style.halo)}"></span><strong>${title}</strong></div>${address}${status}${quality}${button}</div>`;
};

window.OporaMapKit.pinElement = function pinElement(point) {
  const style = window.OporaMapKit.markerStyle(point || {});
  const el = document.createElement("div");
  el.className = "opora-mk";
  const dot = document.createElement("span");
  dot.className = style.kind === "ticket" ? "opora-mk__dot is-ticket" : "opora-mk__dot";
  dot.style.background = style.color;
  dot.style.borderColor = style.stroke;
  dot.style.boxShadow = `0 0 0 5px ${style.halo}`;
  el.append(dot);
  return el;
};
