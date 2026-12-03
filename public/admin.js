(() => {
    const list = document.querySelector("#sources");
    const feedback = document.querySelector("#feedback");
    const reload = document.querySelector("#reload");
    const search = document.querySelector("#search");
    const filters = [...document.querySelectorAll("[data-filter]")];
    const count = document.querySelector("#row-count");
    const add = document.querySelector("#open-editor");
    const dialog = document.querySelector("#editor");
    const form = document.querySelector("#source-form");
    const save = document.querySelector("#save-editor");
    const preview = document.querySelector("#preview");
    const previewStatus = document.querySelector("#preview-status");
    const previewItems = document.querySelector("#preview-items");
    const editorError = document.querySelector("#editor-error");
    const headings = {rss: "RSS / Atom", html: "网页列表", jw: "教务处", myscut: "统一门户", youth: "校团委"};
    const compactDate = new Intl.DateTimeFormat("zh-CN", {
        month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hour12: false, timeZone: "Asia/Shanghai",
    });
    const fullDate = new Intl.DateTimeFormat("zh-CN", {
        dateStyle: "medium", timeStyle: "short", timeZone: "Asia/Shanghai",
    });
    let rows = [], allowedUrls = [], selected = "all", editing = null, opened = new Set();
    let previewVersion = 0, approvedPreview = null, previewWorking = false, saving = false, loading = false;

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
        identity.append(element("strong", row.label, "ledger-name"),
                        element("span", row.id + " · " + (headings[row.kind] || row.kind), "ledger-subtitle"));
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
        detail.append(meta);
        if (row.last_error) detail.append(element("p", "上次失败：" + row.last_error + "。已有订阅未受影响。", "ledger-issue"));
        const actions = element("div", "", "ledger-detail-actions");
        const action = (label, name) => optionButton(label, (button) => update(row, button, {action: name}));
        if (row.archived) {
            actions.append(action("恢复来源", "restore"));
        } else {
            if (row.enabled) actions.append(action("立即抓取", "refresh"));
            actions.append(row.enabled ? action("暂停", "pause") : action("启用", "enable"));
            if (!row.builtin) actions.append(optionButton("编辑配置", (button) => openEditor(row, button)),
                                             action("归档", "archive"));
        }
        const rss = element("a", "RSS 订阅", "ledger-button");
        rss.href = "/rss/" + row.id + "/" + row.id + "_0.rss";
        actions.append(rss);
        detail.append(actions);
        if (!row.archived) {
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
        const active = rows.filter((row) => !row.archived);
        const needsAttention = active.filter((row) => status(row)[0] === "attention").length;
        const paused = active.filter((row) => !row.enabled).length;
        const metrics = {"total": active.length, "running": active.length - paused - needsAttention,
                         "attention": needsAttention, "paused": paused};
        for (const [key, number] of Object.entries(metrics)) document.querySelector("#metric-" + key).textContent = number;
        const filtered = rows.filter((row) =>
            (selected === "all" ? !row.archived : status(row)[0] === selected)
            && (!query || (row.label + " " + row.id).toLocaleLowerCase().includes(query)));
        const empty = query ? "没有匹配的来源，试试其他名称或 ID。" : {
            all: "还没有来源。用右上角的「新增来源」开始。", attention: "没有需要检查的来源。",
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
            allowedUrls = result.allowedUrls;
            add.disabled = false;
            render();
            return true;
        } catch (error) {
            report(error.message, true);
            if (add.disabled) {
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

    function draft() {
        const {kind, url, row, link, title, date} = Object.fromEntries(new FormData(form));
        return {kind, url, options: kind === "html" ? {row, link, title, date} : {}};
    }

    function toggleSelectors() {
        const selectors = document.querySelector("#selectors");
        selectors.hidden = selectors.disabled = form.elements.kind.value !== "html";
    }

    function enableButtons() {
        preview.disabled = previewWorking || saving || !form.elements.url.value;
        save.disabled = previewWorking || saving || !approvedPreview || approvedPreview !== JSON.stringify(draft());
    }

    function invalidatePreview(message = "") {
        previewVersion += 1;
        approvedPreview = null;
        previewWorking = false;
        previewStatus.textContent = message;
        previewStatus.classList.remove("is-error");
        previewItems.replaceChildren();
        previewItems.hidden = true;
        enableButtons();
    }

    function openEditor(row = null, trigger = add) {
        editing = row ? row.id : null;
        form.reset();
        editorError.textContent = "";
        form.elements.id.readOnly = Boolean(row);
        form.elements.url.replaceChildren(new Option("选择已批准的地址", ""));
        for (const url of allowedUrls) form.elements.url.add(new Option(url, url));
        document.querySelector("#allow-note").textContent = allowedUrls.length
            ? "地址来自部署者批准的列表。"
            : "没有已批准的地址。请在部署配置 SCUTNOTICE_SOURCE_URLS 中添加公共来源。";
        if (row) {
            form.elements.label.value = row.label;
            form.elements.id.value = row.id;
            form.elements.kind.value = row.kind;
            form.elements.url.value = allowedUrls.includes(row.url) ? row.url : "";
            form.elements.interval.value = row.interval_minutes;
            const options = JSON.parse(row.options);
            for (const key of ["row", "link", "title", "date"]) form.elements[key].value = options[key] || "";
        }
        document.querySelector("#editor-title").textContent = row ? "编辑来源" : "新增来源";
        save.textContent = row ? "保存配置" : "确认添加";
        toggleSelectors();
        invalidatePreview();
        dialog.showModal();
        form.elements.label.focus();
        dialog.addEventListener("close", () => {
            invalidatePreview();
            if (trigger.isConnected) trigger.focus();
        }, {once: true});
    }

    function validatePreview() {
        const config = draft();
        if (!form.elements.url.reportValidity()) return null;
        if (config.kind === "html" &&
                !["row", "link", "title", "date"].every((key) => form.elements[key].reportValidity())) return null;
        return config;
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
            approvedPreview = JSON.stringify(config);
            previewStatus.textContent = total ? (total === items.length ? `已解析 ${total} 条通知。`
                : `已解析 ${total} 条通知，预览前 ${items.length} 条。`) : "已读到订阅源，当前没有通知。";
            for (const item of items) {
                const entry = element("li");
                const caption = element(item.url ? "a" : "span", item.title);
                if (item.url) {
                    caption.href = item.url;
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
        if (!["kind", "url", "row", "link", "title", "date"].includes(event.target.name)) return;
        toggleSelectors();
        invalidatePreview(approvedPreview || previewWorking ? "配置已变化，请重新试抓。" : "");
    });
    form.addEventListener("submit", async (event) => {
        event.preventDefault();
        if (save.disabled) return;
        saving = true;
        enableButtons();
        editorError.textContent = "";
        const {id, label, interval} = Object.fromEntries(new FormData(form));
        const path = editing ? "/api/admin/sources/" + editing + "/edit" : "/api/admin/sources";
        try {
            await api(path, {...draft(), id, label, interval: Number(interval)});
            if (!editing) {
                search.value = "";
                selectFilter("all");
            }
            dialog.close();
            if (await load()) {
                report("已保存「" + label + "」。");
                focusRow(id);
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
    add.addEventListener("click", () => openEditor());
    preview.addEventListener("click", runPreview);
    for (const selector of ["#cancel-editor", "#close-editor"]) {
        document.querySelector(selector).addEventListener("click", () => { if (!saving) dialog.close(); });
    }
    dialog.addEventListener("cancel", (event) => { if (saving) event.preventDefault(); });
    load();
})();
