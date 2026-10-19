/**
 * Опора — навигация по местам и нижняя панель на телефоне.
 * Только оформление: после SPA-перехода (main.js уже отметил активный пункт
 * в #sidebar) подсвечивает место в шапке, показывает группу иконок текущего
 * места, пересобирает вкладки места и отмечает вкладку нижней панели.
 */
(function () {
    function markTabbar() {
        const path = window.location.pathname;
        document.querySelectorAll(".tabbar__item[data-tabbar-match]").forEach((item) => {
            const match = item.dataset.tabbarMatch;
            const active = match === "/" ? path === "/" : path.startsWith(match);
            item.classList.toggle("is-active", active);
            if (active) item.setAttribute("aria-current", "page");
            else item.removeAttribute("aria-current");
        });
    }

    function currentGroup() {
        return document.querySelector("#sidebar .sidebar__group .sidebar__link.active")?.closest(".sidebar__group") || null;
    }

    function syncPlaces(group) {
        const key = group?.dataset.place || "";
        document.querySelectorAll("#sidebar .sidebar__group").forEach((g) => {
            g.classList.toggle("is-current", g === group);
        });
        document.querySelectorAll(".places-nav__item[data-place-nav]").forEach((pill) => {
            const on = pill.dataset.placeNav === key;
            pill.classList.toggle("is-active", on);
            if (on) pill.setAttribute("aria-current", "page");
            else pill.removeAttribute("aria-current");
        });
    }

    // Вкладки места над контентом. Сервер рисует их при полной загрузке;
    // после SPA-перехода (списки обновляются частично) собираем их из
    // группы текущего места — там разделы уже отфильтрованы по правам.
    function syncPlaceTabs(group) {
        const content = document.getElementById("appContent");
        if (!content) return;
        const old = content.querySelector(":scope > nav.place-tabs");
        const links = group ? [...group.querySelectorAll("a.sidebar__link")] : [];
        if (links.length < 2) {
            old?.remove();
            return;
        }
        const tint = [...group.classList].find((c) => c.startsWith("sidebar__place--"))?.replace("sidebar__place--", "") || "neutral";
        const titleSrc = group.querySelector(".sidebar__group-title");
        const label = titleSrc?.textContent.trim() || "";
        const nav = document.createElement("nav");
        nav.className = `place-tabs place-tabs--${tint}`;
        nav.setAttribute("aria-label", label);
        const title = document.createElement("span");
        title.className = "place-tabs__title";
        const icon = titleSrc?.querySelector("i");
        if (icon) title.appendChild(icon.cloneNode());
        title.appendChild(document.createTextNode(label));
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

    // На узком экране вкладки прокручиваются: показываем активную целиком.
    function revealActiveTab() {
        const nav = document.querySelector("#appContent > nav.place-tabs");
        const tab = nav?.querySelector(".place-tabs__item.is-active");
        if (!nav || !tab || nav.scrollWidth <= nav.clientWidth) return;
        const navBox = nav.getBoundingClientRect();
        const tabBox = tab.getBoundingClientRect();
        const offset = tabBox.left - navBox.left + nav.scrollLeft;
        nav.scrollLeft = Math.max(0, offset - (nav.clientWidth - tabBox.width) / 2);
    }

    function syncAll() {
        markTabbar();
        const group = currentGroup();
        syncPlaces(group);
        syncPlaceTabs(group);
        revealActiveTab();
    }

    function bind() {
        const menu = document.querySelector("[data-tabbar-menu]");
        if (menu && menu.dataset.bound !== "1") {
            menu.dataset.bound = "1";
            menu.addEventListener("click", () => {
                document.getElementById("sidebarToggle")?.click();
            });
        }
        markTabbar();
        revealActiveTab();
    }

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", bind);
    } else {
        bind();
    }
    window.addEventListener("opora:navigated", syncAll);
    window.addEventListener("popstate", syncAll);
})();
