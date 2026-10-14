/* Обследование объекта: свои опоры + серая подложка городских (IRZ), без записи в мониторинг. */
window.OporaObjectSurvey = (() => {
  const KIND_COLOR = { existing: "#6c757d", planned: "#198754" };
  const TYPE_LABEL = { concrete: "ЖБ", metal: "Металлическая", other: "Другое" };
  const KIND_LABEL = { existing: "Существующая", planned: "Новая" };
  let map, markers = new Map(), geoWatch, cityTimer, root, poles = [], loosePhotos = [], selectedId = null, noteTimer = 0;

  function csrf() {
    return document.querySelector('meta[name="csrf-token"]')?.content || "";
  }
  function headers(json = true) {
    const out = { "X-Requested-With": "XMLHttpRequest", Accept: "application/json", "X-CSRFToken": csrf() };
    if (json) out["Content-Type"] = "application/json";
    return out;
  }
  function canEdit() { return root?.dataset.canEdit === "1"; }
  function status(text, error = false) {
    const el = root?.querySelector("[data-survey-status]");
    if (!el) return;
    el.textContent = text || "";
    el.classList.toggle("text-danger", error);
  }
  function selectedKind() {
    return root?.querySelector('input[name="surveyKind"]:checked')?.value || "existing";
  }
  function selectedType() {
    return root?.querySelector('input[name="surveyType"]:checked')?.value || "metal";
  }
  function existingMode() { return selectedKind() === "existing"; }
  function esc(value) {
    return String(value ?? "").replace(/[&<>"']/g, (ch) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[ch]));
  }
  function fmtCoord(lat, lng) {
    return `${Number(lat).toFixed(6)}, ${Number(lng).toFixed(6)}`;
  }
  function q(selector) { return root?.querySelector(selector); }
  function poleUrl(id) {
    return `${root.dataset.polesUrl.replace(/\.json$/, "")}/${id}`;
  }
  function polePhotosUrl(id) {
    return root.dataset.polesUrl.replace(/poles\.json$/, `poles/${id}/photos`);
  }
  function displayNumber(pole) {
    return pole.pole_number || String(pole.sequence);
  }

  async function api(url, options = {}) {
    const response = await fetch(url, { credentials: "same-origin", ...options });
    const body = await response.json().catch(() => ({}));
    if (!response.ok || body.success === false) throw new Error(body.message || "Не удалось сохранить.");
    return body;
  }

  function applyPayload(body) {
    if (body.poles) poles = body.poles;
    if (body.photos) loosePhotos = body.photos;
    paintSummary(body.summary);
    paintList();
    paintLoosePhotos();
    paintEditor();
    syncMarkers();
  }

  function paintSummary(summary) {
    const el = q("[data-survey-summary]");
    if (!el || !summary) return;
    el.textContent = `Существующих: ${summary.existing} · Новых: ${summary.planned} · Всего: ${summary.total}`;
  }

  function flagBadges(pole) {
    if (pole.kind !== "existing") return "—";
    const items = (pole.flags || []).map((flag) => `<span class="object-survey-flag">${esc(flag.label)}</span>`);
    return items.length ? items.join(" ") : "—";
  }

  function paintList() {
    const body = q("[data-survey-list]");
    if (!body) return;
    const cols = canEdit() ? 8 : 7;
    if (!poles.length) {
      body.innerHTML = `<tr><td colspan="${cols}" class="text-muted">Опор пока нет. Поставьте точку по GPS или кликом по карте.</td></tr>`;
      return;
    }
    body.innerHTML = poles.map((pole) => {
      const kindOpts = Object.entries(KIND_LABEL).map(([value, label]) =>
        `<option value="${value}"${value === pole.kind ? " selected" : ""}>${label}</option>`).join("");
      const typeOpts = Object.entries(TYPE_LABEL).map(([value, label]) =>
        `<option value="${value}"${value === pole.pole_type ? " selected" : ""}>${label}</option>`).join("");
      const kindCell = canEdit()
        ? `<select class="form-select form-select-sm" data-survey-field="kind" data-id="${esc(pole.id)}">${kindOpts}</select>`
        : esc(KIND_LABEL[pole.kind] || pole.kind);
      const typeCell = canEdit()
        ? `<select class="form-select form-select-sm" data-survey-field="pole_type" data-id="${esc(pole.id)}">${typeOpts}</select>`
        : esc(TYPE_LABEL[pole.pole_type] || pole.pole_type);
      const del = canEdit()
        ? `<button type="button" class="btn btn-sm btn-outline-danger" data-survey-del="${esc(pole.id)}" aria-label="Удалить">×</button>`
        : "";
      const acc = pole.accuracy_m != null ? ` · ±${Math.round(pole.accuracy_m)} м` : "";
      const note = pole.note ? esc(pole.note) : "—";
      return `<tr class="object-survey-row${pole.id === selectedId ? " is-selected" : ""}" data-survey-row="${esc(pole.id)}">
        <td class="text-nowrap">${esc(displayNumber(pole))}</td>
        <td>${kindCell}</td>
        <td>${typeCell}</td>
        <td class="small">${flagBadges(pole)}</td>
        <td class="small">${note}</td>
        <td class="small">${pole.photo_count || 0}</td>
        <td class="small">${esc(fmtCoord(pole.lat, pole.lng))}${acc}</td>
        ${canEdit() ? `<td class="text-end">${del}</td>` : ""}
      </tr>`;
    }).join("");
  }

  function thumbsHtml(items, canDelete) {
    if (!items.length) return '<div class="text-muted small">Фотографий нет.</div>';
    return items.map((item) => `
      <div class="object-survey-thumb">
        <button type="button" class="object-survey-thumb__open" data-survey-preview="${esc(item.preview_url)}" data-survey-preview-name="${esc(item.name)}">
          <img src="${esc(item.preview_url)}" alt="${esc(item.name)}" loading="lazy">
        </button>
        ${canDelete ? `<button type="button" class="btn btn-sm btn-outline-secondary object-survey-thumb__del" data-survey-photo-del="${esc(item.delete_url)}" aria-label="Удалить фото">×</button>` : ""}
      </div>`).join("");
  }

  function paintLoosePhotos() {
    const box = q("[data-survey-loose-photos]");
    if (box) box.innerHTML = thumbsHtml(loosePhotos, canEdit());
  }

  function paintEditor() {
    const editor = q("[data-survey-editor]");
    if (!editor) return;
    const pole = poles.find((item) => item.id === selectedId);
    if (!pole) {
      editor.hidden = true;
      return;
    }
    editor.hidden = false;
    const title = q("[data-survey-editor-title]");
    if (title) title.textContent = `${KIND_LABEL[pole.kind] || pole.kind} · ${TYPE_LABEL[pole.pole_type] || pole.pole_type} · № ${displayNumber(pole)}`;
    const existingBox = q("[data-survey-editor-existing]");
    if (existingBox) existingBox.hidden = pole.kind !== "existing";
    const number = q("[data-survey-editor-number]");
    const note = q("[data-survey-editor-note]");
    const keep = q("[data-survey-editor-keep-wires]");
    const high = q("[data-survey-editor-high-voltage]");
    const cabinets = q("[data-survey-editor-cabinets]");
    if (number && document.activeElement !== number) number.value = pole.pole_number || "";
    if (note && document.activeElement !== note) note.value = pole.note || "";
    if (keep) keep.checked = Boolean(pole.keep_wires);
    if (high) high.checked = Boolean(pole.high_voltage);
    if (cabinets) cabinets.checked = Boolean(pole.has_cabinets);
    const photos = q("[data-survey-editor-photos]");
    if (photos) photos.innerHTML = thumbsHtml(pole.photos || [], canEdit());
  }

  function toggleExistingFields() {
    const box = q("[data-survey-existing-fields]");
    if (box) box.hidden = !existingMode();
  }

  function placementExtras() {
    const extra = { note: q("[data-survey-note]")?.value || "" };
    if (!existingMode()) return extra;
    extra.pole_number = q("[data-survey-number]")?.value || "";
    extra.keep_wires = Boolean(q("[data-survey-keep-wires]")?.checked);
    extra.high_voltage = Boolean(q("[data-survey-high-voltage]")?.checked);
    extra.has_cabinets = Boolean(q("[data-survey-cabinets]")?.checked);
    return extra;
  }

  function bumpNumber() {
    const input = q("[data-survey-number]");
    if (!input) return;
    const raw = String(input.value || "").trim();
    if (!/^\d+$/.test(raw)) return;
    input.value = String(Number(raw) + 1);
  }

  function popupHtml(pole) {
    const flags = (pole.flags || []).map((flag) => flag.label).join(", ");
    const note = pole.note ? `\n${pole.note}` : "";
    const photos = pole.photo_count ? `\nФото: ${pole.photo_count}` : "";
    const extra = flags ? `\n${flags}` : "";
    return `№${displayNumber(pole)} · ${KIND_LABEL[pole.kind] || pole.kind} · ${TYPE_LABEL[pole.pole_type] || pole.pole_type}${extra}${note}${photos}`;
  }

  function markerColor(kind) {
    return KIND_COLOR[kind] || KIND_COLOR.existing;
  }

  function upsertMarker(pole) {
    if (!map || !window.maplibregl) return;
    const prev = markers.get(pole.id);
    prev?.remove();
    const marker = new window.maplibregl.Marker({ color: markerColor(pole.kind), draggable: canEdit() })
      .setLngLat([pole.lng, pole.lat])
      .setPopup(new window.maplibregl.Popup({ offset: 12 }).setText(popupHtml(pole)))
      .addTo(map);
    marker._surveyId = pole.id;
    marker.getElement().addEventListener("click", (event) => {
      event.stopPropagation();
      selectPole(pole.id);
    });
    if (canEdit()) {
      marker.on("dragend", () => {
        const pos = marker.getLngLat();
        patchPole(pole.id, { lat: pos.lat, lng: pos.lng, source: "manual" });
      });
    }
    markers.set(pole.id, marker);
  }

  function syncMarkers() {
    const ids = new Set(poles.map((pole) => pole.id));
    [...markers.keys()].forEach((id) => {
      if (!ids.has(id)) {
        markers.get(id)?.remove();
        markers.delete(id);
      }
    });
    poles.forEach(upsertMarker);
  }

  function clearMarkers() {
    markers.forEach((marker) => marker.remove());
    markers.clear();
  }

  function selectPole(id) {
    selectedId = id;
    paintList();
    paintEditor();
    const marker = markers.get(id);
    if (marker && map) {
      const pos = marker.getLngLat();
      map.easeTo({ center: [pos.lng, pos.lat], zoom: Math.max(map.getZoom(), 17) });
    }
  }

  async function reload() {
    const body = await api(root.dataset.polesUrl);
    applyPayload(body);
    return body;
  }

  async function createAt(lat, lng, extra = {}) {
    if (!canEdit()) return;
    status("Сохраняем опору…");
    try {
      const body = await api(root.dataset.polesUrl, {
        method: "POST",
        headers: headers(),
        body: JSON.stringify({
          kind: selectedKind(),
          pole_type: selectedType(),
          lat,
          lng,
          source: extra.source || "manual",
          accuracy_m: extra.accuracy_m,
          ...placementExtras(),
        }),
      });
      if (existingMode()) bumpNumber();
      const note = q("[data-survey-note]");
      if (note) note.value = "";
      await reload();
      if (body.pole?.id) selectPole(body.pole.id);
      const acc = extra.accuracy_m != null ? ` Точность GPS ±${Math.round(extra.accuracy_m)} м.` : "";
      status(`Опора №${displayNumber(body.pole || {})} поставлена.${acc}`.trim());
    } catch (error) {
      status(error.message || "Не удалось поставить опору.", true);
    }
  }

  async function patchPole(id, payload) {
    try {
      await api(`${poleUrl(id)}.json`, {
        method: "PATCH",
        headers: headers(),
        body: JSON.stringify(payload),
      });
      await reload();
      if (selectedId === id) paintEditor();
    } catch (error) {
      status(error.message || "Не удалось изменить опору.", true);
      reload().catch(() => undefined);
    }
  }

  async function deletePole(id) {
    if (!window.confirm("Удалить эту опору с карты обследования?")) return;
    try {
      await api(`${poleUrl(id)}/delete`, {
        method: "POST",
        headers: headers(false),
      });
      if (selectedId === id) selectedId = null;
      await reload();
      status("Опора удалена.");
    } catch (error) {
      status(error.message || "Не удалось удалить опору.", true);
    }
  }

  async function uploadFiles(url, fileList) {
    const files = [...fileList].filter((file) => file && file.name);
    if (!files.length) return;
    const data = new FormData();
    files.forEach((file) => data.append("files", file));
    status("Загружаем фото…");
    try {
      const body = await api(url, { method: "POST", headers: headers(false), body: data });
      applyPayload(body);
      status(`Загружено фото: ${files.length}.`);
    } catch (error) {
      status(error.message || "Не удалось загрузить фото.", true);
    }
  }

  async function deletePhoto(url) {
    if (!window.confirm("Удалить это фото?")) return;
    try {
      const body = await api(url, { method: "POST", headers: headers(false) });
      applyPayload(body);
      status("Фото удалено.");
    } catch (error) {
      status(error.message || "Не удалось удалить фото.", true);
    }
  }

  function openPreview(url, name) {
    const modal = document.getElementById("filePreviewModal");
    if (modal && window.bootstrap?.Modal) {
      const title = document.getElementById("filePreviewModalTitle");
      const body = document.getElementById("filePreviewModalBody");
      const dl = document.getElementById("filePreviewDownload");
      if (title) title.textContent = name || "Фото";
      if (body) body.innerHTML = `<img src="${esc(url)}" alt="" class="img-fluid rounded" style="max-height:70vh">`;
      if (dl) dl.href = url;
      window.bootstrap.Modal.getOrCreateInstance(modal).show();
      return;
    }
    window.open(url, "_blank", "noopener");
  }

  function citySource() {
    if (!map?.getSource("survey-city-poles")) {
      map.addSource("survey-city-poles", { type: "geojson", data: { type: "FeatureCollection", features: [] } });
      map.addLayer({
        id: "survey-city-poles",
        type: "circle",
        source: "survey-city-poles",
        minzoom: 14,
        paint: {
          "circle-radius": 4,
          "circle-color": "#94a3b8",
          "circle-stroke-width": 1,
          "circle-stroke-color": "#ffffff",
          "circle-opacity": 0.85,
        },
      });
    }
  }

  async function refreshCity() {
    if (!map || map.getZoom() < 13.9 || !root?.dataset.cityUrl) return;
    const b = map.getBounds();
    const bbox = [b.getWest(), b.getSouth(), b.getEast(), b.getNorth()].map((v) => v.toFixed(5)).join(",");
    try {
      const response = await fetch(`${root.dataset.cityUrl}?bbox=${bbox}`, {
        credentials: "same-origin",
        headers: { Accept: "application/json", "X-Requested-With": "XMLHttpRequest" },
      });
      const data = await response.json().catch(() => ({ features: [] }));
      if (!map?.getSource("survey-city-poles")) return;
      map.getSource("survey-city-poles").setData({
        type: "FeatureCollection",
        features: data.features || [],
      });
    } catch {
      /* подложка необязательна */
    }
  }

  function placeByGps() {
    if (!navigator.geolocation) {
      status("Геолокация в этом браузере недоступна.", true);
      return;
    }
    status("Определяем координаты…");
    navigator.geolocation.getCurrentPosition(
      (pos) => {
        const { latitude, longitude, accuracy } = pos.coords;
        map?.easeTo({ center: [longitude, latitude], zoom: Math.max(map.getZoom(), 18) });
        if (accuracy > 20) status(`Точность GPS ±${Math.round(accuracy)} м — точку можно поправить руками.`);
        createAt(latitude, longitude, { source: "gps", accuracy_m: accuracy });
      },
      (error) => {
        const messages = {
          1: "Нет разрешения на геолокацию. Разрешите доступ к местоположению для этого сайта.",
          2: "Координаты недоступны. Выйдите на улицу или проверьте GPS.",
          3: "Не дождались ответа GPS. Повторите попытку.",
        };
        status(messages[error.code] || "Не удалось определить позицию.", true);
      },
      { enableHighAccuracy: true, timeout: 20000, maximumAge: 5000 },
    );
  }

  async function setupMap() {
    const node = document.getElementById("objectSurveyMap");
    const kit = window.OporaMapKit;
    if (!node || !kit?.createMap) {
      status("Карта недоступна.", true);
      return;
    }
    kit.destroyMap(map);
    map = null;
    node.replaceChildren();
    const lat = Number(root.dataset.lat), lng = Number(root.dataset.lng);
    const center = Number.isFinite(lat) && Number.isFinite(lng) ? [lng, lat] : undefined;
    map = await kit.createMap(node, { center, zoom: center ? 17 : undefined, onError: () => status("Не удалось загрузить карту.", true) });
    if (window.maplibregl?.GeolocateControl) {
      map.addControl(new window.maplibregl.GeolocateControl({
        positionOptions: { enableHighAccuracy: true },
        trackUserLocation: true,
        showUserHeading: true,
      }), "top-right");
    }
    citySource();
    map.on("load", () => { citySource(); refreshCity(); });
    map.on("moveend", () => {
      window.clearTimeout(cityTimer);
      cityTimer = window.setTimeout(refreshCity, 280);
    });
    if (canEdit()) {
      map.on("click", (event) => {
        if (event.originalEvent?.target?.closest?.(".maplibregl-marker")) return;
        createAt(event.lngLat.lat, event.lngLat.lng, { source: "manual" });
      });
    }
    await reload();
    const coords = [...markers.values()].map((marker) => marker.getLngLat());
    if (coords.length > 1) {
      const bounds = coords.reduce((value, coord) => value.extend(coord), new window.maplibregl.LngLatBounds(coords[0], coords[0]));
      map.fitBounds(bounds, { padding: 48, maxZoom: 18 });
    }
    status(canEdit() ? "Клик по карте или кнопка GPS — поставить опору." : "Просмотр обследования.");
  }

  function editorPayload() {
    return {
      pole_number: q("[data-survey-editor-number]")?.value || "",
      note: q("[data-survey-editor-note]")?.value || "",
      keep_wires: Boolean(q("[data-survey-editor-keep-wires]")?.checked),
      high_voltage: Boolean(q("[data-survey-editor-high-voltage]")?.checked),
      has_cabinets: Boolean(q("[data-survey-editor-cabinets]")?.checked),
    };
  }

  function bindList() {
    q("[data-survey-list]")?.addEventListener("change", (event) => {
      const field = event.target.closest("[data-survey-field]");
      if (!field) return;
      event.stopPropagation();
      patchPole(field.dataset.id, { [field.dataset.surveyField]: field.value });
    });
    q("[data-survey-list]")?.addEventListener("click", (event) => {
      const btn = event.target.closest("[data-survey-del]");
      if (btn) {
        event.stopPropagation();
        deletePole(btn.getAttribute("data-survey-del"));
        return;
      }
      if (event.target.closest("select,button,a,input")) return;
      const row = event.target.closest("[data-survey-row]");
      if (row) selectPole(row.getAttribute("data-survey-row"));
    });
    q("[data-survey-gps]")?.addEventListener("click", placeByGps);
    root.querySelectorAll('input[name="surveyKind"]').forEach((input) => {
      input.addEventListener("change", toggleExistingFields);
    });
    q("[data-survey-editor-close]")?.addEventListener("click", () => {
      selectedId = null;
      paintList();
      paintEditor();
    });
    ["[data-survey-editor-number]", "[data-survey-editor-note]"].forEach((selector) => {
      q(selector)?.addEventListener("input", () => {
        if (!selectedId || !canEdit()) return;
        window.clearTimeout(noteTimer);
        noteTimer = window.setTimeout(() => patchPole(selectedId, editorPayload()), 400);
      });
    });
    ["[data-survey-editor-keep-wires]", "[data-survey-editor-high-voltage]", "[data-survey-editor-cabinets]"].forEach((selector) => {
      q(selector)?.addEventListener("change", () => {
        if (selectedId && canEdit()) patchPole(selectedId, editorPayload());
      });
    });
    q("[data-survey-editor-files]")?.addEventListener("change", (event) => {
      if (!selectedId) return;
      uploadFiles(polePhotosUrl(selectedId), event.target.files).finally(() => { event.target.value = ""; });
    });
    q("[data-survey-loose-files]")?.addEventListener("change", (event) => {
      uploadFiles(root.dataset.photosUrl, event.target.files).finally(() => { event.target.value = ""; });
    });
    root.addEventListener("click", (event) => {
      const preview = event.target.closest("[data-survey-preview]");
      if (preview) {
        openPreview(preview.getAttribute("data-survey-preview"), preview.getAttribute("data-survey-preview-name"));
        return;
      }
      const del = event.target.closest("[data-survey-photo-del]");
      if (del) deletePhoto(del.getAttribute("data-survey-photo-del"));
    });
    toggleExistingFields();
  }

  async function init() {
    const next = document.querySelector("[data-object-survey]");
    if (!next || next.dataset.bound === "1") return;
    root = next;
    root.dataset.bound = "1";
    bindList();
    try {
      await setupMap();
    } catch (error) {
      status(error.message || "Не удалось открыть карту обследования.", true);
    }
  }

  function destroy() {
    window.clearTimeout(cityTimer);
    window.clearTimeout(noteTimer);
    if (geoWatch != null && navigator.geolocation) navigator.geolocation.clearWatch(geoWatch);
    geoWatch = null;
    cityTimer = null;
    noteTimer = 0;
    poles = [];
    loosePhotos = [];
    selectedId = null;
    clearMarkers();
    window.OporaMapKit?.destroyMap?.(map);
    map = null;
    if (root) delete root.dataset.bound;
    root = null;
  }

  document.addEventListener("DOMContentLoaded", init);
  window.addEventListener("opora:navigated", init);
  window.addEventListener("opora:before-navigate", destroy);
  return { init, destroy };
})();
