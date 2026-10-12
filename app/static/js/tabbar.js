/**
 * Опора — нижняя панель вкладок на телефоне.
 * Только оформление: подсветка текущей вкладки и открытие существующего меню.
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
    window.addEventListener("opora:navigated", markActive);
    window.addEventListener("popstate", markActive);
})();
