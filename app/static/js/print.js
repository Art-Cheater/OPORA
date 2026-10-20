/**
 * Опора — Print Hub: отправка документа, статус задания, каталог, карточка принтера, шлюзы.
 * Запуск по DOMContentLoaded и opora:navigated; каждый корень помечается data-bound.
 */
(function () {
    const csrf = () => document.querySelector('meta[name="csrf-token"]')?.content || "";
    const ZERO = "00000000-0000-0000-0000-000000000000";
    const POLL_MS = 2500;

    async function request(url, { method = "GET", body = null } = {}) {
        const headers = { "X-Requested-With": "XMLHttpRequest", Accept: "application/json" };
        if (method !== "GET") headers["X-CSRFToken"] = csrf();
        let response;
        try {
            response = await fetch(url, { method, body, headers, credentials: "same-origin", cache: "no-store" });
        } catch (error) {
            return { ok: false, error: "Нет связи с сервером. Проверьте интернет и повторите." };
        }
        let data = null;
        try {
            data = await response.json();
        } catch (error) {
            data = null;
        }
        if (!data) {
            const text = response.status === 403 ? "Недостаточно прав." : `Ошибка сервера (${response.status}).`;
            return { ok: false, status: response.status, error: text };
        }
        data.status = response.status;
        return data;
    }

    function formData(entries) {
        const fd = new FormData();
        Object.entries(entries).forEach(([key, value]) => {
            if (value !== undefined && value !== null) fd.append(key, value);
        });
        return fd;
    }

    function newKey() {
        if (window.crypto?.randomUUID) return window.crypto.randomUUID();
        return `${Date.now()}-${Math.random().toString(16).slice(2)}`;
    }

    function statusBadge(tone, label) {
        const span = document.createElement("span");
        span.className = `print-status print-status--${tone}`;
        const dot = document.createElement("span");
        dot.className = "print-status__dot";
        span.append(dot, document.createTextNode(label));
        return span;
    }

    function setError(node, message) {
        if (!node) return;
        node.textContent = message || "";
        node.classList.toggle("d-none", !message);
    }

    function setBusy(button, busy, label) {
        if (!button) return;
        if (busy) {
            button.dataset.label = button.innerHTML;
            button.disabled = true;
            button.textContent = label || "Подождите…";
        } else {
            button.disabled = false;
            if (button.dataset.label) button.innerHTML = button.dataset.label;
        }
    }

    function alive(root) {
        return root && document.body.contains(root);
    }

    // —— Карточка задания (шаг 3 и страница задания) ——
    function renderJob(body, job) {
        body.replaceChildren();
        const head = document.createElement("div");
        head.className = "print-result__head";
        const title = document.createElement("a");
        title.href = job.url;
        title.className = "print-job__title";
        title.textContent = job.title;
        head.append(title, statusBadge(job.status_tone, job.status_label));
        const meta = document.createElement("div");
        meta.className = "print-job__meta";
        meta.textContent = `${job.printer} · ${job.copies} коп.${job.pages ? ` · ${job.pages} стр.` : ""}`;
        body.append(head, meta);
        if (job.hint) {
            const hint = document.createElement("p");
            hint.className = "print-state-detail";
            hint.textContent = job.hint;
            body.append(hint);
        }
        if (job.can_cancel) {
            const cancel = document.createElement("button");
            cancel.type = "button";
            cancel.className = "btn btn-sm btn-outline-secondary";
            cancel.dataset.printCancel = job.id;
            cancel.textContent = "Отменить";
            body.append(cancel);
        }
    }

    function watchJob(root, jobUrl, onUpdate) {
        let stopped = false;
        async function tick() {
            if (stopped || !alive(root)) return;
            const data = await request(jobUrl);
            if (data.ok && data.job) {
                onUpdate(data.job);
                if (data.job.final) return;
            }
            setTimeout(tick, POLL_MS);
        }
        tick();
        return () => {
            stopped = true;
        };
    }

    function bindDecision(container, fileId, onDone) {
        if (!container || container.dataset.bound === "1") return;
        container.dataset.bound = "1";
        const act = async (action, button) => {
            setBusy(button, true);
            const data = await request(`/print/files/${fileId}/${action}`, { method: "POST" });
            setBusy(button, false);
            const note = document.createElement("p");
            note.className = data.ok ? "print-ok" : "print-error";
            note.textContent = data.ok ? data.message : data.error;
            container.replaceChildren(note);
            if (data.ok && onDone) onDone();
        };
        container.querySelector("[data-print-save]")?.addEventListener("click", (e) => act("save", e.currentTarget));
        container.querySelector("[data-print-discard]")?.addEventListener("click", (e) => {
            if (window.confirm("Удалить загруженный файл с сервера?")) act("discard", e.currentTarget);
        });
    }

    // —— Страница «Печать» ——
    function initSubmit() {
        const root = document.getElementById("printSubmit");
        if (!root || root.dataset.bound === "1") return;
        root.dataset.bound = "1";
        const form = root.querySelector("[data-print-form]");
        if (!form) return;
        const fileInput = root.querySelector("[data-print-file]");
        const drop = root.querySelector("[data-print-drop]");
        const docSelect = root.querySelector("[data-print-doc]");
        const fileCard = root.querySelector("[data-print-file-card]");
        const fileName = root.querySelector("[data-print-file-name]");
        const fileState = root.querySelector("[data-print-file-state]");
        const preview = root.querySelector("[data-print-preview]");
        const previewFrame = root.querySelector("[data-print-preview-frame]");
        const previewLink = root.querySelector("[data-print-preview-link]");
        const printerSelect = root.querySelector("[data-print-printer]");
        const printerState = root.querySelector("[data-print-printer-state]");
        const mediaWrap = root.querySelector("[data-print-media-wrap]");
        const mediaSelect = root.querySelector("[data-print-media]");
        const sidesWrap = root.querySelector("[data-print-sides-wrap]");
        const errorBox = root.querySelector("[data-print-error]");
        const submit = root.querySelector("[data-print-submit]");
        const result = root.querySelector("[data-print-result]");
        const resultBody = root.querySelector("[data-print-result-body]");
        const decision = root.querySelector("[data-print-decision]");
        let file = null;
        let pollToken = 0;
        let idempotencyKey = newKey();

        function refreshSubmit() {
            submit.disabled = !(file && !file.failed && printerSelect.value);
            submit.innerHTML = file && !file.ready && !file.failed
                ? '<i class="bi bi-hourglass-split"></i> Напечатать, когда файл будет готов'
                : '<i class="bi bi-printer"></i> Напечатать';
        }

        function showFile(item) {
            file = item;
            drop.classList.add("d-none");
            fileCard.classList.remove("d-none");
            fileName.textContent = item.name;
            fileState.textContent = item.pages ? `${item.status_label} · ${item.pages} стр.` : item.status_label;
            fileState.className = `print-file__state${item.failed ? " text-danger" : ""}`;
            if (item.ready && item.preview_url) {
                preview.classList.remove("d-none");
                if (previewFrame.dataset.src !== item.preview_url) {
                    previewFrame.dataset.src = item.preview_url;
                    previewFrame.src = item.preview_url;
                }
                previewLink.href = item.preview_url;
            } else {
                preview.classList.add("d-none");
            }
            refreshSubmit();
            if (!item.ready && !item.failed) pollFile(item.id);
        }

        function resetFile() {
            file = null;
            pollToken += 1;
            fileCard.classList.add("d-none");
            drop.classList.remove("d-none");
            preview.classList.add("d-none");
            previewFrame.removeAttribute("src");
            previewFrame.dataset.src = "";
            if (fileInput) fileInput.value = "";
            if (docSelect) docSelect.value = "";
            idempotencyKey = newKey();
            refreshSubmit();
        }

        function pollFile(id) {
            const token = ++pollToken;
            const url = root.dataset.fileUrl.replace(ZERO, id);
            const tick = async () => {
                if (token !== pollToken || !alive(root)) return;
                const data = await request(url);
                if (token !== pollToken) return;
                if (data.ok) {
                    showFile(data.file);
                    if (data.file.ready || data.file.failed) return;
                }
                setTimeout(tick, POLL_MS);
            };
            setTimeout(tick, 1200);
        }

        async function uploadFile(picked) {
            if (!picked) return;
            setError(errorBox, "");
            fileCard.classList.remove("d-none");
            drop.classList.add("d-none");
            fileName.textContent = picked.name;
            fileState.textContent = "Загружается…";
            fileState.className = "print-file__state";
            const data = await request(root.dataset.uploadUrl, { method: "POST", body: formData({ file: picked }) });
            if (!data.ok) {
                resetFile();
                setError(errorBox, data.error);
                return;
            }
            showFile(data.file);
        }

        async function pickDocument(id) {
            if (!id) return resetFile();
            setError(errorBox, "");
            fileCard.classList.remove("d-none");
            drop.classList.add("d-none");
            fileName.textContent = docSelect.selectedOptions[0]?.textContent || "Документ";
            fileState.textContent = "Готовим документ…";
            const data = await request(root.dataset.docUrl.replace(ZERO, id), { method: "POST" });
            if (!data.ok) {
                resetFile();
                setError(errorBox, data.error);
                return;
            }
            showFile(data.file);
        }

        function applyPrinter() {
            const option = printerSelect.selectedOptions[0];
            const sizes = (option?.dataset.sizes || "").split(",").filter(Boolean);
            mediaSelect.replaceChildren(...sizes.map((size) => new Option(size, size)));
            mediaWrap.classList.toggle("d-none", sizes.length < 2);
            const duplex = option?.dataset.duplex === "1";
            sidesWrap.classList.toggle("d-none", !duplex);
            if (!duplex) form.elements.sides.value = "one-sided";
            if (option && option.value) {
                printerState.classList.remove("d-none");
                printerState.replaceChildren(statusBadge(toneOf(option.dataset.status), option.dataset.statusLabel));
                const detail = option.dataset.statusDetail;
                if (detail) printerState.append(document.createTextNode(` ${detail}`));
            } else {
                printerState.classList.add("d-none");
            }
            refreshSubmit();
        }

        function toneOf(code) {
            if (code === "ready") return "ok";
            if (["busy", "unknown"].includes(code)) return "warn";
            if (["unchecked", "disabled"].includes(code)) return "muted";
            return "bad";
        }

        fileInput?.addEventListener("change", () => uploadFile(fileInput.files[0]));
        drop?.addEventListener("dragover", (event) => {
            event.preventDefault();
            drop.classList.add("is-over");
        });
        drop?.addEventListener("dragleave", () => drop.classList.remove("is-over"));
        drop?.addEventListener("drop", (event) => {
            event.preventDefault();
            drop.classList.remove("is-over");
            uploadFile(event.dataTransfer?.files?.[0]);
        });
        docSelect?.addEventListener("change", () => pickDocument(docSelect.value));
        root.querySelector("[data-print-file-reset]")?.addEventListener("click", resetFile);
        printerSelect.addEventListener("change", applyPrinter);
        applyPrinter();
        if (docSelect && root.dataset.preselectDoc && docSelect.value) pickDocument(docSelect.value);

        form.addEventListener("submit", async (event) => {
            event.preventDefault();
            if (!file || !printerSelect.value) return;
            if (!form.reportValidity()) return;
            setError(errorBox, "");
            setBusy(submit, true, "Отправляем…");
            const body = new FormData(form);
            body.set("file_id", file.id);
            body.set("idempotency_key", idempotencyKey);
            const data = await request(root.dataset.jobUrl, { method: "POST", body });
            setBusy(submit, false);
            if (!data.ok) {
                setError(errorBox, data.error);
                return;
            }
            idempotencyKey = newKey(); // следующее нажатие — уже новое задание
            result.classList.remove("d-none");
            result.scrollIntoView({ behavior: "smooth", block: "start" });
            const sentFile = file;
            watchJob(root, `${data.job.url}?format=json`, (job) => {
                renderJob(resultBody, job);
                if (job.decision_pending) {
                    decision.classList.remove("d-none");
                    bindDecision(decision, sentFile.id, () => resetFile());
                }
            });
        });
    }

    // —— Страница задания ——
    function initJob() {
        const root = document.getElementById("printJob");
        if (!root || root.dataset.bound === "1") return;
        root.dataset.bound = "1";
        const decision = root.querySelector("[data-print-decision]");
        if (decision?.dataset.file) bindDecision(decision, decision.dataset.file);
        if (root.dataset.final === "1") return;
        watchJob(root, root.dataset.jobUrl, (job) => {
            root.querySelector("[data-print-job-status]")?.replaceChildren(statusBadge(job.status_tone, job.status_label));
            const hint = root.querySelector("[data-print-job-hint]");
            if (hint) hint.textContent = job.hint || "";
            if (job.final) window.setTimeout(() => window.location.reload(), 600);
        });
    }

    // —— Действия с заданиями: отмена и повтор (делегирование) ——
    async function cancelJob(button) {
        if (!window.confirm("Отменить задание печати?")) return;
        setBusy(button, true);
        const data = await request(`/print/jobs/${button.dataset.printCancel}/cancel`, { method: "POST" });
        setBusy(button, false);
        if (!data.ok) return window.alert(data.error);
        const row = button.closest("[data-print-job]");
        if (row) row.querySelector(".print-status")?.replaceWith(statusBadge(data.job.status_tone, data.job.status_label));
        button.remove();
        if (document.getElementById("printJob")) window.location.reload();
    }

    async function retryJob(jobId, printerId, needsConfirm, button) {
        let confirmed = "";
        if (needsConfirm) {
            if (!window.confirm("Шлюз уже получал это задание — лист мог напечататься. Проверили принтер и всё равно повторить?")) return;
            confirmed = "1";
        } else if (!window.confirm("Отправить задание ещё раз?")) {
            return;
        }
        setBusy(button, true);
        const body = formData({ printer_id: printerId || "", confirm: confirmed, idempotency_key: newKey() });
        const data = await request(`/print/jobs/${jobId}/retry`, { method: "POST", body });
        setBusy(button, false);
        if (!data.ok) return window.alert(data.error);
        window.location.href = data.job.url;
    }

    function bindGlobal() {
        if (window.__oporaPrintGlobal) return;
        window.__oporaPrintGlobal = true;
        document.addEventListener("click", (event) => {
            const cancel = event.target.closest("[data-print-cancel]");
            if (cancel && cancel.closest(".print-page")) {
                event.preventDefault();
                cancelJob(cancel);
                return;
            }
            const retry = event.target.closest("[data-print-retry]");
            if (retry && retry.closest(".print-page")) {
                event.preventDefault();
                retryJob(retry.dataset.printRetry, "", retry.dataset.confirm === "1", retry);
                return;
            }
            const copy = event.target.closest("[data-print-copy]");
            if (copy) {
                const text = copy.parentElement.querySelector("[data-print-copy-src]")?.textContent || "";
                navigator.clipboard?.writeText(text).then(() => {
                    copy.textContent = "Скопировано";
                    setTimeout(() => (copy.textContent = "Копировать"), 1500);
                });
            }
        });
        document.addEventListener("submit", (event) => {
            const form = event.target;
            const retryForm = form.closest?.("[data-print-retry-form]");
            if (retryForm) {
                event.preventDefault();
                const button = retryForm.querySelector("button[type=submit]");
                retryJob(retryForm.dataset.printRetryForm, retryForm.elements.printer_id.value, retryForm.dataset.confirm === "1", button);
                return;
            }
            if (form.matches?.("form[data-confirm]") && (form.closest(".print-page") || form.closest(".modal"))) {
                if (!window.confirm(form.dataset.confirm)) event.preventDefault();
            }
        });
    }

    // —— Каталог: поиск и фильтры ——
    function initCatalog() {
        const root = document.getElementById("printCatalog");
        if (!root || root.dataset.bound === "1") return;
        root.dataset.bound = "1";
        const search = root.querySelector("[data-print-search]");
        const filters = [...root.querySelectorAll("[data-print-filter]")];
        const nothing = root.querySelector("[data-print-nothing]");
        const apply = () => {
            const q = (search?.value || "").trim().toLowerCase();
            const f = Object.fromEntries(filters.map((el) => [el.dataset.printFilter, el.value]));
            let shown = 0;
            root.querySelectorAll("[data-print-card]").forEach((card) => {
                const d = card.dataset;
                let ok = !q || d.search.includes(q);
                if (ok && f.floor) ok = d.floor === f.floor;
                if (ok && f.color) ok = d.color === f.color;
                if (ok && f.state === "ready") ok = d.state === "ready";
                if (ok && f.state === "problem") ok = !["ready", "busy"].includes(d.state);
                if (ok && f.duplex === "1") ok = d.duplex === "1";
                if (ok && f.duplex === "A3") ok = d.sizes.split(",").includes("A3");
                card.classList.toggle("d-none", !ok);
                if (ok) shown += 1;
            });
            const filtering = Boolean(q || Object.values(f).some(Boolean));
            root.querySelectorAll("[data-print-room]").forEach((room) => {
                const any = room.querySelector("[data-print-card]:not(.d-none)");
                room.classList.toggle("d-none", filtering && !any);
            });
            root.querySelectorAll("[data-print-floor]").forEach((floor) => {
                const any = floor.querySelector("[data-print-room]:not(.d-none)");
                floor.classList.toggle("d-none", filtering && !any);
            });
            nothing?.classList.toggle("d-none", !filtering || shown > 0);
        };
        search?.addEventListener("input", apply);
        filters.forEach((el) => el.addEventListener("change", apply));
        root.addEventListener("click", (event) => {
            const floorBtn = event.target.closest("[data-print-edit-floor]");
            const roomBtn = event.target.closest("[data-print-edit-room]");
            if (floorBtn) openEdit("printFloorModal", { floor_id: floorBtn.dataset.id, name: floorBtn.dataset.name, sort_order: floorBtn.dataset.sort });
            if (roomBtn) openEdit("printRoomModal", { room_id: roomBtn.dataset.id, floor_id: roomBtn.dataset.floor, name: roomBtn.dataset.name, sort_order: roomBtn.dataset.sort });
        });
        // Кнопки «+ Этаж / + Кабинет» открывают пустую форму.
        document.querySelectorAll('[data-bs-target="#printFloorModal"], [data-bs-target="#printRoomModal"]').forEach((btn) => {
            btn.addEventListener("click", () => {
                const modal = document.querySelector(btn.dataset.bsTarget);
                modal?.querySelectorAll('input[name="floor_id"], input[name="room_id"], input[name="name"]').forEach((input) => {
                    input.value = "";
                });
            });
        });
    }

    function openEdit(modalId, values) {
        const modal = document.getElementById(modalId);
        if (!modal || !window.bootstrap) return;
        Object.entries(values).forEach(([name, value]) => {
            const field = modal.querySelector(`[name="${name}"]`);
            if (field) field.value = value ?? "";
        });
        window.bootstrap.Modal.getOrCreateInstance(modal).show();
    }

    // —— Карточка принтера: проверка и тестовая печать ——
    function initPrinter() {
        const root = document.getElementById("printPrinter");
        if (!root || root.dataset.bound === "1") return;
        root.dataset.bound = "1";
        const errorBox = root.querySelector("[data-print-printer-error]");
        const statusSlot = root.querySelector("[data-print-printer-status]");
        const detail = root.querySelector("[data-print-printer-detail]");
        const probeBtn = root.querySelector("[data-print-probe]");
        const testBtn = root.querySelector("[data-print-test]");
        const testResult = root.querySelector("[data-print-test-result]");

        function render(card) {
            statusSlot?.replaceChildren(statusBadge(card.status_tone, card.status_label));
            if (detail) detail.textContent = card.status_detail || "";
        }

        function waitProbe() {
            setBusy(probeBtn, true, "Шлюз проверяет…");
            let tries = 0;
            const tick = async () => {
                if (!alive(root)) return;
                tries += 1;
                const data = await request(root.dataset.stateUrl);
                if (data.ok) {
                    render(data.printer);
                    if (!data.probe_pending) {
                        setBusy(probeBtn, false);
                        if (data.printer.status !== "unchecked") window.location.reload();
                        return;
                    }
                }
                if (tries > 120) {
                    setBusy(probeBtn, false);
                    setError(errorBox, "Шлюз не ответил. Проверьте, что программа шлюза работает.");
                    return;
                }
                setTimeout(tick, POLL_MS);
            };
            setTimeout(tick, POLL_MS);
        }

        probeBtn?.addEventListener("click", async () => {
            setError(errorBox, "");
            setBusy(probeBtn, true, "Отправляем команду…");
            const data = await request(root.dataset.probeUrl, { method: "POST" });
            if (!data.ok) {
                setBusy(probeBtn, false);
                setError(errorBox, data.error);
                return;
            }
            waitProbe();
        });
        if (root.dataset.probePending === "1") waitProbe();

        testBtn?.addEventListener("click", async () => {
            if (!window.confirm("Напечатать тестовую страницу на этом принтере?")) return;
            setError(errorBox, "");
            setBusy(testBtn, true, "Отправляем…");
            const data = await request(root.dataset.testUrl, { method: "POST", body: formData({ idempotency_key: newKey() }) });
            setBusy(testBtn, false);
            if (!data.ok) {
                setError(errorBox, data.error);
                return;
            }
            watchJob(root, `${data.job.url}?format=json`, (job) => renderJob(testResult, job));
        });
    }

    // —— Форма принтера: поля по типу подключения ——
    function initPrinterForm() {
        const form = document.getElementById("printPrinterForm");
        if (!form || form.dataset.bound === "1") return;
        form.dataset.bound = "1";
        const needsHost = (form.dataset.needsHost || "").split(",");
        const needsQueue = (form.dataset.needsQueue || "").split(",");
        const ports = JSON.parse(form.dataset.defaultPorts || "{}");
        const portInput = form.querySelector('[name="port"]');
        const queueInput = form.querySelector('[name="cups_queue"]');
        const apply = () => {
            const type = form.querySelector("[data-print-conn]:checked")?.value || "";
            form.querySelectorAll("[data-print-host]").forEach((el) => el.classList.toggle("d-none", !needsHost.includes(type)));
            form.querySelectorAll("[data-print-ipp]").forEach((el) => el.classList.toggle("d-none", type !== "network_ipp"));
            const queueShown = needsQueue.includes(type) || type === "network_ipp";
            form.querySelectorAll("[data-print-queue]").forEach((el) => el.classList.toggle("d-none", !queueShown));
            queueInput.required = needsQueue.includes(type);
            form.querySelector('[name="host"]').required = needsHost.includes(type);
            if (portInput) portInput.placeholder = ports[type] || "";
        };
        form.querySelectorAll("[data-print-conn]").forEach((el) => el.addEventListener("change", apply));
        apply();
        form.addEventListener("submit", (event) => {
            if (!form.reportValidity()) event.preventDefault();
        });
    }

    function initAll() {
        bindGlobal();
        initSubmit();
        initJob();
        initCatalog();
        initPrinter();
        initPrinterForm();
    }

    if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", initAll);
    else initAll();
    window.addEventListener("opora:navigated", initAll);
})();
