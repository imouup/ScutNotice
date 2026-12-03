document.addEventListener("DOMContentLoaded", () => {
    const updated = document.querySelector("#last_update_time");
    const fmt = new Intl.DateTimeFormat("zh-CN", {
        dateStyle: "medium", timeStyle: "short", timeZone: "Asia/Shanghai"
    });
    async function get(path) {
        const res = await fetch(path, {headers: {"Accept": "application/json"}});
        if (!res.ok) throw new Error("请求失败");
        return res.json();
    }
    get("/lastUpdated").then(({lastUpdated}) => {
        updated.textContent = lastUpdated ? fmt.format(new Date(lastUpdated)) + "（北京时间）" : "暂无新通知";
    }).catch(() => { updated.textContent = "暂时无法读取"; });
    get("/api/v1/sources").then(({items}) => {
        const known = new Set([...document.querySelectorAll("a[href^='/rss/']")].map(a => a.getAttribute("href")));
        const section = document.querySelector("#plugin-feeds");
        for (const source of items) {
            const feed = source.feeds.find(({tag}) => tag === "0");
            if (!feed || known.has(feed.url)) continue;
            const item = document.createElement("li");
            const link = document.createElement("a");
            link.href = feed.url;
            link.textContent = source.name;
            item.append(link);
            section.querySelector("ul").append(item);
            section.hidden = false;
        }
    }).catch(() => { /* Built-in feed addresses remain available. */ });
});
