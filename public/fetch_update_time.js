(() => {
    const byId = (id) => document.getElementById(id);
    const index = byId("feed-index"), search = byId("feed-search"), feedback = byId("search-count");
    const dynamic = byId("plugin-feeds-body");
    const known = new Map([...index.querySelectorAll(".feed-link")].map((link) => [link.getAttribute("href"), link]));
    const labels = {jw: "教务通知", xy: "学院通知"};
    let currentManual = null;

    function el(tag, text, className) {
        const node = document.createElement(tag);
        if (text) node.textContent = text;
        if (className) node.className = className;
        return node;
    }

    function hideManual() {
        if (!currentManual) return;
        currentManual.remove();
        currentManual = null;
    }

    function manualCopy(button, link, value) {
        hideManual();
        const label = el("label", "手动复制地址", "manual-copy");
        const field = el("input", "", "uk-input");
        field.type = "text";
        field.readOnly = true;
        field.value = value;
        label.append(field);
        button.parentElement.append(label);
        currentManual = label;
        field.focus();
        field.select();
        field.addEventListener("keydown", (event) => {
            if (event.key === "Escape") { hideManual(); button.focus(); }
        });
    }

    function addCopy(link) {
        const id = link.pathname.split("/")[2];
        const detail = labels[id] ? `${labels[id]} · ${link.textContent}` : link.textContent;
        const button = el("button", "复制地址", "copy-feed uk-btn uk-btn-ghost");
        button.type = "button";
        button.setAttribute("aria-label", "复制 " + detail + " 的订阅地址");
        button.addEventListener("click", async () => {
            hideManual();
            try {
                await navigator.clipboard.writeText(link.href);
                button.textContent = "已复制";
                const row = link.closest("li");
                let note = row.querySelector("[role='status']");
                if (!note) { note = el("span", "", "screen-reader"); note.setAttribute("role", "status"); row.append(note); }
                note.textContent = detail + "的地址已复制";
                window.clearTimeout(button.resetCopy);
                button.resetCopy = window.setTimeout(() => {
                    button.textContent = "复制地址";
                    note.textContent = "";
                }, 1800);
            } catch (_) {
                manualCopy(button, link, link.href);
            }
        });
        link.parentElement.append(button);
    }

    function markFetchState(link, enabled) {
        if (enabled !== false) return;
        const badge = el("span", "down", "feed-down uk-label uk-label-secondary");
        badge.title = "抓取已关闭";
        link.setAttribute("aria-label", `${link.textContent}（抓取已关闭）`);
        link.append(badge);
    }

    function updateJump(id, visible) {
        const anchor = document.querySelector(`.catalog-nav a[href="#${CSS.escape(id)}"]`);
        if (anchor) anchor.closest("li").hidden = !visible;
    }

    function filter() {
        hideManual();
        const query = search.value.trim().toLocaleLowerCase();
        const terms = query.split(/\s+/).filter(Boolean);
        let found = 0;
        for (const group of index.querySelectorAll("[data-group]")) {
            let total = 0;
            for (const subset of group.querySelectorAll("[data-subgroup]")) {
                let count = 0;
                for (const link of subset.querySelectorAll(".feed-link")) {
                    const text = [group.dataset.terms, subset.dataset.terms, link.textContent, link.pathname]
                        .join(" ").toLocaleLowerCase();
                    const match = terms.every((term) => text.includes(term));
                    link.closest("li").hidden = !match;
                    count += Number(match);
                }
                subset.hidden = count === 0;
                if (subset.id) updateJump(subset.id, count > 0);
                total += count;
            }
            group.hidden = total === 0;
            updateJump(group.id, total > 0);
            found += total;
        }
        byId("catalog-empty").hidden = found > 0;
        feedback.textContent = query ? `${found} 个结果` : "";
    }

    async function get(path) {
        const response = await fetch(path, {headers: {"Accept": "application/json"}});
        if (!response.ok) throw new Error("请求失败");
        return response.json();
    }

    index.querySelectorAll(".feed-link").forEach(addCopy);
    byId("catalog-tools").hidden = false;
    search.addEventListener("input", filter);
    const nav = byId("catalog-navigation");
    const toggle = document.querySelector(".directory-toggle");
    const mobile = matchMedia("(max-width: 700px)");
    function setDirectory(open, returnFocus = false) {
        nav.hidden = !open;
        toggle.setAttribute("aria-expanded", String(open));
        if (returnFocus) toggle.focus();
    }
    function updateDirectory() {
        toggle.hidden = !mobile.matches;
        setDirectory(!mobile.matches);
    }
    function highlightDirectory() {
        const hash = location.hash || "#academic";
        for (const anchor of nav.querySelectorAll("a")) {
            const active = anchor.hash === hash;
            anchor.parentElement.classList.toggle("uk-active", active);
            if (active) anchor.setAttribute("aria-current", "location");
            else anchor.removeAttribute("aria-current");
        }
    }
    toggle.addEventListener("click", () => setDirectory(nav.hidden));
    nav.addEventListener("click", event => {
        if (!mobile.matches) return;
        const anchor = event.target.closest("a");
        const section = anchor && byId(anchor.hash.slice(1));
        if (!section) return;
        section.setAttribute("tabindex", "-1");
        section.focus({preventScroll: true});
        setDirectory(false);
    });
    nav.addEventListener("keydown", event => {
        if (mobile.matches && event.key === "Escape") setDirectory(false, true);
    });
    mobile.addEventListener("change", updateDirectory);
    window.addEventListener("hashchange", highlightDirectory);
    updateDirectory();
    highlightDirectory();
    filter();

    const timeFormat = new Intl.DateTimeFormat("zh-CN", {
        month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit",
        timeZone: "Asia/Shanghai", hourCycle: "h23",
    });

    function renderTime(id, stamp) {
        const row = byId(id), value = row.querySelector("time"), empty = row.querySelector("span");
        const date = new Date(stamp || NaN);
        const valid = Number.isFinite(date.getTime());
        if (valid) {
            value.dateTime = stamp;
            value.textContent = timeFormat.format(date);
        }
        value.hidden = !valid;
        if (empty) empty.hidden = valid;
        row.title = "北京时间";
        row.hidden = !valid && !empty;
    }

    get("/lastUpdated").then(({lastUpdated}) => renderTime("last_update_time", lastUpdated))
        .catch(() => { /* The timestamp is optional. */ });

    get("/api/v1/sources").then(({items, lastFetchAt}) => {
        if (lastFetchAt !== undefined) renderTime("last-fetch-time", lastFetchAt);
        for (const source of items) {
            if (typeof source.name !== "string" || !Array.isArray(source.feeds)) continue;
            const subset = el("div");
            subset.dataset.subgroup = "";
            subset.dataset.terms = source.name + " " + source.id;
            subset.append(el("h3", source.name));
            const list = el("ul", "", "feed-list uk-list");
            for (const feed of source.feeds) {
                if (typeof feed.url !== "string" || !/^\/rss\/[a-z0-9_-]+\/[a-z0-9_-]+\.rss$/i.test(feed.url) ||
                    typeof feed.name !== "string") continue;
                if (known.has(feed.url)) {
                    markFetchState(known.get(feed.url), source.refreshEnabled);
                    continue;
                }
                const item = el("li");
                const link = el("a", feed.name, "feed-link");
                link.href = feed.url;
                const view = el("a", "查看", "view-feed uk-btn uk-btn-ghost");
                view.href = "/preview?" + new URLSearchParams({rss: feed.url});
                view.setAttribute("aria-label", `查看 ${source.name} · ${feed.name}`);
                item.append(link, view);
                addCopy(link);
                markFetchState(link, source.refreshEnabled);
                list.append(item);
                known.set(feed.url, link);
            }
            if (list.childElementCount) { subset.append(list); dynamic.append(subset); }
        }
        filter();
    }).catch(() => { /* Built-in addresses remain available even if the API is offline. */ });
})();
