/* Единая карта OPORA. OporaOpsMap — совместимый alias. Слои живут в js/map. */
window.OporaMap = (() => {
  const kit = () => window.OporaMapKit;
  let map = null;
  let container = null;
  let points = [];
  let route = null;
  let routeNote = "";
  let routeError = false;
  let routeKey = "";
  let selected = null;
  let hasFitted = false;
  let fetchController = null;
  let entranceController = null;
  let routeController = null;
  let entranceTimer = 0;
  let popup = null;
  const nearbyIds = new Set();

  function status(text, error = false) {
    const node = document.getElementById("opsMapStatus");
    if (node) {
      node.textContent = text;
      node.classList.toggle("text-danger", error);
    }
  }

  function decorated(rows) {
    return (rows || []).map((point) => ({
      ...point,
      nearby: nearbyIds.has(String(point.entity_id || point.id)) && !(point.in_plan === true || point.in_plan === "true"),
    }));
  }

  function showPopup(lib, lngLat, html) {
    popup?.remove();
    popup = new lib.Popup({ maxWidth: "300px", offset: 16, className: "opora-pin-popup" })
      .setLngLat(lngLat)
      .setHTML(html)
      .addTo(map);
  }

  function bindInteractions(lib) {
    map.on("click", "opora-clusters", (event) => {
      const feature = map.queryRenderedFeatures(event.point, { layers: ["opora-clusters"] })[0];
      if (!feature) return;
      map.getSource("opora-works").getClusterExpansionZoom(feature.properties.cluster_id, (error, zoom) => {
        if (!error) map.easeTo({ center: feature.geometry.coordinates, zoom });
      });
    });
    let openingPoint = false;
    const openPoint = (event) => {
      if (openingPoint) return;
      openingPoint = true;
      queueMicrotask(() => { openingPoint = false; });
      const feature = event.features?.[0];
      if (!feature) return;
      const point = { ...feature.properties, lat: feature.geometry.coordinates[1], lng: feature.geometry.coordinates[0] };
      selected = point;
      map.getSource("opora-selected").setData(kit().collection([point]));
      showPopup(lib, feature.geometry.coordinates, kit().popupHtml(point));
      container.dispatchEvent(new CustomEvent("opora:select-work", { bubbles: true, detail: { point } }));
    };
    map.on("click", "opora-points", openPoint);
    map.on("click", "opora-point-halo", openPoint);
    map.on("click", "opora-entrances", (event) => {
      const feature = event.features?.[0];
      if (!feature) return;
      const props = feature.properties || {};
      const esc = kit().escapeHtml;
      const house = props.address_text || [props.street, props.house].filter(Boolean).join(", д. ");
      const entrance = props.ref ? esc(props.ref) : "номер не указан";
      const kind = props.entrance_type && props.entrance_type !== "yes" ? `<div class="opora-pin__addr">Вход: ${esc(props.entrance_type)}</div>` : "";
      const named = props.name ? `<div class="opora-pin__addr">${esc(props.name)}</div>` : "";
      showPopup(lib, feature.geometry.coordinates, `<div class="opora-pin"><div class="opora-pin__head"><strong>Подъезд</strong></div><div class="opora-pin__addr">Дом: ${esc(house || "—")}</div><div class="opora-pin__addr">Подъезд: ${entrance}</div>${kind}${named}</div>`);
    });
    ["opora-clusters", "opora-cluster-halo", "opora-points", "opora-point-halo", "opora-entrances"].forEach((layer) => {
      map.on("mouseenter", layer, () => { map.getCanvas().style.cursor = "pointer"; });
      map.on("mouseleave", layer, () => { map.getCanvas().style.cursor = ""; });
    });
    map.on("moveend", scheduleEntrances);
  }

  function scheduleEntrances() {
    window.clearTimeout(entranceTimer);
    entranceTimer = window.setTimeout(loadEntrances, 300);
  }

  function loadEntrances() {
    if (!map?.isStyleLoaded()) return;
    const zoom = map.getZoom();
    const minimum = kit().readConfig().entranceMinZoom;
    if (zoom < minimum) {
      map.getSource("opora-entrances")?.setData({ type: "FeatureCollection", features: [] });
      return;
    }
    const bounds = map.getBounds();
    const params = new URLSearchParams({
      min_lat: bounds.getSouth(),
      max_lat: bounds.getNorth(),
      min_lon: bounds.getWest(),
      max_lon: bounds.getEast(),
      zoom: String(zoom),
    });
    entranceController?.abort();
    entranceController = new AbortController();
    fetch(`/api/geo/entrances?${params}`, { headers: { Accept: "application/json" }, signal: entranceController.signal })
      .then((response) => (response.ok ? response.json() : null))
      .then((data) => {
        if (data?.geojson) map.getSource("opora-entrances")?.setData(data.geojson);
      })
      .catch((error) => {
        if (error.name !== "AbortError") map.getSource("opora-entrances")?.setData({ type: "FeatureCollection", features: [] });
      });
  }

  function hasRouteGeometry(geometry) {
    if (!geometry || !Array.isArray(geometry.coordinates)) return false;
    if (geometry.type === "LineString") return geometry.coordinates.length > 1;
    if (geometry.type === "MultiLineString") return geometry.coordinates.some((line) => Array.isArray(line) && line.length > 1);
    return false;
  }

  function routeStops(rows) {
    return (rows || []).filter((point) => {
      if (point.routable === false || point.routable === "false") return false;
      const lat = Number(point.lat);
      const lng = Number(point.lng);
      return Number.isFinite(lat) && Number.isFinite(lng);
    });
  }

  function routeCoordinates(geometry) {
    if (!hasRouteGeometry(geometry)) return [];
    if (geometry.type === "LineString") return geometry.coordinates;
    return geometry.coordinates.flat();
  }

  function formatRoute(body) {
    const distance = Number(body.distance_m || 0);
    const duration = Number(body.duration_s || 0);
    const parts = [];
    if (distance) parts.push(`${(distance / 1000).toFixed(1).replace(".", ",")} км`);
    if (duration) parts.push(`${Math.max(1, Math.ceil(duration / 60))} мин`);
    return parts.length ? `Около ${parts.join(" · ")}` : "Маршрут построен";
  }

  function updatePlanDistance() {
    const node = document.getElementById("planRouteSummary");
    if (!node || container?.dataset.kind !== "plan") return;
    if (routeError && routeNote) {
      node.textContent = routeNote;
      return;
    }
    if (hasRouteGeometry(route) && routeNote) {
      node.textContent = routeNote;
      return;
    }
    if (routeStops(points).length < 2) {
      node.textContent = "Маршрут не построен: меньше двух точек с координатами.";
      return;
    }
    node.textContent = "Считаем километраж…";
  }

  function maybeBuildRoute() {
    const kind = container?.dataset.kind;
    if (kind !== "plan" && kind !== "route") return;
    const stops = routeStops(points);
    const key = stops.map((point) => `${Number(point.lat).toFixed(5)},${Number(point.lng).toFixed(5)}`).join(";");
    if (key === routeKey) return;
    routeKey = key;
    routeController?.abort();
    route = null;
    routeNote = "";
    routeError = false;
    render();
    if (stops.length < 2) return;
    routeController = new AbortController();
    const current = key;
    window.OporaMapKit.routing.build(
      stops.map((point) => ({ lat: Number(point.lat), lon: Number(point.lng), id: point.id })),
      { signal: routeController.signal },
    ).then((body) => {
      if (current !== routeKey || !hasRouteGeometry(body.geometry)) {
        if (current === routeKey) throw new Error(body.message || "Не удалось построить маршрут.");
        return;
      }
      route = body.geometry;
      routeNote = formatRoute(body);
      routeError = false;
      render({ fit: true });
    }).catch((error) => {
      if (error.name === "AbortError" || current !== routeKey) return;
      route = null;
      routeNote = error.message || "Не удалось построить маршрут.";
      routeError = true;
      render();
    });
  }

  function render({ fit = false } = {}) {
    updatePlanDistance();
    if (!map?.isStyleLoaded()) return;
    const rows = decorated(points);
    map.getSource("opora-works")?.setData(kit().collection(rows));
    map.getSource("opora-selected")?.setData(selected ? kit().collection([selected]) : kit().collection([]));
    map.getSource("opora-route")?.setData({
      type: "FeatureCollection",
      features: hasRouteGeometry(route) ? [{ type: "Feature", geometry: route, properties: {} }] : [],
    });
    const coords = kit().collection(rows).features.map((feature) => feature.geometry.coordinates).concat(routeCoordinates(route));
    if ((fit || !hasFitted) && coords.length) {
      if (coords.length === 1) map.jumpTo({ center: coords[0], zoom: 16 });
      else {
        const bounds = coords.reduce((value, coord) => value.extend(coord), new window.maplibregl.LngLatBounds(coords[0], coords[0]));
        map.fitBounds(bounds, { padding: 36, maxZoom: 16, duration: 0 });
      }
      hasFitted = true;
    }
    const legend = container?.dataset.kind === "workbench"
      ? "Синие — заявки, красные — дефекты, зелёные — в плане, бирюзовые — рядом."
      : "";
    const base = coords.length
      ? `Отметок на карте: ${kit().collection(rows).features.length}. ${legend}`.trim()
      : "Координаты не заданы.";
    status(routeNote ? `${base} ${routeNote}` : base, routeError);
    map.resize();
  }

  function destroy() {
    fetchController?.abort();
    entranceController?.abort();
    window.clearTimeout(entranceTimer);
    fetchController = null;
    entranceController = null;
    routeController?.abort();
    routeController = null;
    popup?.remove();
    popup = null;
    kit().destroyMap?.(map);
    map = null;
    container = null;
    points = [];
    route = null;
    routeNote = "";
    routeError = false;
    routeKey = "";
    selected = null;
    hasFitted = false;
  }

  function init() {
    const node = document.getElementById("opsMap");
    if (!node) {
      destroy();
      return Promise.resolve(false);
    }
    if (map && container === node) {
      map.resize();
      return Promise.resolve(true);
    }
    destroy();
    container = node;
    status("Загрузка карты…");
    return kit().createMap(node, {
      onError: (message) => status(typeof message === "string" ? message : "Не удалось загрузить карту.", true),
    }).then((created) => {
      if (container !== node) {
        kit().destroyMap(created);
        return false;
      }
      map = created;
      kit().addWorkLayers(map);
      bindInteractions(window.maplibregl);
      render();
      if (node.dataset.src) reload(node.dataset.src);
      scheduleEntrances();
      return true;
    }).catch(() => {
      status("Карта недоступна: не удалось загрузить MapLibre.", true);
      return false;
    });
  }

  function reload(url, { fit = false } = {}) {
    const target = url || container?.dataset.src;
    if (!target) return Promise.resolve();
    fetchController?.abort();
    fetchController = new AbortController();
    return fetch(target, { headers: { Accept: "application/json" }, signal: fetchController.signal })
      .then((response) => {
        if (!response.ok) throw new Error("map response");
        return response.json();
      })
      .then((data) => {
        points = data.points || data.geojson?.features?.map((feature) => ({
          ...feature.properties,
          lng: feature.geometry.coordinates[0],
          lat: feature.geometry.coordinates[1],
        })) || [];
        if (selected && !points.some((point) => String(point.id || point.entity_id) === String(selected.id))) selected = null;
        const supplied = hasRouteGeometry(data.geometry) || Boolean(data.route_error);
        if (hasRouteGeometry(data.geometry)) {
          route = data.geometry;
          routeNote = formatRoute(data);
          routeError = false;
          routeKey = "server";
        } else if (data.route_error) {
          route = null;
          routeNote = data.route_error;
          routeError = true;
          routeKey = "server";
        }
        render({ fit: fit || !hasFitted || supplied });
        map?.resize();
        if (!supplied) maybeBuildRoute();
        return data;
      })
      .catch((error) => {
        if (error.name !== "AbortError") status("Не удалось загрузить данные карты.", true);
      });
  }

  function setPoints(rows) {
    points = rows || [];
    if (selected && !points.some((point) => String(point.id || point.entity_id) === String(selected.id))) selected = null;
    render();
    maybeBuildRoute();
  }

  function setNearby(ids) {
    nearbyIds.clear();
    (ids || []).forEach((id) => nearbyIds.add(String(id)));
    render();
  }

  function fitCoordinates(coords) {
    if (!map?.isStyleLoaded() || coords.length < 2) return;
    const bounds = coords.reduce((value, coord) => value.extend(coord), new window.maplibregl.LngLatBounds(coords[0], coords[0]));
    map.fitBounds(bounds, { padding: 48, maxZoom: 15, duration: 0 });
  }

  function setRoute(routePoints, geometry, meta) {
    route = hasRouteGeometry(geometry) ? geometry : null;
    routeNote = route && meta ? formatRoute(meta) : "";
    routeError = false;
    render();
    if (route) fitCoordinates(routeCoordinates(route));
    return (routePoints || []).filter((point) => point.lat != null && point.lng != null).length;
  }

  function clearRoute() {
    routeController?.abort();
    routeController = null;
    route = null;
    routeNote = "";
    routeError = false;
    routeKey = "";
    render();
  }

  function fitAll() {
    hasFitted = false;
    render({ fit: true });
  }

  return {
    init,
    destroy,
    reload,
    setPoints,
    setNearby,
    setRoute,
    clearRoute,
    fitAll,
    ensureAssets: () => kit().ensureAssets(),
    getMap: () => map,
  };
})();
window.OporaOpsMap = window.OporaMap;
(() => {
  const boot = () => window.OporaMap.init();
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", boot);
  else boot();
  window.addEventListener("opora:navigated", boot);
  window.addEventListener("opora:before-navigate", () => window.OporaMap.destroy());
})();
