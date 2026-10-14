/* Слои работ, маршрута и подъездов. Подъезды только на крупном масштабе. */
window.OporaMapKit = window.OporaMapKit || {};
window.OporaMapKit.collection = function collection(rows) {
  return {
    type: "FeatureCollection",
    features: (rows || []).map((point) => window.OporaMapKit.pointFeature(point)).filter(Boolean),
  };
};

window.OporaMapKit.addWorkLayers = function addWorkLayers(map) {
  map.addSource("opora-works", {
    type: "geojson",
    data: window.OporaMapKit.collection([]),
    cluster: true,
    clusterMaxZoom: 16,
    clusterRadius: 48,
    clusterProperties: {
      alarm: ["+", ["case", ["==", ["get", "pin"], "alarm"], 1, 0]],
    },
  });
  map.addSource("opora-route", { type: "geojson", data: { type: "FeatureCollection", features: [] } });
  map.addLayer({
    id: "opora-route-line",
    type: "line",
    source: "opora-route",
    layout: { "line-cap": "round", "line-join": "round" },
    paint: { "line-color": "#c45c26", "line-width": 5, "line-opacity": 0.9 },
  });
  map.addSource("opora-selected", { type: "geojson", data: window.OporaMapKit.collection([]) });
  map.addLayer({
    id: "opora-selected-point",
    type: "circle",
    source: "opora-selected",
    paint: {
      "circle-radius": 18,
      "circle-color": "transparent",
      "circle-stroke-width": 3,
      "circle-stroke-color": ["coalesce", ["get", "color"], "#ffb81c"],
    },
  });
  window.OporaMapKit.addClusterLayers(map, "opora-works", "opora");
  map.addSource("opora-entrances", { type: "geojson", data: { type: "FeatureCollection", features: [] } });
  map.addLayer({
    id: "opora-entrances",
    type: "circle",
    source: "opora-entrances",
    minzoom: window.OporaMapKit.readConfig().entranceMinZoom,
    paint: {
      "circle-radius": 5,
      "circle-color": "#3d5a80",
      "circle-stroke-width": 2,
      "circle-stroke-color": "#ffffff",
    },
  });
};

const PIN_SPECS = {
  ticket: { inset: 8, fill: "#ffb81c", stroke: "#14213d", halo: "rgba(255,184,28,0.28)", haloW: 5, strokeW: 3 },
  alarm: { inset: 5, fill: "#d7263d", stroke: "#ffffff", halo: "rgba(215,38,61,0.28)", haloW: 6, strokeW: 3 },
  planned: { inset: 5, fill: "#3d5a80", stroke: "#ffffff", halo: "rgba(61,90,128,0.30)", haloW: 5, strokeW: 3 },
  done: { inset: 5, fill: "#2a9d6f", stroke: "#ffffff", halo: null, haloW: 0, strokeW: 3 },
  muted: { inset: 5, fill: "#8d96a3", stroke: "#ffffff", halo: null, haloW: 0, strokeW: 3 },
  construction: { inset: 5, fill: "#ffffff", stroke: "#3d5a80", halo: null, haloW: 0, strokeW: 3, dashed: true },
  office: { inset: 2, fill: "#14213d", stroke: "#ffb81c", halo: "rgba(20,33,61,0.20)", haloW: 6, strokeW: 4 },
  nearby: { inset: 2, fill: "#14213d", stroke: "#ffb81c", halo: "rgba(255,184,28,0.35)", haloW: 6, strokeW: 4 },
};

function pinCanvas(spec) {
  const ratio = 2;
  const logical = 40;
  const canvas = document.createElement("canvas");
  canvas.width = logical * ratio;
  canvas.height = logical * ratio;
  const ctx = canvas.getContext("2d");
  const center = canvas.width / 2;
  const radius = (14 - spec.inset) * ratio;
  const strokeW = spec.strokeW * ratio;
  if (spec.haloW && spec.halo) {
    ctx.beginPath();
    ctx.arc(center, center, radius + spec.haloW * ratio, 0, Math.PI * 2);
    ctx.fillStyle = spec.halo;
    ctx.fill();
  }
  ctx.beginPath();
  ctx.arc(center, center, Math.max(2, radius - strokeW / 2), 0, Math.PI * 2);
  ctx.fillStyle = spec.fill;
  ctx.fill();
  ctx.lineWidth = strokeW;
  ctx.strokeStyle = spec.stroke;
  ctx.setLineDash(spec.dashed ? [4 * ratio, 3 * ratio] : []);
  ctx.stroke();
  return canvas;
}

function clusterCanvas(logical, alarm) {
  const ratio = 2;
  const pad = 8;
  const canvas = document.createElement("canvas");
  canvas.width = (logical + pad * 2) * ratio;
  canvas.height = canvas.width;
  const ctx = canvas.getContext("2d");
  const center = canvas.width / 2;
  const radius = (logical / 2) * ratio;
  const strokeW = 3 * ratio;
  ctx.beginPath();
  ctx.arc(center, center, radius + 5 * ratio, 0, Math.PI * 2);
  ctx.fillStyle = alarm ? "rgba(215,38,61,0.30)" : "rgba(255,184,28,0.30)";
  ctx.fill();
  ctx.beginPath();
  ctx.arc(center, center, radius - strokeW / 2, 0, Math.PI * 2);
  ctx.fillStyle = alarm ? "#d7263d" : "#ffb81c";
  ctx.fill();
  ctx.lineWidth = strokeW;
  ctx.strokeStyle = alarm ? "#ffffff" : "#14213d";
  ctx.stroke();
  return canvas;
}

window.OporaMapKit.ensurePinIcons = function ensurePinIcons(map) {
  Object.entries(PIN_SPECS).forEach(([kind, spec]) => {
    const id = `opora-pin-${kind}`;
    if (!map.hasImage(id)) map.addImage(id, pinCanvas(spec).getContext("2d").getImageData(0, 0, 80, 80), { pixelRatio: 2 });
  });
  [36, 44, 52].forEach((size) => {
    const plain = `opora-cl-${size}`;
    const alarm = `opora-cl-alarm-${size}`;
    const pixels = (size + 16) * 2;
    if (!map.hasImage(plain)) map.addImage(plain, clusterCanvas(size, false).getContext("2d").getImageData(0, 0, pixels, pixels), { pixelRatio: 2 });
    if (!map.hasImage(alarm)) map.addImage(alarm, clusterCanvas(size, true).getContext("2d").getImageData(0, 0, pixels, pixels), { pixelRatio: 2 });
  });
};

window.OporaMapKit.addClusterLayers = function addClusterLayers(map, sourceId, prefix) {
  window.OporaMapKit.ensurePinIcons(map);
  const empty = { type: "FeatureCollection", features: [] };
  const icon = ["concat", "opora-pin-", ["coalesce", ["get", "pin"], "ticket"]];
  const badge = ["case",
    ["==", ["get", "alarm"], ["get", "point_count"]],
    ["step", ["get", "point_count"], "opora-cl-alarm-36", 10, "opora-cl-alarm-44", 100, "opora-cl-alarm-52"],
    ["step", ["get", "point_count"], "opora-cl-36", 10, "opora-cl-44", 100, "opora-cl-52"],
  ];
  map.addSource(`${prefix}-legs`, { type: "geojson", data: empty });
  map.addSource(`${prefix}-spider`, { type: "geojson", data: empty });
  map.addLayer({
    id: `${prefix}-legs`,
    type: "line",
    source: `${prefix}-legs`,
    paint: { "line-color": "#14213d", "line-width": 1.5, "line-opacity": 0.35 },
  });
  map.addLayer({
    id: `${prefix}-clusters`,
    type: "symbol",
    source: sourceId,
    filter: ["has", "point_count"],
    layout: {
      "icon-image": badge,
      "icon-allow-overlap": true,
      "icon-ignore-placement": true,
      "text-field": ["get", "point_count_abbreviated"],
      "text-font": ["Noto Sans Bold", "Noto Sans Regular"],
      "text-size": 14,
      "text-allow-overlap": true,
      "text-ignore-placement": true,
    },
    paint: {
      "text-color": ["case", ["==", ["get", "alarm"], ["get", "point_count"]], "#ffffff", "#14213d"],
    },
  });
  map.addLayer({
    id: `${prefix}-points`,
    type: "symbol",
    source: sourceId,
    filter: ["!", ["has", "point_count"]],
    layout: {
      "icon-image": icon,
      "icon-allow-overlap": true,
      "icon-ignore-placement": true,
    },
  });
  map.addLayer({
    id: `${prefix}-spider-points`,
    type: "symbol",
    source: `${prefix}-spider`,
    layout: {
      "icon-image": icon,
      "icon-allow-overlap": true,
      "icon-ignore-placement": true,
    },
  });
  map.on("movestart", () => {
    if (map._oporaFitting) return;
    window.OporaMapKit.clearSpider(map, prefix);
  });
  map.on("moveend", () => { map._oporaFitting = false; });
};

window.OporaMapKit.clearSpider = function clearSpider(map, prefix) {
  const empty = { type: "FeatureCollection", features: [] };
  map.getSource(`${prefix}-spider`)?.setData(empty);
  map.getSource(`${prefix}-legs`)?.setData(empty);
  if (map.getLayer(`${prefix}-clusters`)) map.setFilter(`${prefix}-clusters`, ["has", "point_count"]);
};

window.OporaMapKit.openCluster = function openCluster(map, sourceId, prefix, feature) {
  const source = map.getSource(sourceId);
  const clusterId = Number(feature?.properties?.cluster_id);
  if (!source?.getClusterLeaves || !Number.isFinite(clusterId)) return;
  source.getClusterLeaves(clusterId, 10000, 0, (error, leaves) => {
    if (error || !leaves?.length) return;
    const coords = leaves.map((leaf) => leaf.geometry?.coordinates).filter((coord) => Array.isArray(coord) && coord.length >= 2);
    if (!coords.length) return;
    const bounds = coords.reduce((value, coord) => value.extend(coord), new window.maplibregl.LngLatBounds(coords[0], coords[0]));
    const span = bounds.getSouthWest().distanceTo(bounds.getNorthEast());
    const camera = map.cameraForBounds(bounds, { padding: 72, maxZoom: 17 });
    if (span >= 45 && camera && camera.zoom > map.getZoom() + 0.4) {
      map._oporaFitting = true;
      window.OporaMapKit.clearSpider(map, prefix);
      map.fitBounds(bounds, { padding: 72, maxZoom: 17, duration: 500 });
      return;
    }
    if (span < 45 && map.getZoom() < 15.5) {
      map._oporaFitting = true;
      window.OporaMapKit.clearSpider(map, prefix);
      map.easeTo({ center: feature.geometry.coordinates, zoom: 16, duration: 500 });
      return;
    }
    const count = Math.min(leaves.length, 40);
    const radius = count <= 8 ? 48 : 36 + count * 3;
    const origin = map.project(feature.geometry.coordinates);
    const spiders = leaves.slice(0, count).map((leaf, index) => {
      const angle = (Math.PI * 2 * index) / count - Math.PI / 2;
      const at = map.unproject([origin.x + Math.cos(angle) * radius, origin.y + Math.sin(angle) * radius]);
      return {
        type: "Feature",
        geometry: { type: "Point", coordinates: [at.lng, at.lat] },
        properties: { ...(leaf.properties || {}), spider: true },
      };
    });
    map.getSource(`${prefix}-spider`)?.setData({ type: "FeatureCollection", features: spiders });
    map.getSource(`${prefix}-legs`)?.setData({
      type: "FeatureCollection",
      features: [{
        type: "Feature",
        properties: {},
        geometry: { type: "MultiLineString", coordinates: spiders.map((item) => [feature.geometry.coordinates, item.geometry.coordinates]) },
      }],
    });
    if (map.getLayer(`${prefix}-clusters`)) {
      map.setFilter(`${prefix}-clusters`, ["all", ["has", "point_count"], ["!=", ["get", "cluster_id"], clusterId]]);
    }
  });
};
