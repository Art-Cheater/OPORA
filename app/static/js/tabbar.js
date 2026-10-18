/**
 * Опора — нижняя панель вкладок на телефоне.
 * Только оформление: подсветка текущей вкладки, открытие существующего меню
 * и раскрытие места с активным пунктом после SPA-перехода.
 */
(function () {
    function markActive() {
        const path = window.location.pathname;
        document.querySelectorAll(".tabbar__item[data-tabbar-match]").forEach((item) => {
            const match = item.dataset.tabbarMatch;
            const active = match === "/" ? path === "/" : path.startsWith(match);
            item.classList.toggle("is-active", active);
            if (active) item.setAttribute("aria-current", "page");
            else item.removeAttribute("aria-current");
        });
    }

    // Место (раскрывающаяся группа меню) с активным пунктом открыто, остальные свёрнуты.
    // Активный пункт после SPA-перехода выставляет main.js (markSidebar).
    function syncPlaces() {
        const places = document.querySelectorAll("#sidebar details.sidebar__place");
        if (!places.length) return;
        const current = document.querySelector("#sidebar details.sidebar__place .sidebar__link.active")?.closest("details");
        places.forEach((place) => {
            const isCurrent = place === current;
            place.querySelector(".sidebar__place-head")?.classList.toggle("is-current", isCurrent);
            if (current) place.open = isCurrent;
        });
    }

    // Вкладки места над контентом. Сервер рисует их при полной загрузке;
    // после SPA-перехода (списки обновляются частично) собираем их из меню,
    // где разделы уже отфильтрованы по правам.
    function syncPlaceTabs() {
        const content = document.getElementById("appContent");
        if (!content) return;
        const old = content.querySelector(":scope > nav.place-tabs");
        const place = document.querySelector("#sidebar details.sidebar__place .sidebar__link.active")?.closest("details");
        const links = place ? [...place.querySelectorAll(".sidebar__place-items a.sidebar__link")] : [];
        if (links.length < 2) {
            old?.remove();
            return;
        }
        const tint = [...place.classList].find((c) => c.startsWith("sidebar__place--"))?.replace("sidebar__place--", "") || "neutral";
        const nav = document.createElement("nav");
        nav.className = `place-tabs place-tabs--${tint}`;
        const title = document.createElement("span");
        title.className = "place-tabs__title";
        const icon = place.querySelector(".sidebar__place-icon i");
        if (icon) title.appendChild(icon.cloneNode());
        const label = place.querySelector(".sidebar__place-head .sidebar__link-label")?.textContent.trim() || "";
        title.appendChild(document.createTextNode(label));
        nav.setAttribute("aria-label", label);
        const list = document.createElement("div");
        list.className = "place-tabs__list";
        links.forEach((link) => {
            const tab = document.createElement("a");
            tab.href = link.getAttribute("href");
            tab.className = "place-tabs__item";
            tab.textContent = link.querySelector(".sidebar__link-label")?.textContent.trim() || "";
            if (link.classList.contains("active")) {
                tab.classList.add("is-active");
                tab.setAttribute("aria-current", "page");
            }
            list.appendChild(tab);
        });
        nav.append(title, list);
        if (old) old.replaceWith(nav);
        else {
            const header = content.querySelector(":scope > .page-header");
            if (header) header.before(nav);
            else content.prepend(nav);
        }
    }

    function syncAll() {
        markActive();
        syncPlaces();
        syncPlaceTabs();
    }

    function bind() {
        const menu = document.querySelector("[data-tabbar-menu]");
        if (menu && menu.dataset.bound !== "1") {
            menu.dataset.bound = "1";
            menu.addEventListener("click", () => {
                document.getElementById("sidebarToggle")?.click();
            });
        }
        markActive();
    }

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", bind);
    } else {
        bind();
    }
    window.addEventListener("opora:navigated", syncAll);
    window.addEventListener("popstate", syncAll);
})();
