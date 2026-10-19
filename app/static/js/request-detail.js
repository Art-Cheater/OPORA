/* Read-only карта Request/Defect на MapLibre. */
window.OporaRequestDetail = (() => {
  let inflight, detailMap;
  function completion(root = document) {
    const panel = root.querySelector("[data-request-completion]");
    const open = root.querySelector("[data-request-completion-open]");
    if (!panel || panel.dataset.bound === "1") return;
    panel.dataset.bound = "1";
    open?.addEventListener("click", () => {
      panel.hidden = false;
      panel.querySelector("input, select, textarea")?.focus();
      panel.scrollIntoView({ block: "nearest", behavior: "smooth" });
    });
    panel.querySelector("[data-request-completion-cancel]")?.addEventListener("click", () => { panel.hidden = true; });
    panel.querySelector("form")?.addEventListener("submit", async (event) => {
      event.preventDefault();
      const form = event.currentTarget;
      const submit = form.querySelector("button[type='submit'], input[type='submit']");
      const prior = panel.querySelector(".js-completion-error"); prior?.remove();
      if (submit) submit.disabled = true;
      try {
        const response = await fetch(form.action, {
          method: "POST", body: new FormData(form), credentials: "same-origin",
          headers: { "X-Requested-With": "XMLHttpRequest", Accept: "application/json" },
        });
        const body = await response.json().catch(() => ({}));
        if (!response.ok || !body.success) throw new Error(body.message || "Не удалось сохранить выполнение");
        window.OporaNav?.invalidate?.("/requests/");
        window.OporaNav?.invalidate?.("/defects/");
        window.OporaNav?.go?.(window.location.href, "Обновление заявки");
      } catch (error) {
        const alert = document.createElement("div");
        alert.className = "alert alert-danger js-completion-error col-12 mb-0";
        alert.textContent = error?.message || "Не удалось сохранить выполнение";
        form.prepend(alert);
      } finally { if (submit) submit.disabled = false; }
    });
  }
  function status(text, error = false) { const el = document.getElementById("requestMapStatus"); if (el) { el.textContent = text || ""; el.classList.toggle("text-danger", error); } }
  function external(lat, lng) { const link = document.getElementById("requestMapExternal"); if (link) { link.href = `https://www.openstreetmap.org/?mlat=${lat}&mlon=${lng}#map=17/${lat}/${lng}`; link.classList.remove("d-none"); } }
  async function paint(lat, lng, address) {
    const node = document.getElementById("requestMap"); if (!node) return;
    const kit = window.OporaMapKit;
    if (!kit?.createMap) { status("Карта недоступна: не удалось загрузить MapLibre.", true); return; }
    kit.destroyMap(detailMap); detailMap = null; node.replaceChildren();
    try {
      detailMap = await kit.createMap(node, { center: [lng, lat], zoom: 16, onError: () => status("Не удалось загрузить карту.", true) });
    } catch { status("Карта недоступна: не удалось загрузить MapLibre.", true); return; }
    new window.maplibregl.Marker({ element: kit.pinElement({ type: "request", address }), anchor: "center" })
      .setLngLat([lng, lat])
      .setPopup(new window.maplibregl.Popup({ offset: 16, className: "opora-pin-popup" }).setHTML(kit.popupHtml({ type: "request", address: address || "Точка" })))
      .addTo(detailMap);
    external(lat, lng); status(address ? `Точка: ${address}` : "");
  }
  function coords(node) { const lat = Number(node?.dataset.lat), lng = Number(node?.dataset.lng); return Number.isFinite(lat) && Number.isFinite(lng) ? { lat, lng } : null; }
  function feedback(root = document) {
    root.querySelectorAll("form[data-feedback-form]").forEach((form) => {
      if (form.dataset.bound === "1") return;
      form.dataset.bound = "1";
      form.addEventListener("submit", async (event) => {
        event.preventDefault();
        const submit = form.querySelector("button[type='submit'], input[type='submit']");
        const prior = form.querySelector(".js-feedback-error");
        prior?.remove();
        if (submit) submit.disabled = true;
        try {
          const response = await fetch(form.action, {
            method: "POST",
            body: new FormData(form),
            credentials: "same-origin",
            headers: { "X-Requested-With": "XMLHttpRequest", Accept: "application/json" },
          });
          const body = await response.json().catch(() => ({}));
          if (!response.ok || !body.success) throw new Error(body.message || "Не удалось отправить обратную связь");
          window.OporaNav?.invalidate?.("/requests/");
          window.OporaNav?.go?.(window.location.href, "Обновление заявки");
        } catch (error) {
          const alert = document.createElement("div");
          alert.className = "alert alert-danger js-feedback-error mb-2";
          alert.textContent = error?.message || "Не удалось отправить обратную связь";
          form.prepend(alert);
        } finally {
          if (submit) submit.disabled = false;
        }
      });
    });
  }
  async function init() {
    completion();
    feedback();
    const node = document.getElementById("requestMap"); if (!node || inflight) return;
    const current = coords(node), address = node.dataset.address || "";
    if (current) return paint(current.lat, current.lng, address);
    if (!node.dataset.coordsUrl) return status("Координаты не заданы.", true);
    status("Определяем координаты по адресу…");
    inflight = fetch(node.dataset.coordsUrl, { headers: { "X-Requested-With": "XMLHttpRequest", Accept: "application/json" } })
      .then((response) => response.json().then((body) => ({ response, body })))
      .then(({ response, body }) => { if (!response.ok || !body.success) throw new Error(body.message || "Не удалось определить координаты"); node.dataset.lat = body.latitude; node.dataset.lng = body.longitude; return paint(Number(body.latitude), Number(body.longitude), body.address || address); })
      .catch((error) => status(error.message || "Не удалось показать карту по адресу.", true)).finally(() => inflight = null);
    return inflight;
  }
  function destroy() { window.OporaMapKit?.destroyMap?.(detailMap); detailMap = null; inflight = null; }
  document.addEventListener("DOMContentLoaded", init); window.addEventListener("opora:navigated", init); window.addEventListener("opora:before-navigate", destroy);
  return { init, destroy };
})();
