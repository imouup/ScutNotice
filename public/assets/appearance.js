// Blocking, same-origin script: select the palette before the first paint.
(() => {
    const key = "scutnotice-theme";
    const root = document.documentElement;
    const system = matchMedia("(prefers-color-scheme: dark)");
    let choice;
    try { choice = localStorage.getItem(key); } catch (_) { /* Storage is optional. */ }
    if (choice !== "light" && choice !== "dark") choice = null;

    function apply() {
        const dark = choice ? choice === "dark" : system.matches;
        root.classList.toggle("dark", dark);
        const meta = document.querySelector('meta[name="theme-color"]');
        if (meta) meta.content = dark ? "#181717" : "#ffffff";
        for (const control of document.querySelectorAll("[data-theme-toggle]")) {
            control.setAttribute("aria-pressed", String(dark));
            control.title = dark ? "切换到浅色模式" : "切换到深色模式";
        }
    }

    apply();
    system.addEventListener("change", apply);
    window.addEventListener("storage", event => {
        if (event.key === key) {
            choice = ["light", "dark"].includes(event.newValue) ? event.newValue : null;
            apply();
        }
    });
    document.addEventListener("DOMContentLoaded", () => {
        for (const control of document.querySelectorAll("[data-theme-toggle]")) {
            control.hidden = false;
            control.addEventListener("click", () => {
                choice = root.classList.contains("dark") ? "light" : "dark";
                try { localStorage.setItem(key, choice); } catch (_) { /* Works for this page. */ }
                apply();
            });
        }
        apply();
    });
})();
