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
    clusterMaxZoom: 14,
    clusterRadius: 48,
  });
  map.addSource("opora-route", { type: "geojson", data: { type: "FeatureCollection", features: [] } });
  map.addLayer({
    id: "opora-route-line",
    type: "line",
    source: "opora-route",
    layout: { "line-cap": "round", "line-join": "round" },
    paint: { "line-color": "#c45c26", "line-width": 5, "line-opacity": 0.9 },
  });
  map.addLayer({
    id: "opora-cluster-halo",
    type: "circle",
    source: "opora-works",
    filter: ["has", "point_count"],
    paint: {
      "circle-color": "rgba(255, 184, 28, 0.30)",
      "circle-radius": ["step", ["get", "point_count"], 24, 20, 28, 100, 34],
    },
  });
  map.addLayer({
    id: "opora-clusters",
    type: "circle",
    source: "opora-works",
    filter: ["has", "point_count"],
    paint: {
      "circle-color": "#ffb81c",
      "circle-radius": ["step", ["get", "point_count"], 16, 20, 20, 100, 26],
      "circle-stroke-width": 3,
      "circle-stroke-color": "#14213d",
    },
  });
  map.addLayer({
    id: "opora-cluster-count",
    type: "symbol",
    source: "opora-works",
    filter: ["has", "point_count"],
    layout: {
      "text-field": ["get", "point_count_abbreviated"],
      "text-font": ["Noto Sans Bold", "Noto Sans Regular"],
      "text-size": 13,
    },
    paint: { "text-color": "#14213d" },
  });
  map.addLayer({
    id: "opora-point-halo",
    type: "circle",
    source: "opora-works",
    filter: ["!", ["has", "point_count"]],
    paint: {
      "circle-radius": ["case", ["==", ["get", "pin"], "ticket"], 13, 15],
      "circle-color": ["get", "halo"],
    },
  });
  map.addLayer({
    id: "opora-points",
    type: "circle",
    source: "opora-works",
    filter: ["!", ["has", "point_count"]],
    paint: {
      "circle-radius": ["case", ["==", ["get", "pin"], "ticket"], 6, 8],
      "circle-color": ["get", "color"],
      "circle-stroke-width": 3,
      "circle-stroke-color": ["get", "stroke"],
    },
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
