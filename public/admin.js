(() => {
    const list = document.querySelector("#sources");
    const feedback = document.querySelector("#feedback");
    const reload = document.querySelector("#reload");
    const search = document.querySelector("#search");
    const filters = [...document.querySelectorAll("[data-filter]")];
    const count = document.querySelector("#row-count");
    const dialog = document.querySelector("#editor");
    const form = document.querySelector("#source-form");
    const save = document.querySelector("#save-editor");
    const preview = document.querySelector("#preview");
    const previewStatus = document.querySelector("#preview-status");
    const previewItems = document.querySelector("#preview-items");
    const editorError = document.querySelector("#editor-error");
    const compactDate = new Intl.DateTimeFormat("zh-CN", {
        month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hour12: false, timeZone: "Asia/Shanghai",
    });
    const fullDate = new Intl.DateTimeFormat("zh-CN", {
        dateStyle: "medium", timeStyle: "short", timeZone: "Asia/Shanghai",
    });
    let rows = [], plugins = new Map(), selected = "all", editing = null, opened = new Set();
    let previewVersion = 0, previewWorking = false, saving = false, loading = false;

    function element(tag, text, name) {
        const node = document.createElement(tag);
        if (text) node.textContent = text;
        if (name) node.className = name;
        return node;
    }

    function report(message, failed = false) {
        feedback.textContent = message;
        feedback.classList.toggle("is-error", failed);
    }

    async function api(path, body) {
        const response = await fetch(path, body ? {
            method: "POST",
            headers: {"Content-Type": "application/json", "X-ScutNotice-Admin": "1"},
            body: JSON.stringify(body),
        } : {});
        const json = (response.headers.get("content-type") || "").includes("application/json")
            ? await response.json() : {};
        if (!response.ok) throw new Error(json.error || "请求失败，请重试。");
        return json;
    }

    function status(row) {
        if (row.archived) return ["archived", "已归档"];
        if (row.pluginStatus === "missing") return ["attention", "插件已移除"];
        if (row.pluginStatus === "unavailable") return ["attention", "插件不可用"];
        if (row.pluginStatus === "invalid_config") return ["attention", "需要重新配置"];
        if (row.configured === false) return ["waiting", "未配置"];
        if (!row.enabled) return ["paused", "已暂停"];
        if (row.claimed_until > Date.now() / 1000) return ["progress", "抓取中"];
        if (row.last_error) return ["attention", "抓取失败"];
        if (row.last_success) return ["running", "正常"];
        return ["waiting", "待首次抓取"];
    }

    function humanTime(value, short = false) {
        if (!value) return element("span", "暂无记录");
        const date = new Date(value);
        if (!Number.isFinite(date.getTime())) return element("span", "时间无效");
        const node = element("time", (short ? compactDate : fullDate).format(date));
        node.dateTime = value;
        node.title = fullDate.format(date) + "（北京时间）";
        return node;
    }

    function optionButton(label, action) {
        const node = element("button", label, "ledger-button");
        node.type = "button";
        node.addEventListener("click", () => action(node));
        return node;
    }

    function detailRow(row) {
        const details = element("details", "", "ledger-row");
        details.dataset.source = row.id;
        details.open = opened.has(row.id);
        details.addEventListener("toggle", () => {
            if (!details.isConnected) return;
            if (details.open) opened.add(row.id);
            else opened.delete(row.id);
        });

        const summary = element("summary", "", "ledger-summary");
        const identity = element("span", "", "ledger-identity");
        const plugin = plugins.get(row.pluginId || row.id);
        const identityLabel = [row.pluginId || row.id, plugin?.version ? "v" + plugin.version : ""].filter(Boolean).join(" · ");
        identity.append(element("strong", row.label, "ledger-name"),
                        element("span", identityLabel, "ledger-subtitle"));
        const [tone, label] = status(row);
        const recent = element("span", "", "ledger-recent");
        recent.append(element("span", "最近成功", "ledger-mobile-label"), humanTime(row.last_success, true));
        const chevron = element("span", "", "ledger-chevron");
        chevron.setAttribute("aria-hidden", "true");
        summary.append(identity, element("span", label, "ledger-status " + tone), recent, chevron);
        details.append(summary);

        const detail = element("div", "", "ledger-detail");
        const meta = element("dl", "", "ledger-detail-meta");
        for (const [title, value] of [["最近尝试", row.last_attempt], ["最近成功", row.last_success],
                                      ["最近收录新通知", row.last_new]]) {
            const group = element("div");
            const content = element("dd");
            content.append(humanTime(value));
            group.append(element("dt", title), content);
            meta.append(group);
        }
        if (plugin?.description) detail.append(element("p", plugin.description, "ledger-description"));
        if (row.configured !== false) detail.append(meta);
        if (row.pluginError) detail.append(element("p", row.pluginError, "ledger-issue"));
        if (row.last_error && !row.pluginError) detail.append(element("p", "上次失败：" + row.last_error + "。已有订阅未受影响。", "ledger-issue"));
        const actions = element("div", "", "ledger-detail-actions");
        const action = (label, name) => optionButton(label, (button) => update(row, button, {action: name}));
        const ready = !row.pluginStatus || row.pluginStatus === "ready";
        const configured = row.configured !== false;
        const canConfigure = plugin?.available && plugin.configurable !== false && (
            !configured || plugin.fields?.length || row.pluginStatus === "invalid_config"
        );
        if (row.archived) {
            actions.append(action("恢复来源", "restore"));
        } else if (!configured) {
            if (canConfigure) {
                const configure = optionButton("配置来源", (button) => openEditor(row, button));
                configure.classList.add("ledger-primary");
                actions.append(configure);
            }
        } else {
            if (row.enabled && ready) actions.append(action("立即抓取", "refresh"));
            if (row.enabled) actions.append(action("暂停", "pause"));
            else if (ready) actions.append(action("启用", "enable"));
            if (canConfigure) actions.append(optionButton("编辑配置", (button) => openEditor(row, button)));
            if (!row.builtin) actions.append(action("归档", "archive"));
        }
        if (configured) {
            const rss = element("a", "RSS 订阅", "ledger-button");
            rss.href = "/rss/" + encodeURIComponent(row.id) + "/" + encodeURIComponent(row.id) + "_0.rss";
            actions.append(rss);
        }
        if (actions.childElementCount) detail.append(actions);
        if (!row.archived && configured) {
            const schedule = element("form", "", "ledger-interval");
            const intervalLabel = element("label", "间隔（分钟）");
            const interval = element("input");
            Object.assign(interval, {type: "number", min: "5", max: "10080", value: row.interval_minutes, required: true});
            intervalLabel.append(interval);
            const apply = element("button", "保存间隔", "ledger-button");
            schedule.append(intervalLabel, apply);
            schedule.addEventListener("submit", (event) => {
                event.preventDefault();
                update(row, apply, {action: "interval", interval: Number(interval.value)});
            });
            detail.append(schedule);
        }
        details.append(detail);
        return details;
    }

    function render() {
        const query = search.value.trim().toLocaleLowerCase();
        const filtered = rows.filter((row) =>
            (selected === "all" ? !row.archived
                : selected === "setup" ? !row.archived && row.configured === false
                : status(row)[0] === selected)
            && (!query || (row.label + " " + (row.pluginId || row.id)).toLocaleLowerCase().includes(query)));
        const empty = query ? "没有匹配的来源，试试其他名称或 ID。" : {
            all: "未发现来源插件。请安装插件，再刷新列表。", setup: "没有待配置的插件。", attention: "没有需要检查的来源。",
            paused: "没有已暂停的来源。", archived: "还没有归档的来源。",
        }[selected];
        list.replaceChildren(...(filtered.length ? filtered.map(detailRow) : [element("p", empty, "ledger-empty")]));
        count.textContent = "显示 " + filtered.length + " 个来源";
    }

    async function load() {
        if (loading) return false;
        loading = true;
        reload.disabled = true;
        list.setAttribute("aria-busy", "true");
        try {
            const result = await api("/api/admin/sources");
            rows = result.items;
            plugins = new Map((result.plugins || []).map((plugin) => [plugin.id, plugin]));
            render();
            return true;
        } catch (error) {
            report(error.message, true);
            if (!rows.length) {
                list.replaceChildren(element("p", "暂时读不到来源，请刷新重试。", "ledger-empty"));
                count.textContent = "读取失败";
            }
            return false;
        } finally {
            loading = false;
            reload.disabled = false;
            list.setAttribute("aria-busy", "false");
        }
    }

    async function update(row, button, payload) {
        button.disabled = true;
        try {
            const result = await api("/api/admin/sources/" + row.id, payload);
            if (payload.action === "archive" || payload.action === "restore") opened.delete(row.id);
            if (await load()) {
                const refreshed = payload.action === "refresh";
                report(refreshed ? (result.status === "in_progress" ? "该来源正在抓取。"
                    : "已加入抓取队列。可稍后刷新查看结果。") : "已保存「" + row.label + "」。");
                focusRow(row.id);
            }
        } catch (error) {
            report(error.message, true);
        } finally {
            button.disabled = false;
        }
    }

    function focusRow(id) {
        (list.querySelector(`[data-source="${CSS.escape(id)}"] > summary`) || reload).focus();
    }

    const fields = document.querySelector("#plugin-options");

    function draft() {
        const options = Object.create(null);
        for (const field of fields.querySelectorAll("[data-option]")) {
            const key = field.dataset.option;
            if (field.type === "checkbox") options[key] = field.checked;
            else if (field.type === "number" && field.value !== "") options[key] = Number(field.value);
            else if (field.value !== "") options[key] = field.value;
        }
        return {pluginId: editing?.plugin.id, options};
    }

    function enableButtons() {
        preview.disabled = previewWorking || saving || !editing;
        save.disabled = previewWorking || saving || !editing;
    }

    function invalidatePreview(message = "") {
        previewVersion += 1;
        previewWorking = false;
        previewStatus.textContent = message;
        previewStatus.classList.remove("is-error");
        previewItems.replaceChildren();
        previewItems.hidden = true;
        enableButtons();
    }

    function optionField(field, value) {
        const label = element("label", "", field.type === "checkbox" ? "editor-check" : "");
        const caption = element("span", field.label);
        const control = element(field.type === "select" ? "select" : "input");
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
        const current = value ?? field.default;
        if (field.type === "checkbox") control.checked = current === true;
        else if (current != null) control.value = current;
        if (field.type === "checkbox") label.append(control, caption);
        else label.append(caption, control);
        if (field.description) label.append(element("small", field.description));
        return label;
    }

    function openEditor(row, trigger) {
        const plugin = plugins.get(row.pluginId || row.id);
        if (!plugin?.available) return;
        editing = {row, plugin};
        form.reset();
        editorError.textContent = "";
        form.elements.interval.value = row.interval_minutes || plugin.defaultIntervalMinutes || 60;
        let options = {};
        try { options = typeof row.options === "string" ? JSON.parse(row.options) : row.options; } catch (_) {}
        fields.replaceChildren(...(plugin.fields || []).map((field) => optionField(field, options?.[field.key])));
        document.querySelector("#plugin-fields").hidden = !fields.childElementCount;
        document.querySelector("#editor-title").textContent = row.configured === false ? "配置来源" : "编辑配置";
        document.querySelector("#editor-identity").textContent = [row.label, plugin.id, plugin.version ? "v" + plugin.version : ""]
            .filter(Boolean).join(" · ");
        const intro = document.querySelector("#editor-intro");
        intro.textContent = row.configured === false ? "保存后来源保持暂停，你可以在列表里启用。" : "";
        intro.hidden = !intro.textContent;
        const url = document.querySelector("#source-url");
        url.textContent = row.url || "";
        document.querySelector("#source-url-section").hidden = !row.url;
        invalidatePreview();
        dialog.showModal();
        (fields.querySelector("[data-option]") || form.elements.interval).focus();
        dialog.addEventListener("close", () => {
            editing = null;
            invalidatePreview();
            if (trigger.isConnected) trigger.focus();
        }, {once: true});
    }

    function validatePreview() {
        if (!editing || ![...fields.querySelectorAll("[data-option]")].every((field) => field.reportValidity())) return null;
        return draft();
    }

    async function runPreview() {
        const config = validatePreview();
        if (!config) return;
        invalidatePreview("正在试抓…");
        const attempt = previewVersion;
        previewWorking = true;
        enableButtons();
        try {
            const {count: total, items} = await api("/api/admin/preview", config);
            if (attempt !== previewVersion || !dialog.open) return;
            previewStatus.textContent = total ? (total === items.length ? `已解析 ${total} 条通知。`
                : `已解析 ${total} 条通知，预览前 ${items.length} 条。`) : "已读到订阅源，当前没有通知。";
            for (const item of items) {
                const entry = element("li");
                const url = typeof item.url === "string" && /^https?:\/\//i.test(item.url) ? item.url : "";
                const caption = element(url ? "a" : "span", item.title);
                if (url) {
                    caption.href = url;
                    caption.target = "_blank";
                    caption.rel = "noopener noreferrer";
                }
                entry.append(caption);
                if (item.publishedAt) entry.append(humanTime(item.publishedAt, true));
                previewItems.append(entry);
            }
            previewItems.hidden = !items.length;
        } catch (error) {
            if (attempt !== previewVersion || !dialog.open) return;
            previewStatus.textContent = error.message;
            previewStatus.classList.add("is-error");
        } finally {
            if (attempt === previewVersion) {
                previewWorking = false;
                enableButtons();
            }
        }
    }

    form.addEventListener("input", (event) => {
        if (!event.target.matches("[data-option]")) return;
        if (previewStatus.textContent) invalidatePreview("配置已变化，可重新试抓。");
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
            dialog.close();
            if (await load()) {
                report("已保存「" + row.label + "」。");
                focusRow(row.id);
            }
        } catch (error) {
            editorError.textContent = error.message;
        } finally {
            saving = false;
            enableButtons();
        }
    });

    function selectFilter(value) {
        selected = value;
        for (const option of filters) option.setAttribute("aria-pressed", String(option.dataset.filter === selected));
    }

    for (const option of filters) option.addEventListener("click", () => { selectFilter(option.dataset.filter); render(); });
    search.addEventListener("input", render);
    reload.addEventListener("click", async () => { if (await load()) report("来源状态已刷新。"); });
    preview.addEventListener("click", runPreview);
    for (const selector of ["#cancel-editor", "#close-editor"]) {
        document.querySelector(selector).addEventListener("click", () => { if (!saving) dialog.close(); });
    }
    dialog.addEventListener("cancel", (event) => { if (saving) event.preventDefault(); });
    document.querySelector(".ledger-help").addEventListener("click", () => {
        document.querySelector("#installation").open = true;
    });
    load();
})();
