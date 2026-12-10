(() => {
    const refresh = document.getElementById("image-jobs-refresh");
    const list = document.getElementById("image-jobs-list");
    const labels = {
        working: "处理中", ready: "可发送", no_images: "没有可发送的图片", interrupted: "已中断",
        search_unavailable: "搜索服务异常", search_filtered: "Pixiv 筛选后无结果",
        search_restricted: "Pixiv 受限分级暂不可用", search_invalid: "筛选参数有误",
        sending: "发送中", sent: "平台已确认",
        send_failed: "投递未完成", uncertain: "判定不确定",
        queued: "待取图", source_failed: "来源页取图失败", download_failed: "取图失败", downloaded: "已通过审核",
        reviewing: "审核中", pass: "审核通过，可投递",
        skip: "已跳过", duplicate: "重复图片", not_processed: "未继续处理", ineligible: "处理规则已变化",
        moderation_blocked: "内容审核未通过", moderation_unavailable: "内容审核不可用",
        moderation_link_only: "仅来源页",
    };

    function render(job) {
        const card = document.createElement("details");
        const summary = document.createElement("summary");
        const status = job.state === "uncertain" ? "投递结果未确认" : labels[job.state];
        summary.textContent = [job.channel === "group" ? "群聊" : "私聊", job.query,
            job.site && "限定 " + job.site, status, job.id].filter(Boolean).join(" · ");
        card.append(summary);
        const items = document.createElement("ul");
        card.append(items);
        const canReview = ["ready", "no_images", "send_failed"].includes(job.state) &&
            job.items.filter(item => item.state === "pass").length < job.wanted;

        for (const item of job.items) {
            const entry = document.createElement("li");
            const description = document.createElement("p");
            const pixiv = item.pixiv;
            description.textContent = [labels[item.state], item.delivery === 'uncertain' ? '投递结果未确认' : labels[item.delivery],
                {clean: "Sightengine 通过", redacted: "打码后复检通过"}[item.moderation],
                item.display_order && "展示第 " + item.display_order + " 张",
                item.source_host && "来源 " + item.source_host,
                item.download_host && "请求 " + item.download_host,
                pixiv?.published_date, pixiv && { "all-ages": "全年龄", r18: "R-18", r18g: "R-18G" }[pixiv.rating],
                pixiv?.likes != null && "点赞 " + pixiv.likes,
                pixiv?.bookmarks != null && "收藏 " + pixiv.bookmarks,
                {candidate_bookmarks: "本轮按收藏排序", candidate_likes: "本轮按点赞排序"}[pixiv?.rank_scope],
                {proxy: "代理", direct: "直连"}[item.route], item.description, item.reason,
                item.moderation_code && item.moderation_code !== "passed" && item.moderation_code]
                .filter(Boolean).join(" · ");
            entry.append(description);
            if (item.preview) {
                const url = "/api/resources/image-jobs/" + encodeURIComponent(job.id) + "/" + item.index;
                const image = document.createElement("img");
                image.src = url;
                image.loading = "lazy";
                image.alt = "候选图片";
                image.style.cssText = "max-width:240px;max-height:240px";
                entry.append(image);
                if (canReview && item.state === "uncertain") {
                    const approve = document.createElement("button");
                    approve.className = "btn";
                    approve.textContent = "人工通过";
                    approve.onclick = async () => {
                        if (!window.confirm("确认图片内容适合发送，且你已核实使用权限？")) return;
                        approve.disabled = true;
                        try {
                            const response = await fetch(url, {
                                method: "POST", headers: {"X-Resource-Admin": "1"},
                            });
                            if (!response.ok) throw new Error("复核失败，记录可能已更新");
                            await load();
                        } catch (error) {
                            approve.disabled = false;
                            approve.textContent = error.message;
                        }
                    };
                    entry.append(approve);
                }
            }
            items.append(entry);
        }
        return card;
    }

    async function load() {
        refresh.disabled = true;
        try {
            const response = await fetch("/api/resources/image-jobs", {cache: "no-store"});
            if (!response.ok) throw new Error("加载失败");
            const jobs = await response.json();
            list.replaceChildren(...jobs.map(render));
            if (!jobs.length) list.textContent = "暂无搜图记录";
        } catch (error) {
            list.textContent = error.message;
        } finally {
            refresh.disabled = false;
        }
    }

    refresh.onclick = load;
})();
