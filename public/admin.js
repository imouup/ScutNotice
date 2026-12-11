(() => {
    const select = (id) => document.getElementById(id);
    const list = select("source-list"), detail = select("source-detail"), split = select("work-split");
    const editor = select("editor"), form = select("source-form"), fields = select("plugin-options");
    const preview = select("preview"), save = select("save-editor");
    const previewStatus = select("preview-status"), previewItems = select("preview-items");
    const editorError = select("editor-error"), search = select("source-search"), archived = select("show-archived");
    const views = [...document.querySelectorAll("[data-view]")];
    const detailPanel = detail.closest("section");
    const queueGroups = [["running", "抓取中"], ["waiting", "等待抓取"], ["scheduled", "计划抓取"]];
    const isNarrow = matchMedia("(max-width: 700px)");
    const dateFmt = new Intl.DateTimeFormat("zh-CN", {
        month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", timeZone: "Asia/Shanghai", hourCycle: "h23",
    });
    let rows = [], plugins = new Map(), view = "queue", activeId = null, drilled = false, editing = null;
    let fetchQueue = null;
    let previewVersion = 0, previewWorking = false, saving = false, loading = false, quietLoading = false;

    function el(tag, text, className) {
        const node = document.createElement(tag);
        if (text) node.textContent = text;
        if (className) node.className = className;
        return node;
    }

    function report(text) {
        select("work-feedback").textContent = text;
    }

    async function api(path, body) {
        const response = await fetch(path, body ? {
            method: "POST",
            headers: {"Content-Type": "application/json", "X-ScutNotice-Admin": "1"},
            body: JSON.stringify(body),
        } : {});
        const data = (response.headers.get("content-type") || "").includes("application/json")
            ? await response.json() : {};
        if (!response.ok) throw new Error(data.error || "请求失败，请重试。");
        return data;
    }

    function status(r) {
        if (r.archived) return ["idle", "已归档"];
        if (r.pluginStatus === "missing") return ["error", "插件已移除"];
        if (r.pluginStatus === "unavailable") return ["error", "插件不可用"];
        if (r.pluginStatus === "invalid_config") return ["setup", "需要重新配置"];
        if (r.configured === false) return ["setup", "待配置"];
        if (!r.enabled) return ["idle", "已暂停"];
        if (r.claimed_until > Date.now() / 1000) return ["idle", "抓取中"];
        if (r.last_error) return ["error", "抓取失败"];
        return r.last_success ? ["good", "正常"] : ["idle", "待首次抓取"];
    }

    const queued = (row) => ["error", "setup"].includes(status(row)[0]);

    function time(value) {
        if (!value) return el("span", "—", "muted");
        const date = new Date(value);
        if (!Number.isFinite(date.getTime())) return el("span", "—", "muted");
        const node = el("time", dateFmt.format(date));
        node.dateTime = value;
        return node;
    }

    function makeButton(label, click, primary = false) {
        const button = el("button", label, primary ? "uk-btn uk-btn-primary primary-button" : "uk-btn uk-btn-default quiet-button");
        button.type = "button";
        button.addEventListener("click", () => click(button));
        return button;
    }

    function badge(row) {
        const [tone, label] = status(row);
        return el("span", label, "uk-label uk-label-secondary work-status " + tone);
    }

    function shownRows() {
        if (view === "fetch") return [];
        if (view === "queue") return rows.filter(queued);
        const query = search.value.trim().toLocaleLowerCase();
        return rows.filter((row) => (archived.checked || !row.archived) &&
            (!query || (row.label + " " + row.id).toLocaleLowerCase().includes(query)));
    }

    function rowButton(row, anchor) {
        const item = el("li");
        const button = el("button", "", "source-choice");
        button.type = "button";
        button.dataset.source = row.id;
        button.setAttribute("aria-current", String(row.id === activeId && (!isNarrow.matches || drilled)));
        const text = el("span", "", "choice-text");
        text.append(el("strong", row.label), badge(row));
        const chevron = el("span", "›", "choice-chevron");
        chevron.setAttribute("aria-hidden", "true");
        button.append(text, chevron);
        button.addEventListener("click", () => {
            if (saving) return;
            if (activeId !== row.id) closeEdit();
            activeId = row.id;
            drilled = true;
            renderList();
            renderDetail();
            if (!isNarrow.matches) rowControl(row.id)?.focus();
            else focusHeading();
        });
        item.append(button);
        anchor.append(item);
    }

    function rowControl(id) {
        return id ? list.querySelector(`[data-source="${CSS.escape(id)}"]`) : null;
    }
    function focusHeading() { (detail.querySelector("h2") || select("source-back")).focus(); }

    function renderList() {
        for (const button of views) {
            const active = button.dataset.view === view;
            button.setAttribute("aria-pressed", String(active));
            button.parentElement.classList.toggle("uk-active", active);
        }
        const visible = shownRows();
        const showingFetch = view === "fetch";
        split.classList.toggle("showing-fetch", showingFetch);
        detailPanel.setAttribute("aria-label", showingFetch ? "抓取队列" : "所选来源");
        select("source-list-heading").hidden = showingFetch;
        list.hidden = showingFetch;
        select("inventory-tools").hidden = view !== "all";
        const total = rows.filter(queued).length;
        const count = select("queue-count");
        count.textContent = total;
        count.hidden = total === 0;
        list.replaceChildren();
        split.classList.toggle("drilled", drilled && Boolean(activeId));
        if (showingFetch) return;
        if (!visible.length) {
            const text = view === "queue" ? "没有待处理来源" : "没有匹配的来源";
            list.append(el("p", text, "list-message"));
        }
        if (view === "queue") {
            for (const [tone, title] of [["error", "异常"], ["setup", "待配置"]]) {
                const group = visible.filter((row) => status(row)[0] === tone);
                if (!group.length) continue;
                list.append(el("h2", title, "queue-group"));
                const ul = el("ul", "", "uk-nav uk-nav-default source-choices");
                group.forEach((row) => rowButton(row, ul));
                list.append(ul);
            }
        } else if (visible.length) {
            const ul = el("ul", "", "uk-nav uk-nav-default source-choices");
            visible.forEach((row) => rowButton(row, ul));
            list.append(ul);
        }
    }

    function safeLink(url) {
        return typeof url === "string" && /^https?:\/\//i.test(url) ? url : "";
    }

    function renderFetchQueue() {
        const heading = el("h2", "抓取队列");
        heading.tabIndex = -1;
        detail.append(heading);
        if (!fetchQueue) {
            detail.append(el("p", "尚未读取队列。", "muted"));
            return;
        }
        for (const [key, title] of queueGroups) {
            const section = el("section", "", "fetch-group");
            const jobs = fetchQueue[key] ?? [];
            const titleRow = el("h3", title);
            titleRow.append(el("span", String(jobs.length), "fetch-count"));
            section.append(titleRow);
            if (!jobs.length) {
                section.append(el("p", "暂无", "muted"));
            } else {
                const entries = el("ul", "", "fetch-jobs uk-list");
                for (const {id, label, startedAt, dueAt} of jobs) {
                    const item = el("li");
                    const button = el("button", "", "fetch-job");
                    button.type = "button";
                    const timestamp = startedAt || (dueAt ? new Date(dueAt * 1000).toISOString() : null);
                    button.append(el("span", label), timestamp ? time(timestamp) :
                        el("span", key === "waiting" ? "等待调度" : "—", "muted"));
                    button.addEventListener("click", () => {
                        search.value = "";
                        view = "all";
                        activeId = id;
                        drilled = true;
                        render();
                        focusHeading();
                    });
                    item.append(button);
                    entries.append(item);
                }
                section.append(entries);
            }
            detail.append(section);
        }
    }

    function renderLastFetch(row) {
        const section = el("section", "", "last-fetch");
        section.append(el("h3", "上一次抓取结果"));
        const result = row.lastFetch;
        if (!result) {
            section.append(el("p", "尚无已完成的抓取。", "muted"));
            return section;
        }
        const failed = result.error !== null;
        const outcome = el("p", "", "fetch-outcome");
        outcome.append(el("span", failed ? "失败" : "成功",
            "uk-label work-status " + (failed ? "error" : "good")));
        if (result.completedAt) outcome.append(time(result.completedAt));
        if (!failed && result.count !== null) outcome.append(el("span", `抓到 ${result.count} 条`));
        if (!failed && result.newCount !== null) outcome.append(el("span", `新增 ${result.newCount} 条`));
        section.append(outcome);
        if (failed) section.append(el("p", result.error, "error-text"));
        if (result.sample.length) {
            const sample = el("ul", "", "preview-items uk-list");
            for (const notice of result.sample) {
                const line = el("li");
                const href = safeLink(notice.url);
                const title = el(href ? "a" : "span", notice.title);
                if (href) title.href = href;
                line.append(title, time(notice.publishedAt));
                sample.append(line);
            }
            section.append(sample);
            if (result.count > result.sample.length) {
                section.append(el("p", `仅显示前 ${result.sample.length} 条`, "muted"));
            }
        }
        return section;
    }

    function renderDetail() {
        if (editing) return;
        const row = rows.find((r) => r.id === activeId);
        detail.replaceChildren();
        if (view === "fetch") { renderFetchQueue(); return; }
        if (!row) {
            const empty = el("div", "", "detail-empty");
            empty.append(el("h2", view === "queue" ? "没有待处理来源" : "请选择来源"));
            if (view === "queue") empty.append(makeButton("查看全部来源", () => switchView("all", true)));
            detail.append(empty);
            return;
        }

        const plugin = plugins.get(row.pluginId || row.id);
        const heading = el("h2", row.label);
        heading.tabIndex = -1;
        const headingBar = el("header", "", "detail-heading");
        const identity = el("div");
        identity.append(heading, el("p", [row.id, plugin?.version ? "v" + plugin.version : ""].filter(Boolean).join(" · "), "work-subline"));
        headingBar.append(identity, badge(row));
        detail.append(headingBar);

        if (row.pluginError) {
            const diagnosis = el("div", "", "diagnosis uk-alert uk-alert-destructive");
            diagnosis.append(el("h3", "来源状态"), el("p", row.pluginError));
            detail.append(diagnosis);
        }

        const ready = !row.pluginStatus || row.pluginStatus === "ready";
        const configured = row.configured !== false;
        const canConfigure = plugin?.available && plugin.configurable !== false &&
            (!configured || plugin.fields?.length || row.pluginStatus === "invalid_config");

        const toolbar = el("div", "", "detail-actions");
        const action = (label, name, primary = false) => makeButton(label, (button) => apply(row, button, {action: name}), primary);
        if (row.archived) {
            toolbar.append(action("恢复来源", "restore", true));
        } else {
            if (canConfigure) toolbar.append(makeButton(configured ? "编辑配置" : "配置来源", () => openEditor(row, plugin), !ready));
            if (configured && ready && row.enabled) toolbar.append(action(status(row)[0] === "error" ? "重试抓取" : "立即抓取", "refresh", status(row)[0] === "error"));
            if (configured && ready && !row.enabled) toolbar.append(action("启用抓取", "enable", true));
            if (configured && row.enabled) toolbar.append(action("暂停", "pause"));
            if (configured && !row.builtin) toolbar.append(action("归档", "archive"));
        }
        if (configured) {
            const rss = el("a", "RSS", "inline-link uk-btn uk-btn-ghost");
            const id = encodeURIComponent(row.id);
            rss.href = `/rss/${id}/${id}_0.rss`;
            toolbar.append(rss);
        }
        if (toolbar.childElementCount) detail.append(toolbar);

        if (!configured && plugin?.description) detail.append(el("p", plugin.description, "work-description"));
        detail.append(renderLastFetch(row));
        if (configured) {
            const facts = el("dl", "", "source-facts");
            for (const [title, value] of [["最近尝试", row.last_attempt], ["最近成功", row.last_success], ["最近收录", row.last_new]]) {
                const pair = el("div");
                const valueNode = el("dd");
                valueNode.append(time(value));
                pair.append(el("dt", title), valueNode);
                facts.append(pair);
            }
            const accordion = el("ul", "", "uk-accordion run-history");
            const item = el("li", "", "uk-open");
            const toggle = el("a", "抓取记录", "uk-accordion-title");
            toggle.href = "#";
            const icon = el("span", "⌄", "uk-accordion-icon");
            icon.setAttribute("aria-hidden", "true");
            toggle.append(icon);
            const history = el("div", "", "uk-accordion-content");
            history.append(facts);
            item.append(toggle, history);
            accordion.append(item);
            if (window.UIkit?.accordion) {
                const reduce = matchMedia("(prefers-reduced-motion: reduce)").matches;
                accordion.setAttribute("data-uk-accordion", reduce ? "duration: 0; animation: false" : "duration: 200");
                detail.append(accordion);
            } else {
                detail.append(facts);
            }
            if (!row.archived) {
                const schedule = el("form", "", "schedule-form");
                const label = el("label", "间隔（分钟）");
                const input = el("input", "", "uk-input");
                Object.assign(input, {type: "number", min: "5", max: "10080", value: row.interval_minutes, required: true});
                label.append(input);
                const button = el("button", "保存间隔", "uk-btn uk-btn-default quiet-button");
                button.type = "submit";
                schedule.append(label, button);
                schedule.addEventListener("submit", (event) => {
                    event.preventDefault();
                    apply(row, button, {action: "interval", interval: Number(input.value)});
                });
                detail.append(schedule);
            }
        }
        detail.append(el("p", "", "action-note"));
    }

    function clearMismatch() {
        const visible = view === "queue"
            ? [...rows.filter((r) => status(r)[0] === "error"), ...rows.filter((r) => status(r)[0] === "setup")]
            : shownRows();
        if (visible.some((r) => r.id === activeId)) return;
        activeId = isNarrow.matches ? null : (visible[0]?.id ?? null);
        drilled = false;
    }
    function render() { renderList(); renderDetail(); }

    async function load(quiet = false) {
        if (loading || (quiet && quietLoading)) return false;
        if (quiet) {
            quietLoading = true;
        } else {
            loading = true;
            select("reload").disabled = true;
            list.setAttribute("aria-busy", "true");
        }
        try {
            const data = await api("/api/admin/sources");
            if (quiet && (loading || view !== "fetch" || detail.contains(document.activeElement))) return false;
            fetchQueue = data.fetchQueue || null;
            rows = data.items;
            plugins = new Map((data.plugins || []).map((p) => [p.id, p]));
            clearMismatch();
            render();
            return true;
        } catch (error) {
            if (quiet) return false;
            report(error.message);
            if (!rows.length) {
                list.replaceChildren(el("p", error.message, "list-message error-text"));
                detail.replaceChildren(el("p", "无法读取来源状态。请刷新重试。", "list-message"));
            } else {
                const note = detail.querySelector(".action-note");
                if (note) {
                    note.textContent = error.message;
                    note.classList.add("error-text");
                }
            }
            return false;
        } finally {
            if (quiet) {
                quietLoading = false;
            } else {
                loading = false;
                select("reload").disabled = false;
                list.setAttribute("aria-busy", "false");
            }
        }
    }

    async function apply(row, button, body) {
        button.disabled = true;
        const id = row.id;
        try {
            const result = await api("/api/admin/sources/" + encodeURIComponent(id), body);
            if (await load()) {
                const message = body.action === "refresh" ? (result.status === "in_progress" ? "该来源正在抓取。" : "已加入抓取队列。") : "已保存。";
                report(message);
                const note = activeId === id && detail.querySelector(".action-note");
                if (note) note.textContent = message;
                restoreFocus(id);
            }
        } catch (error) {
            report(error.message);
            const note = detail.querySelector(".action-note");
            if (note) {
                note.textContent = error.message;
                note.classList.add("error-text");
            }
        } finally {
            button.disabled = false;
        }
    }

    function restoreFocus(priorId) {
        if (isNarrow.matches && !drilled) {
            (rowControl(priorId) || list.querySelector("button") || views.find((button) => button.dataset.view === view))?.focus();
        } else focusHeading();
    }

    function switchView(next, focus = false) {
        if (saving) return;
        closeEdit();
        view = next;
        activeId = null;
        drilled = false;
        clearMismatch();
        render();
        if (focus) views.find((button) => button.dataset.view === view)?.focus();
        if (next === "fetch") load(true);
    }

    function optionField(field, value) {
        const label = el("label", "", field.type === "checkbox" ? "editor-check" : "");
        const caption = el("span", field.label);
        const control = el(field.type === "select" ? "select" : "input");
        control.dataset.option = field.key;
        control.required = Boolean(field.required) && field.type !== "checkbox";
        if (field.type === "select") {
            control.append(new Option("请选择", ""));
            for (const choice of field.choices || []) control.append(new Option(choice.label, String(choice.value)));
        } else {
            control.type = ["number", "checkbox", "text"].includes(field.type) ? field.type : "text";
            if (field.type === "number") {
                control.step = "any";
                if (Number.isFinite(field.min)) control.min = field.min;
                if (Number.isFinite(field.max)) control.max = field.max;
            } else if (field.type === "text") {
                control.maxLength = field.maxLength || 300;
                if (field.placeholder) control.placeholder = field.placeholder;
            }
        }
        control.className = field.type === "select" ? "uk-select" : field.type === "checkbox" ? "uk-checkbox" : "uk-input";
        const current = value ?? field.default;
        if (field.type === "checkbox") control.checked = current === true;
        else if (current != null) control.value = current;
        if (field.type === "checkbox") label.append(control, caption);
        else label.append(caption, control);
        return label;
    }

    function draft() {
        const options = Object.create(null);
        for (const field of fields.querySelectorAll("[data-option]")) {
            if (field.type === "checkbox") options[field.dataset.option] = field.checked;
            else if (field.value !== "") options[field.dataset.option] = field.type === "number" ? Number(field.value) : field.value;
        }
        return {pluginId: editing?.plugin.id, options};
    }
    function enableButtons() {
        preview.disabled = previewWorking || saving || !editing;
        save.disabled = previewWorking || saving || !editing;
        select("cancel-editor").disabled = saving;
    }
    function resetPreview(message = "") {
        previewVersion++;
        previewWorking = false;
        previewStatus.textContent = message;
        previewStatus.classList.remove("error-text");
        previewItems.replaceChildren();
        previewItems.hidden = true;
        enableButtons();
    }
    function openEditor(row, plugin) {
        editing = {row, plugin};
        form.reset();
        editorError.textContent = "";
        form.elements.interval.value = row.interval_minutes || plugin.defaultIntervalMinutes || 60;
        let options = {};
        try { options = typeof row.options === "string" ? JSON.parse(row.options) : row.options; } catch (_) {}
        fields.replaceChildren(...(plugin.fields || []).map((field) => optionField(field, options?.[field.key])));
        select("plugin-fields").hidden = !fields.childElementCount;
        select("editor-title").textContent = row.configured === false ? "配置来源" : "编辑配置";
        select("editor-identity").textContent = [row.label, plugin.id, plugin.version ? "v" + plugin.version : ""].filter(Boolean).join(" · ");
        select("source-url").textContent = row.url || "";
        select("source-url-section").hidden = !row.url;
        save.textContent = row.configured === false ? "保存为暂停" : "保存配置";
        detail.hidden = true;
        editor.hidden = false;
        resetPreview();
        form.elements.interval.focus();
    }
    function closeEdit() {
        if (!editing) return;
        editing = null;
        editor.hidden = true;
        detail.hidden = false;
        resetPreview();
    }
    async function runPreview() {
        if (!editing || ![...fields.querySelectorAll("[data-option]")].every((field) => field.reportValidity())) return;
        resetPreview("正在试抓…");
        const attempt = previewVersion;
        previewWorking = true;
        enableButtons();
        try {
            const {count, items} = await api("/api/admin/preview", draft());
            if (attempt !== previewVersion) return;
            previewStatus.textContent = count ? (count === items.length ? `试抓到 ${count} 条通知`
                : `试抓到 ${count} 条通知，显示前 ${items.length} 条`) : "试抓成功，暂无通知";
            for (const item of items) {
                const entry = el("li");
                const href = safeLink(item.url);
                const title = el(href ? "a" : "span", item.title);
                if (href) { title.href = href; title.target = "_blank"; title.rel = "noopener noreferrer"; }
                entry.append(title);
                if (item.publishedAt) entry.append(time(item.publishedAt));
                previewItems.append(entry);
            }
            previewItems.hidden = !items.length;
        } catch (error) {
            if (attempt !== previewVersion) return;
            previewStatus.textContent = error.message;
            previewStatus.classList.add("error-text");
        } finally {
            if (attempt === previewVersion) { previewWorking = false; enableButtons(); }
        }
    }
    form.addEventListener("input", (event) => {
        if (event.target.matches("[data-option]") && previewStatus.textContent) resetPreview("配置已变化，可重新试抓。");
    });
    form.addEventListener("submit", async (event) => {
        event.preventDefault();
        if (save.disabled || !editing) return;
        const {row} = editing;
        saving = true;
        enableButtons();
        editorError.textContent = "";
        try {
            await api("/api/admin/sources/" + encodeURIComponent(row.id) + "/edit",
                {options: draft().options, interval: Number(form.elements.interval.value)});
            closeEdit();
            if (row.configured === false && view === "queue") {
                view = "all";
            }
            if (await load()) {
                const message = row.configured === false ? "已保存为暂停。" : "已保存配置。";
                report(message);
                const note = activeId === row.id && detail.querySelector(".action-note");
                if (note) note.textContent = message;
                restoreFocus(row.id);
            }
        } catch (error) {
            editorError.textContent = error.message;
        } finally {
            saving = false;
            enableButtons();
        }
    });
    for (const button of views) button.addEventListener("click", () => switchView(button.dataset.view));
    for (const filter of [search, archived]) filter.addEventListener("input", () => {
        if (!saving) { closeEdit(); clearMismatch(); render(); }
    });
    select("source-back").addEventListener("click", () => {
        if (saving) return;
        const id = activeId;
        if (editing) { closeEdit(); renderDetail(); focusHeading(); return; }
        drilled = false; activeId = null;
        render();
        (rowControl(id) || views.find((button) => button.dataset.view === view))?.focus();
    });
    isNarrow.addEventListener("change", () => { if (!editing) clearMismatch(); render(); });
    select("reload").addEventListener("click", async () => {
        if (saving) return;
        if (editing) closeEdit();
        if (await load()) report("状态已刷新。");
    });
    select("cancel-editor").addEventListener("click", () => { if (!saving) { closeEdit(); renderDetail(); focusHeading(); } });
    preview.addEventListener("click", runPreview);
    setInterval(() => {
        if (view === "fetch" && !document.hidden && !detail.contains(document.activeElement)) load(true);
    }, 5000);
    load();
})();
