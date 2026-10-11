// Then & Now Research - small progressive enhancements, no framework.

(function () {

    // ---------- source priority: up / down buttons + drag and drop ----------

    function syncSourceOrder(list) {
        const input = document.getElementById(list.dataset.orderInput);
        const items = [...list.querySelectorAll("li[data-source]")];

        items.forEach((li, index) => {
            li.querySelector(".rank").textContent = index + 1;
            li.classList.toggle("off", !li.querySelector("input[type=checkbox]").checked);
        });

        if (input) input.value = items.map(li => li.dataset.source).join(",");
    }

    document.querySelectorAll(".source-list").forEach(list => {

        let dragged = null;

        list.addEventListener("click", event => {
            const button = event.target.closest("button[data-move]");
            if (!button) return;
            event.preventDefault();

            const li = button.closest("li");

            if (button.dataset.move === "up" && li.previousElementSibling) {
                list.insertBefore(li, li.previousElementSibling);
            } else if (button.dataset.move === "down" && li.nextElementSibling) {
                list.insertBefore(li.nextElementSibling, li);
            }
            syncSourceOrder(list);
        });

        list.addEventListener("change", () => syncSourceOrder(list));

        list.querySelectorAll("li").forEach(li => {
            li.draggable = true;

            li.addEventListener("dragstart", () => {
                dragged = li;
                li.classList.add("dragging");
            });

            li.addEventListener("dragend", () => {
                li.classList.remove("dragging");
                dragged = null;
                syncSourceOrder(list);
            });

            li.addEventListener("dragover", event => {
                event.preventDefault();
                if (!dragged || dragged === li) return;
                const box = li.getBoundingClientRect();
                const after = event.clientY > box.top + box.height / 2;
                list.insertBefore(dragged, after ? li.nextSibling : li);
            });
        });

        syncSourceOrder(list);
    });

    // ---------- new project: mode switch ----------

    function applyMode() {
        const checked = document.querySelector("input[name=mode]:checked");
        if (!checked) return;
        document.querySelectorAll("[data-mode]").forEach(el => {
            el.classList.toggle("hidden", el.dataset.mode !== checked.value);
        });
    }

    document.querySelectorAll("input[name=mode]").forEach(input => input.addEventListener("change", applyMode));
    applyMode();

    // ---------- job progress polling ----------

    const jobBox = document.getElementById("job");

    if (jobBox) {

        const bar = jobBox.querySelector(".progress div");
        const phase = document.getElementById("job-phase");
        const detail = document.getElementById("job-detail");
        const message = document.getElementById("job-message");

        async function poll() {
            let job;
            try {
                const response = await fetch(`/api/jobs/${jobBox.dataset.job}`);
                // Signed out, or access to this research type was removed.
                if (response.status === 401 || response.status === 403) {
                    location.reload();
                    return;
                }
                job = await response.json();
            } catch (error) {
                setTimeout(poll, 3000);
                return;
            }

            // Waiting in the shared queue: show the place, not a progress bar.
            const queued = job.status === "queued";

            document.getElementById("job-queued").classList.toggle("hidden", !queued);
            document.getElementById("job-progress").classList.toggle("hidden", queued);
            document.getElementById("job-cancel").classList.toggle("hidden", !job.can_cancel);
            document.getElementById("cancel-label").textContent = queued ? "Leave the queue" : "Stop search";

            if (queued) {
                const place = `#${job.queue_position}`;
                document.getElementById("queue-position").textContent = place;
                document.getElementById("queue-position-text").textContent = place;
                const ahead = job.queue_position - 1;
                document.getElementById("queue-ahead").textContent =
                    `${job.running_ahead} running now` + (ahead > 0 ? `, ${ahead} waiting ahead of you` : "")
                    + ". Your search starts by itself, so you can leave this page.";
                setTimeout(poll, 3000);
                return;
            }

            phase.textContent = job.stopping ? "Stopping…" : (job.phase || job.status);
            detail.textContent = job.total ? `${job.done} of ${job.total}` : "";
            message.textContent = job.stopping ? "" : (job.message || "");
            bar.style.width = job.total ? `${Math.round(100 * job.done / job.total)}%` : "5%";

            if (job.status === "done") {
                const target = new URL(job.results_url, location.origin);
                const params = new URLSearchParams(location.search);
                ["cast", "added"].forEach(key => {
                    if (params.get(key)) target.searchParams.set(key, params.get(key));
                });
                if (params.get("added")) target.hash = "intent-" + params.get("added");
                location.href = target.toString();
                return;
            }

            if (job.status === "failed" || job.status === "cancelled") {
                message.textContent = "";
                const error = document.getElementById("job-error");
                error.textContent = job.message || (job.status === "cancelled" ? "Stopped." : "Unknown error");
                error.classList.toggle("bad", job.status === "failed");
                error.classList.toggle("warn", job.status === "cancelled");
                document.getElementById("job-failed").classList.remove("hidden");
                return;
            }

            setTimeout(poll, 1500);
        }

        poll();
    }

    // ---------- thumbnails that block hot-linking ----------

    document.querySelectorAll("img[data-fallback]").forEach(img => {
        img.addEventListener("error", function onError() {
            img.removeEventListener("error", onError);
            img.src = "/thumb?url=" + encodeURIComponent(img.dataset.fallback);
        });
    });

    // ---------- editor verdicts ----------

    document.addEventListener("click", async event => {
        const button = event.target.closest(".verdicts button");
        if (!button) return;

        const card = button.closest(".image-card");

        const response = await fetch("/api/feedback", {
            method: "POST",
            headers: {"Content-Type": "application/json"},
            body: JSON.stringify({result_id: Number(card.dataset.result), verdict: button.dataset.verdict})
        });

        if (!response.ok) return;

        const data = await response.json();

        card.querySelectorAll(".verdicts button").forEach(b => {
            b.classList.toggle("on", data.verdicts.includes(b.dataset.verdict));
        });
        card.classList.toggle("selected", data.verdicts.includes("selected"));
    });

    // ---------- result filters: image purpose x source ----------
    //
    // Two independent dimensions:
    //   purpose = WHY the image is needed (the section/category from the script)
    //   source  = WHERE it was found (Google, Bing, ...)
    // Both are single-choice with an "All" option and combine freely.
    // Everything is filtered in the page; choices are kept in the URL.

    const purposeChips = [...document.querySelectorAll(".purpose-chip")];
    const sourceChips = [...document.querySelectorAll(".source-chip")];
    const hiddenToggle = document.getElementById("show-hidden");

    const filterState = {purpose: "all", source: "all", showHidden: false};

    function sourceName(id) {
        const chip = sourceChips.find(c => c.dataset.source === id);
        return chip ? chip.firstChild.textContent.trim() : id;
    }

    function cardMatchesSource(card) {
        return filterState.source === "all"
            || (card.dataset.sources || "").split(",").includes(filterState.source);
    }

    function cardCounts(card) {
        return !card.classList.contains("is-hidden") || filterState.showHidden;
    }

    function applyFilters() {

        // Sections: only the chosen purpose.
        document.querySelectorAll(".category[data-purpose]").forEach(section => {
            const shown = filterState.purpose === "all" || section.dataset.purpose === filterState.purpose;
            section.classList.toggle("hidden", !shown);
        });

        // Cards: only the chosen source, and removed ones only on request.
        document.querySelectorAll(".image-card").forEach(card => {
            card.classList.toggle("hidden", !(cardMatchesSource(card) && cardCounts(card)));
        });

        // Group headings: live counts, and hidden when nothing is left under them.
        document.querySelectorAll(".source-block").forEach(block => {
            const shown = block.querySelectorAll(".image-card:not(.hidden)").length;
            const count = block.querySelector(".block-count");
            if (count) count.textContent = shown;
            block.classList.toggle("hidden", shown === 0);
        });

        // Topics that have photos, but none match the filters.
        document.querySelectorAll(".intent-results").forEach(topic => {

            const note = topic.querySelector(".filter-empty");
            const cards = topic.querySelectorAll(".image-card");

            if (!note || !cards.length) return;

            const anyShown = topic.querySelector(".image-card:not(.hidden)");

            note.classList.toggle("hidden", Boolean(anyShown));

            if (!anyShown) {
                note.textContent = filterState.source !== "all"
                    && [...cards].some(c => cardCounts(c))
                    ? `No ${sourceName(filterState.source)} photos for this topic.`
                    : "Every photo for this topic was removed. Tick “Show removed” to see them.";
            }
        });

        updateSourceCounts();
        rememberFilters();
    }

    // Source counts follow the chosen purpose: "Love Life" + Pinterest = N.
    function updateSourceCounts() {

        const cards = [...document.querySelectorAll(".category:not(.hidden) .image-card")].filter(cardCounts);

        sourceChips.forEach(chip => {
            const id = chip.dataset.source;
            const n = id === "all"
                ? cards.length
                : cards.filter(c => (c.dataset.sources || "").split(",").includes(id)).length;
            const count = chip.querySelector(".chip-count");
            if (count) count.textContent = n;
            chip.classList.toggle("is-empty", n === 0);
        });
    }

    function selectChip(chips, key, value) {
        chips.forEach(chip => {
            const on = chip.dataset[key] === value;
            chip.classList.toggle("active", on);
            chip.setAttribute("aria-pressed", on ? "true" : "false");
        });
    }

    // Keep the choice in the URL (reload, back button) and in the links to
    // other cast members and the Group-by switch.
    function rememberFilters() {

        const withFilters = href => {
            const url = new URL(href, location.origin);
            ["purpose", "source"].forEach(key => {
                if (filterState[key] === "all") url.searchParams.delete(key);
                else url.searchParams.set(key, filterState[key]);
            });
            return url.pathname + url.search;
        };

        history.replaceState(null, "", withFilters(location.href) + location.hash);

        document.querySelectorAll("a.keeps-filters").forEach(link => {
            link.setAttribute("href", withFilters(link.getAttribute("href")));
        });
    }

    // Bring the first matching section into view instead of making the
    // editor scroll through hundreds of photos.
    function jumpToResults() {

        const target = filterState.purpose === "all"
            ? document.querySelector(".category")
            : document.querySelector(`.category[data-purpose="${filterState.purpose}"]`);

        if (!target) return;

        const toolbar = document.querySelector(".toolbar");
        const topbar = document.querySelector(".topbar");
        const sticky = toolbar && getComputedStyle(toolbar).position === "sticky";
        const offset = (sticky ? toolbar.offsetHeight : 0)
            + (topbar && getComputedStyle(topbar).position === "sticky" ? topbar.offsetHeight : 0) + 16;

        const y = target.getBoundingClientRect().top + window.scrollY - offset;

        // Instant: a smooth scroll across thousands of pixels feels slow.
        if (Math.abs(window.scrollY - y) > 40) window.scrollTo({top: Math.max(0, y), behavior: "auto"});
    }

    purposeChips.forEach(chip => chip.addEventListener("click", () => {
        filterState.purpose = chip.dataset.purpose;
        selectChip(purposeChips, "purpose", filterState.purpose);
        applyFilters();
        jumpToResults();
    }));

    sourceChips.forEach(chip => chip.addEventListener("click", () => {
        // Clicking the chosen source again goes back to all sources.
        const id = chip.dataset.source;
        filterState.source = id === filterState.source && id !== "all" ? "all" : id;
        selectChip(sourceChips, "source", filterState.source);
        applyFilters();
    }));

    if (hiddenToggle) {
        hiddenToggle.addEventListener("change", () => {
            filterState.showHidden = hiddenToggle.checked;
            applyFilters();
        });
    }

    if (purposeChips.length || document.querySelector(".image-card")) {

        // Restore choices from the URL, ignoring ones this page doesn't have
        // (another cast member may not have a "Love Life" section).
        const params = new URLSearchParams(location.search);

        if (purposeChips.some(c => c.dataset.purpose === params.get("purpose"))) {
            filterState.purpose = params.get("purpose");
        }

        if (sourceChips.some(c => c.dataset.source === params.get("source"))) {
            filterState.source = params.get("source");
        }

        selectChip(purposeChips, "purpose", filterState.purpose);
        selectChip(sourceChips, "source", filterState.source);

        applyFilters();
    }

})();
