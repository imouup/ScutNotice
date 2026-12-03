(() => {
    const form = document.querySelector("#add-source");
    const sources = document.querySelector("#sources");
    const feedback = document.querySelector("#feedback");
    const reload = document.querySelector("#reload");
    const cancel = document.querySelector("#cancel-edit");
    const editorHeading = document.querySelector("#add-heading");
    let editing = null;
    const formatter = new Intl.DateTimeFormat("zh-CN", {
        dateStyle: "short", timeStyle: "short", timeZone: "Asia/Shanghai"
    });
    const date = (value) => value ? formatter.format(new Date(value)) : "尚无记录";
    const el = (tag, text, className) => {
        const node = document.createElement(tag);
        if (text) node.textContent = text;
        if (className) node.className = className;
        return node;
    };
    const report = (message, failed = false) => {
        feedback.textContent = message;
        feedback.classList.toggle("is-error", failed);
    };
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
    function card(row) {
        const card = el("article", "", "notice-card");
        const header = el("div", "", "source-heading");
        const title = el("h4", row.label);
        const state = row.archived ? ["已归档", "off"] : !row.enabled ? ["已暂停", "off"]
            : row.claimed_until > Date.now() / 1000 ? ["正在抓取", "working"]
            : row.last_error ? ["上次抓取失败", "error"]
            : row.last_success ? ["正常监看", "working"] : ["等待首次抓取", "off"];
        header.append(title, el("span", state[0], "badge badge-" + state[1]));
        card.append(header, el("p", row.id + " · " + ({
            jw: "教务处", myscut: "统一门户", youth: "校团委", html: "网页列表", rss: "RSS / Atom",
        })[row.kind], "source-type"));
        const details = el("dl", "", "source-dates");
        for (const [name, value] of [["上次尝试", row.last_attempt], ["上次成功", row.last_success],
                                    ["发现新通知", row.last_new]]) {
            details.append(el("dt", name), el("dd", date(value)));
        }
        card.append(details);
        if (row.last_error) card.append(el("p", row.last_error + "。已有订阅记录未受影响。", "error-note"));
        const actions = el("div", "", "source-actions");
        const addAction = (label, action) => {
            const button = el("button", label);
            button.type = "button";
            button.addEventListener("click", () => update(row, button, {action}));
            actions.append(button);
        };
        if (row.archived) {
            addAction("恢复来源", "restore");
        } else {
            if (row.enabled) addAction("立即抓取", "refresh");
            addAction(row.enabled ? "暂停" : "启用", row.enabled ? "pause" : "enable");
            if (!row.builtin) {
                const edit = el("button", "编辑配置");
                edit.type = "button";
                edit.addEventListener("click", () => editSource(row));
                actions.append(edit);
                addAction("归档", "archive");
            }
        }
        const href = el("a", "RSS");
        href.href = "/rss/" + row.id + "/" + row.id + "_0.rss";
        actions.append(href);
        card.append(actions);
        if (!row.archived) {
            const scheduler = el("form", "", "schedule");
            const label = el("label", "间隔（分钟）");
            const input = el("input");
            Object.assign(input, {type: "number", min: "5", max: "10080", value: row.interval_minutes, required: true});
            label.append(input);
            const button = el("button", "保存");
            button.type = "submit";
            scheduler.append(label, button);
            scheduler.addEventListener("submit", (event) => {
                event.preventDefault();
                update(row, button, {action: "interval", interval: Number(input.value)});
            });
            card.append(scheduler);
        }
        return card;
    }
    async function load() {
        reload.disabled = true;
        try {
            const {items, allowedUrls} = await api("/api/admin/sources");
            sources.replaceChildren(...items.map(card));
            if (!items.length) sources.append(el("p", "暂无来源"));
            const prior = form.elements.url.value;
            form.elements.url.replaceChildren();
            for (const url of allowedUrls) form.elements.url.add(new Option(url, url));
            if (allowedUrls.includes(prior)) form.elements.url.value = prior;
            form.querySelector("[type=submit]").disabled = !allowedUrls.length;
            if (!allowedUrls.length) {
                document.querySelector("#allow-note").textContent =
                    "当前没有已批准的地址。部署者可通过 SCUTNOTICE_SOURCE_URLS 配置公共来源地址。";
            }
            return true;
        } catch (error) {
            report(error.message, true);
            return false;
        } finally {
            reload.disabled = false;
        }
    }
    async function update(row, button, payload) {
        button.disabled = true;
        try {
            const result = await api("/api/admin/sources/" + row.id, payload);
            if (await load()) {
                report(payload.action === "refresh" ? (result.status === "in_progress" ? "正在抓取。"
                    : "已加入抓取队列。稍后可点「刷新状态」查看结果。") : "已保存「" + row.label + "」。");
                reload.focus();
            }
        } catch (error) {
            report(error.message, true);
        } finally {
            button.disabled = false;
        }
    }
    function toggleSelectors() {
        const selectors = document.querySelector("#selectors");
        selectors.hidden = selectors.disabled = form.elements.kind.value !== "html";
    }
    function editSource(row) {
        editing = row.id;
        form.elements.id.value = row.id;
        form.elements.id.readOnly = true;
        form.elements.label.value = row.label;
        form.elements.kind.value = row.kind;
        form.elements.url.value = row.url;
        form.elements.interval.value = row.interval_minutes;
        const options = JSON.parse(row.options);
        for (const key of ["row", "link", "title", "date"]) form.elements[key].value = options[key] || "";
        editorHeading.textContent = "编辑来源";
        form.querySelector("[type=submit]").textContent = "保存配置";
        cancel.hidden = false;
        toggleSelectors();
        form.elements.label.focus();
    }
    function resetEditor() {
        editing = null;
        form.reset();
        form.elements.id.readOnly = false;
        editorHeading.textContent = "添加来源";
        form.querySelector("[type=submit]").textContent = "添加并启用";
        cancel.hidden = true;
        toggleSelectors();
    }
    cancel.addEventListener("click", () => { resetEditor(); form.elements.label.focus(); });
    form.elements.kind.addEventListener("change", toggleSelectors);
    form.addEventListener("submit", async (event) => {
        event.preventDefault();
        const button = form.querySelector("[type=submit]");
        button.disabled = true;
        const values = Object.fromEntries(new FormData(form));
        try {
            const activeEdit = editing;
            await api(activeEdit ? "/api/admin/sources/" + activeEdit + "/edit" : "/api/admin/sources",
                {id: values.id, label: values.label, kind: values.kind,
                url: values.url, interval: Number(values.interval), options: {
                    row: values.row, link: values.link, title: values.title, date: values.date,
                }});
            resetEditor();
            if (await load()) report(activeEdit ? "已更新「" + values.label + "」的配置。"
                : "已添加「" + values.label + "」，待后台首次抓取。");
        } catch (error) {
            report(error.message, true);
        } finally {
            button.disabled = !form.elements.url.options.length;
        }
    });
    reload.addEventListener("click", async () => { if (await load()) report("来源状态已刷新。"); });
    load();
})();
