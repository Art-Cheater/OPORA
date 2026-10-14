window.OporaTasks = {
  _timer: null,
  destroy() {
    if (this._timer) window.clearInterval(this._timer);
    this._timer = null;
    document.getElementById("taskDesk")?.removeAttribute("data-tasks-bound");
  },
  init() {
    const root = document.getElementById("taskDesk");
    if (!root || root.dataset.tasksBound === "1") return;
    root.dataset.tasksBound = "1";
    this._paintTimers(root);
    if (this._timer) window.clearInterval(this._timer);
    this._timer = window.setInterval(() => this._paintTimers(root), 1000);
    const compose = root.querySelector("[data-task-compose]");
    document.querySelector("[data-task-compose-open]")?.addEventListener("click", () => {
      if (!compose) return;
      compose.hidden = false;
      compose.querySelector("input, textarea, select")?.focus();
    });
    compose?.querySelector("[data-task-compose-close]")?.addEventListener("click", () => {
      compose.hidden = true;
    });
    root.querySelectorAll("[data-link-box]").forEach((box) => this._bindLinks(root, box));
    root.querySelectorAll("[data-task-files]").forEach((input) => {
      input.addEventListener("change", () => {
        const names = [...input.files].map((file) => file.name);
        const label = input.closest(".task-drop")?.querySelector("[data-file-names]");
        if (label) label.textContent = names.length ? names.join(", ") : "Ничего не выбрано";
      });
    });
  },
  _paintTimers(root) {
    root.querySelectorAll(".task-timer").forEach((node) => {
      const value = node.querySelector(".task-timer__value");
      const caption = node.querySelector(".task-timer__caption");
      const ring = node.querySelector(".task-timer__ring");
      const dueRaw = node.dataset.due || "";
      const open = node.dataset.open === "1";
      const status = node.dataset.status || "";
      const progress = String(node.dataset.progress || "0");
      if (ring) ring.style.setProperty("--progress", progress);
      if (value) value.textContent = progress + "%";
      if (!dueRaw) {
        node.dataset.state = status === "done" ? "done" : "ok";
        if (caption) caption.textContent = status === "done" ? "выполнена" : "бессрочная";
        return;
      }
      const due = new Date(dueRaw).getTime();
      const now = Date.now();
      const left = due - now;
      if (!open) {
        node.dataset.state = status === "done" ? "done" : "ok";
        if (caption) caption.textContent = status === "done" ? "выполнена · " + this._when(due) : this._when(due);
        return;
      }
      if (left < 0) {
        node.dataset.state = "overdue";
        if (caption) caption.textContent = "просрочено " + this._clock(-left);
        return;
      }
      node.dataset.state = left < 24 * 3600 * 1000 ? "soon" : "ok";
      if (caption) caption.textContent = "до " + this._when(due) + " · " + this._clock(left);
    });
  },
  _clock(ms) {
    const total = Math.floor(Math.abs(ms) / 1000);
    const days = Math.floor(total / 86400);
    const hours = Math.floor((total % 86400) / 3600);
    const minutes = Math.floor((total % 3600) / 60);
    const seconds = total % 60;
    const hh = String(hours).padStart(2, "0");
    const mm = String(minutes).padStart(2, "0");
    const ss = String(seconds).padStart(2, "0");
    if (days > 0) return days + "д " + hh + ":" + mm;
    return hh + ":" + mm + ":" + ss;
  },
  _when(stamp) {
    return new Date(stamp).toLocaleString("ru-RU", {
      day: "2-digit",
      month: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
      timeZone: "Europe/Moscow",
    });
  },
  _bindLinks(root, box) {
    const query = box.querySelector("[data-link-query]");
    const type = box.querySelector("[data-link-type]");
    const hits = box.querySelector("[data-link-hits]");
    const picked = box.querySelector("[data-link-picked]");
    if (!query || !type || !hits || !picked) return;
    let timer = null;
    const renderHits = (items) => {
      hits.hidden = !items.length;
      hits.innerHTML = items.map((item) => {
        return `<button type="button" data-id="${item.id}" data-label="${this._esc(item.label)}" data-type="${this._esc(item.entity_type)}">${this._esc(item.type_label)} · ${this._esc(item.label)}</button>`;
      }).join("");
    };
    query.addEventListener("input", () => {
      window.clearTimeout(timer);
      timer = window.setTimeout(() => {
        const q = query.value.trim();
        if (q.length < 1) {
          hits.hidden = true;
          hits.innerHTML = "";
          return;
        }
        const url = new URL(root.dataset.lookupUrl, window.location.origin);
        url.searchParams.set("type", type.value);
        url.searchParams.set("q", q);
        fetch(url, { headers: { Accept: "application/json", "X-Requested-With": "XMLHttpRequest" } })
          .then((res) => res.json())
          .then((data) => renderHits(data.items || []))
          .catch(() => { hits.hidden = true; });
      }, 220);
    });
    hits.addEventListener("click", (event) => {
      const button = event.target.closest("button");
      if (!button) return;
      const id = button.dataset.id;
      if (picked.querySelector(`[data-picked="${id}"]`)) return;
      const chip = document.createElement("span");
      chip.className = "task-chip";
      chip.dataset.picked = id;
      chip.innerHTML = `${this._esc(button.dataset.label)} <button type="button" aria-label="Убрать">×</button>
        <input type="hidden" name="link_type" value="${this._esc(button.dataset.type)}">
        <input type="hidden" name="link_id" value="${this._esc(id)}">
        <input type="hidden" name="link_label" value="${this._esc(button.dataset.label)}">`;
      chip.querySelector("button").addEventListener("click", () => chip.remove());
      picked.appendChild(chip);
      query.value = "";
      hits.hidden = true;
      hits.innerHTML = "";
    });
  },
  _esc(value) {
    return String(value ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/"/g, "&quot;");
  },
};

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", () => window.OporaTasks.init());
} else {
  window.OporaTasks.init();
}
