const byId = id => document.getElementById(id);
const dialog = document.querySelector("dialog");
const search = byId("search");
const filter = byId("filter");
const feedback = byId("feedback");
const ruleList = byId("rules");
const priority = ["weak", "ready", "candidate", "queued", "proposed", "active", "healed", "retired"];
const count = (n, noun) => `${n} ${noun}${n === 1 ? "" : "s"}`;
const date = value => value ? new Date(value).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" }) : "Unknown date";
const shortDate = value => value ? new Date(value).toLocaleDateString(undefined, { month: "short", day: "numeric" }) : "Unknown date";
let data;
let selection;
let showAllEvents = false;

async function request(path, options) {
    const response = await fetch(path, options);
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || `Request failed (${response.status}).`);
    return result;
}

function actionButton(label, action, primary = false) {
    const button = document.getElementById("decision-action").content.firstElementChild.cloneNode(true);
    button.textContent = label;
    button.className = primary ? "primary" : action === "reject" ? "danger" : "";
    button.dataset.action = action;
    return button;
}

function makeSelection(rule, action) {
    selection = { id: rule.id, revision: rule.revision, status: rule.status, action };
    const editing = action === "edit";
    const rejecting = action === "reject";
    const applying = action === "apply";
    const label = { edit: "Edit", reject: "Reject", apply: "Mark applied", promote: "Promote" }[action];
    byId("action-title").textContent = editing || rejecting ? `${label} rule #${rule.id}${editing ? "" : "?"}` : `${label} rule #${rule.id}?`;
    byId("selected").textContent = editing ? rule.title : rule.rule_text;
    byId("editor").hidden = !editing;
    byId("text").disabled = !editing;
    byId("text").value = rule.rule_text;
    byId("comparison").hidden = true;
    byId("confirm").textContent = editing ? "Save" : label;
    byId("confirm").className = rejecting ? "danger" : "primary";

    let explanation;
    if (rejecting) {
        explanation = "Dream will retire this rule and keep its history. The next nightly run removes it from the instructions.";
    } else if (applying) {
        explanation = `Confirm that you applied this proposal in ${rule.scope}. Dream will start its 14-day check now.`;
    } else if (editing) {
        explanation = ["candidate", "ready"].includes(rule.status)
            ? `This changes the text only. The rule stays ${rule.status}.`
            : "This changes the text and queues it for the next nightly instructions update.";
    } else if (rule.scope === "user") {
        explanation = "This exact text will be added to public dotfiles during the next nightly run. Keep secrets and internal links out.";
    } else {
        explanation = `This creates a proposal for ${rule.scope}. Dream will not change that repository.`;
    }
    byId("explain").textContent = explanation;
    byId("error").textContent = "";
    dialog.showModal();
    (editing ? byId("text") : byId("cancel")).focus();
}

function review(rule, action) {
    makeSelection(rule, action);
}

function reviewMerge(merge) {
    selection = {
        action: "unmerge",
        merge_id: merge.id,
        source_revision: merge.source_current_revision,
        target_revision: merge.target_current_revision,
    };
    byId("action-title").textContent = `Undo merge #${merge.id}?`;
    byId("selected").textContent = `${merge.correction_count} ${merge.correction_count === 1 ? "correction moves" : "corrections move"} back to rule #${merge.source_id}.`;
    byId("editor").hidden = true;
    byId("text").disabled = true;
    byId("comparison").hidden = false;
    byId("comparison").replaceChildren(
        comparisonBlock("Merged from", `#${merge.source_id} ${merge.source_title}`, merge.source_text),
        comparisonBlock("Merged into", `#${merge.target_id} ${merge.target_title}`, merge.target_text),
    );
    byId("confirm").textContent = "Undo merge";
    byId("confirm").className = "danger";
    byId("explain").textContent = "Dream will restore the source rule and its corrections. Later merges must be undone first.";
    byId("error").textContent = "";
    dialog.showModal();
    byId("cancel").focus();
}

function comparisonBlock(label, title, text) {
    const block = document.createElement("div");
    const heading = document.createElement("strong");
    heading.textContent = label;
    const name = document.createElement("p");
    name.textContent = title;
    const content = document.createElement("p");
    content.textContent = text;
    block.append(heading, name, content);
    return block;
}

function decisionReason(item, rule) {
    if (item.reason === "ready") return `${count(rule.repeat_count, "correction")} in ${count(rule.session_count, "session")}. Promote adds this exact text at the next nightly run.`;
    if (item.reason === "proposal") return `Apply this proposal in ${rule.scope}, then mark it applied here.`;
    if (item.reason === "repeated_weak") return `This rule failed ${rule.weak_count} times. Review it before another rewrite.`;
    return "This rule is over the 30-rule limit. It is not in the instructions file.";
}

function renderAttention(focusNext = false) {
    const container = byId("attention");
    const items = [...(data.attention || [])].sort((a, b) => {
        const order = { repeated_weak: 0, ready: 1, proposal: 2, overflow: 3 };
        return (order[a.reason] ?? 4) - (order[b.reason] ?? 4) || a.id - b.id;
    });
    const ruleMap = new Map(data.rules.map(rule => [rule.id, rule]));
    container.replaceChildren();
    byId("needs-count").textContent = items.length ? count(items.length, "decision") : "";
    byId("needs-empty").hidden = items.length > 0;
    byId("needs-empty").textContent = items.length
        ? ""
        : "No decisions wait. Dream keeps checking new turns and live rules.";

    for (const item of items.slice(0, 10)) {
        const rule = ruleMap.get(item.id);
        if (!rule) continue;
        const node = document.getElementById("decision").content.firstElementChild.cloneNode(true);
        const badge = node.querySelector(".badge");
        badge.textContent = item.reason === "repeated_weak" ? "Review" : item.reason;
        badge.dataset.status = item.reason;
        node.querySelector(".title").textContent = `#${rule.id} ${rule.title}`;
        node.querySelector(".reason").textContent = decisionReason(item, rule);
        node.querySelector(".rule-text").textContent = rule.rule_text;
        const actions = node.querySelector(".actions");
        if (item.reason === "ready") actions.append(actionButton("Promote", "promote", true));
        if (item.reason === "proposal") actions.append(actionButton("Mark applied", "apply", true));
        if (item.reason !== "overflow" && item.reason !== "repeated_weak" && item.reason !== "proposal" && item.reason !== "ready") {
            actions.append(actionButton("Review", "edit", true));
        }
        if (item.reason === "overflow" || item.reason === "repeated_weak") actions.append(actionButton("Edit", "edit"));
        if (item.reason !== "overflow" && item.reason !== "repeated_weak" && rule.status !== "retired") {
            actions.append(actionButton("Edit", "edit"));
        }
        actions.append(actionButton("Reject", "reject"));
        for (const button of actions.querySelectorAll("button")) {
            button.addEventListener("click", () => review(rule, button.dataset.action));
        }
        container.append(node);
    }
    if (items.length > 10) {
        const more = document.createElement("li");
        more.className = "muted";
        more.textContent = `${items.length - 10} more decisions. Search below to find a rule.`;
        container.append(more);
    }
    if (focusNext) {
        const firstAction = container.querySelector("button");
        (firstAction || byId("needs-title")).focus();
    }
}

function renderStatusline() {
    const waiting = data.attention.length;
    const failedPush = (data.last_run?.notes || []).some(note => /push|dotfiles|pull --ff-only/i.test(note));
    if (failedPush) {
        byId("statusline").textContent = "The last dotfiles update needs attention.";
        byId("queued-note").hidden = false;
        byId("queued-note").textContent = "Read ~/.copilot/dream/report.md for the failed step, then refresh here.";
    } else if (waiting) {
        byId("statusline").textContent = `${count(waiting, "decision")} ${waiting === 1 ? "waits" : "wait"}.`;
        byId("queued-note").hidden = !data.queued_rules.length;
        byId("queued-note").textContent = data.queued_rules.length
            ? `${count(data.queued_rules.length, "approved rule")} will push in the next nightly run.`
            : "";
    } else {
        byId("statusline").textContent = `Nothing needs you. ${nextCheckText()}`;
        byId("queued-note").hidden = !data.queued_rules.length;
        byId("queued-note").textContent = data.queued_rules.length
            ? `${count(data.queued_rules.length, "approved rule")} will push in the next nightly run.`
            : "";
    }
}

function nextCheckText() {
    const live = data.rules.filter(rule => ["active", "weak", "healed"].includes(rule.status) && rule.active_since);
    if (!live.length) return "The first 14-day check starts after your first push.";
    const due = live.map(rule => Date.parse(rule.active_since) + data.healing.days * 86400000);
    const days = Math.max(0, Math.ceil((Math.min(...due) - Date.now()) / 86400000));
    return `Next check ends in ${count(days, "day")}.`;
}

function renderHealth() {
    const counts = data.counts || {};
    byId("rate").textContent = data.healing.rate === null ? "N/A" : `${data.healing.rate}%`;
    byId("healed").textContent = data.healing.healed;
    byId("weak").textContent = data.healing.weak;
    byId("active").textContent = data.healing.active;
    byId("measure").textContent = data.healing.rate === null
        ? `No completed checks yet. A rule heals after ${data.healing.days} days without another correction.`
        : `Heal rate uses completed checks. Active rules are still in their ${data.healing.days}-day check.`;
    const statusNames = ["candidate", "ready", "queued", "proposed", "active", "healed", "weak", "retired"];
    byId("status-counts").replaceChildren(...statusNames
        .filter(status => counts[status])
        .map(status => {
            const item = document.createElement("li");
            item.dataset.status = status;
            item.textContent = `${status}: ${counts[status]}`;
            return item;
        }));
    byId("correction-rate").textContent =
        `${data.corrections_per_day.rate} corrections per day over the last ${data.corrections_per_day.days} days.`;
}

function renderEvents() {
    const container = byId("events");
    const events = (data.events || []).filter(event =>
        !(event.kind === "run_summary" && event.ts === data.last_run?.at)
    );
    const visible = showAllEvents ? events : events.slice(0, 30);
    container.replaceChildren();
    byId("run-summary").replaceChildren();
    byId("run-date").textContent = "";
    if (data.last_run) {
        byId("run-date").textContent = shortDate(data.last_run.at);
        const summary = document.createElement("p");
        summary.textContent = `${count(data.last_run.pairs_judged || 0, "pair")} judged · ${count(data.last_run.corrections || 0, "correction")} · ${count(data.last_run.new_rules || 0, "new rule")} · ${count(data.last_run.merges || 0, "merge")} · ${count(data.last_run.rewrites || 0, "rewrite")} · ${count(data.last_run.pushes || 0, "push")} · ${count(data.last_run.healed || 0, "healed")} · ${count(data.last_run.weak || 0, "weak")}`;
        byId("run-summary").append(summary);
        for (const note of data.last_run.notes || []) {
            const item = document.createElement("p");
            item.className = "failure";
            item.textContent = note;
            byId("run-summary").append(item);
        }
    } else {
        byId("run-summary").textContent = "No nightly summary yet.";
    }
    const mergesByEvent = new Map((data.merges || []).map(merge => [merge.event_id, merge]));
    for (const event of visible) {
        const node = document.getElementById("event").content.firstElementChild.cloneNode(true);
        node.querySelector("time").dateTime = event.ts;
        node.querySelector("time").textContent = date(event.ts);
        node.querySelector(".event-content").replaceWith(eventText(event));
        if (event.kind === "merged") {
            const merge = mergesByEvent.get(event.id);
            if (merge?.undoable) {
                const action = document.createElement("div");
                action.className = "actions";
                const undo = actionButton("Undo merge", "unmerge");
                undo.addEventListener("click", () => reviewMerge(merge));
                action.append(undo);
                node.querySelector(".event-content").append(action);
            }
        }
        container.append(node);
    }
    byId("events-empty").hidden = events.length > 0;
    byId("events-empty").textContent = events.length
        ? ""
        : "Dream has not handled a nightly run yet. Its first run will appear here.";
    const more = byId("more-events");
    more.hidden = showAllEvents || events.length <= 30;
    more.textContent = `Show ${events.length - 30} older events`;
}

function eventText(event) {
    const rule = event.rule_id ? `#${event.rule_id}` : "Dream";
    const details = event.data || {};
    const line = document.createElement("p");
    const message = {
        created: `New rule ${rule}: ${event.detail || ""}`,
        correction: `Correction linked to ${rule}. ${event.detail || ""}`,
        ready: `Rule ${rule} is ready for review.`,
        queued: `Rule ${rule} is queued for the next instructions update.`,
        proposed: `Rule ${rule} is proposed for review.`,
        active: `Rule ${rule} is active.`,
        promoted: `Rule ${rule} is live. ${event.detail || ""}`,
        weak: `Rule ${rule} is weak. ${event.detail || ""}`,
        healed: `Rule ${rule} healed. ${event.detail || ""}`,
        retired: `Rule ${rule} was retired.`,
        merged: `Rule #${details.source} merged into #${details.target}.`,
        unmerged: `Merge #${details.merge_id} was undone.`,
        edited: `Rule ${rule} was edited.`,
        strengthened: `Rule ${rule} was rewritten.`,
        pushed: `Dotfiles update pushed. ${details.ref || ""}`,
        run_summary: "Nightly pass",
        init: `Dream started at watermark ${event.detail || ""}`,
        rewind: `Scan watermark moved back. ${event.detail || ""}`,
    }[event.kind] || `${event.kind}: ${event.detail || ""}`;
    const text = document.createElement("div");
    text.className = "event-content";
    line.textContent = message;
    text.append(line);
    if (event.actor === "dashboard") {
        const actor = document.createElement("p");
        actor.className = "muted";
        actor.textContent = "You chose this in the dashboard.";
        text.append(actor);
    }
    if (event.kind === "merged") {
        text.append(eventComparison(
            ["Source rule", details.source_text],
            ["Kept rule", details.target_text],
        ));
    } else if (["edited", "strengthened"].includes(event.kind)) {
        text.append(eventComparison(["Before", details.before], ["After", details.after]));
    } else if (event.kind === "run_summary") {
        const summary = document.createElement("p");
        summary.className = "muted";
        summary.textContent = `${count(details.pairs_judged || 0, "pair")} judged · ${count(details.corrections || 0, "correction")} · ${count(details.new_rules || 0, "new rule")} · ${count(details.merges || 0, "merge")} · ${count(details.rewrites || 0, "rewrite")} · ${count(details.pushes || 0, "push")} · ${count(details.healed || 0, "healed")} · ${count(details.weak || 0, "weak")}`;
        text.append(summary);
    }
    return text;
}

function eventComparison(...entries) {
    const wrapper = document.createElement("div");
    wrapper.className = "event-compare";
    for (const [label, value] of entries) {
        const item = document.createElement("div");
        const heading = document.createElement("strong");
        heading.textContent = label;
        const content = document.createElement("p");
        content.textContent = value || "No text recorded.";
        item.append(heading, content);
        wrapper.append(item);
    }
    return wrapper;
}

function addCorrection(item, correction) {
    const quote = document.createElement("blockquote");
    const words = correction.user_text || "No user text recorded.";
    quote.textContent = words;
    if (words.length > 500) {
        quote.classList.add("clipped");
        const toggle = document.createElement("button");
        toggle.type = "button";
        toggle.className = "quote-toggle";
        toggle.textContent = "Show full correction";
        toggle.setAttribute("aria-expanded", "false");
        toggle.addEventListener("click", () => {
            const expanded = quote.classList.toggle("clipped") === false;
            toggle.textContent = expanded ? "Show less" : "Show full correction";
            toggle.setAttribute("aria-expanded", String(expanded));
        });
        item.append(quote, toggle);
    } else {
        item.append(quote);
    }
}

function addRuleActions(container, rule) {
    if (rule.status === "retired") return;
    if (rule.scope !== "user" && rule.status === "proposed") {
        container.append(actionButton("Mark applied", "apply", true));
    } else if (["candidate", "ready"].includes(rule.status)) {
        container.append(actionButton("Promote", "promote", true));
    }
    container.append(actionButton("Edit", "edit"), actionButton("Reject", "reject"));
    for (const button of container.querySelectorAll("button")) {
        button.addEventListener("click", () => review(rule, button.dataset.action));
    }
}

function addTimeline(container, rule) {
    if (!["active", "weak", "healed"].includes(rule.status) || !rule.active_since) return;
    const timeline = container.querySelector(".timeline");
    timeline.hidden = false;
    const liveAt = Date.parse(rule.active_since);
    const correctionDates = rule.corrections.map(item => Date.parse(item.ts)).filter(Number.isFinite);
    const start = Math.min(liveAt, ...correctionDates);
    const end = Math.max(Date.now(), liveAt, ...correctionDates);
    const span = Math.max(1, end - start);
    const livePosition = ((liveAt - start) / span) * 100;
    const track = container.querySelector(".timeline-track");
    track.style.setProperty("--live-position", `${livePosition}%`);
    track.setAttribute("aria-label", `Rule went live ${date(rule.active_since)}. Corrections after the line are recurrences.`);
    for (const correction of rule.corrections) {
        const timestamp = Date.parse(correction.ts);
        if (!Number.isFinite(timestamp)) continue;
        const dot = document.createElement("span");
        const afterLive = timestamp > liveAt;
        dot.className = `timeline-dot${afterLive ? " after-live" : " live-point"}`;
        dot.style.left = `${((timestamp - start) / span) * 100}%`;
        dot.title = `${date(correction.ts)}${afterLive ? ", after rule went live" : ", before rule went live"}`;
        track.append(dot);
    }
    const due = liveAt + data.healing.days * 86400000;
    const days = Math.max(0, Math.ceil((due - Date.now()) / 86400000));
    container.querySelector(".timeline-label").textContent =
        `Live ${shortDate(rule.active_since)} · ${days ? count(days, "day") + " until check" : "14-day check due"}`;
}

function renderRules(focusId) {
    const query = search.value.trim().toLowerCase();
    const matches = data.rules.filter(rule =>
        (!filter.value || rule.status === filter.value) &&
        [rule.title, rule.scope, rule.rule_text, rule.wrong_behavior, rule.right_behavior, `#${rule.id}`]
            .some(field => (field || "").toLowerCase().includes(query))
    );
    const nodes = [];
    for (const rule of matches) {
        const details = document.getElementById("rule").content.firstElementChild.cloneNode(true);
        const find = selector => details.querySelector(selector);
        details.id = `rule-${rule.id}`;
        find(".rule-title").textContent = rule.title;
        find(".badge").textContent = rule.status;
        find(".badge").dataset.status = rule.status;
        find(".meta").textContent = `#${rule.id} · ${rule.scope} · ${count(rule.repeat_count, "correction")} · ${count(rule.session_count, "session")}`;
        find(".instruction").textContent = rule.rule_text;
        find(".wrong").textContent = rule.wrong_behavior;
        find(".right").textContent = rule.right_behavior;
        addTimeline(details, rule);
        addRuleActions(find(".actions"), rule);
        for (const correction of rule.corrections) {
            const item = document.createElement("li");
            const when = document.createElement("time");
            when.dateTime = correction.ts;
            when.textContent = date(correction.ts);
            const session = document.createElement("code");
            session.textContent = correction.session_id;
            item.append(when);
            addCorrection(item, correction);
            item.append("Session ", session);
            find(".corrections").append(item);
        }
        nodes.push(details);
    }
    ruleList.replaceChildren(...nodes);
    if (!matches.length) {
        ruleList.textContent = data.rules.length ? "No matching rules." : "No rules yet. Run Dream to review new turns.";
        return;
    }
    const current = byId(focusId) || ruleList.firstElementChild;
    current.open = true;
    if (focusId) current.querySelector("summary").focus();
}

function renderAll(focusNext = false) {
    const total = data.rules.reduce((sum, rule) => sum + rule.corrections.length, 0);
    byId("counts").textContent = `${count(data.rules.length, "rule")} · ${count(total, "correction")}`;
    byId("through").textContent = data.scanned_through ? `Local turns through ${date(data.scanned_through)}` : "No turns have been scanned.";
    renderStatusline();
    renderAttention(focusNext);
    renderHealth();
    renderEvents();
    const previous = filter.value;
    filter.replaceChildren(new Option("All statuses", ""));
    for (const status of priority) {
        const n = data.rules.filter(rule => rule.status === status).length;
        if (n) filter.add(new Option(`${status[0].toUpperCase()}${status.slice(1)} (${n})`, status));
    }
    filter.value = data.rules.some(rule => rule.status === previous) ? previous : "";
    renderRules(focusNext ? undefined : ruleList.querySelector("[open]")?.id);
}

async function refresh(message = "", focusNext = false) {
    const refreshButton = byId("refresh");
    refreshButton.disabled = true;
    feedback.className = "";
    feedback.textContent = message;
    try {
        data = await request("snapshot");
        renderAll(focusNext);
    } catch (error) {
        feedback.className = "failure";
        feedback.textContent = `Could not read the local ledger. ${error.message} Refresh after you fix the problem.`;
        byId("statusline").textContent = "Dream cannot read the local ledger.";
        byId("needs-empty").hidden = false;
        byId("needs-empty").textContent = "Run Dream init if this is a new ledger, then refresh.";
        byId("counts").textContent = "Local ledger unavailable";
    } finally {
        refreshButton.disabled = false;
    }
}

dialog.querySelector("form").addEventListener("submit", async event => {
    event.preventDefault();
    const action = selection.action;
    byId("confirm").disabled = byId("cancel").disabled = true;
    try {
        const result = await request("review", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
                ...selection,
                text: action === "edit" ? byId("text").value : undefined,
            }),
        });
        dialog.close();
        const id = selection.id;
        const messages = {
            queued: `Rule #${id} is queued for the next nightly dotfiles update.`,
            proposed: `Rule #${id} is proposed for ${result.scope || "the repository"}.`,
            active: `Rule #${id} is marked applied and its check starts now.`,
            retired: `Rule #${id} is retired.`,
            unmerged: `Merge #${result.merge_id} was undone. Its corrections are restored.`,
        };
        await refresh(messages[result.status] || messages[result.unmerged ? "unmerged" : ""] || "Saved.", true);
    } catch (error) {
        byId("error").textContent = `${error.message} Refresh the dashboard and try again.`;
    } finally {
        byId("confirm").disabled = byId("cancel").disabled = false;
    }
});

dialog.addEventListener("cancel", event => {
    if (byId("confirm").disabled) event.preventDefault();
});
byId("cancel").addEventListener("click", () => dialog.close());
byId("refresh").addEventListener("click", () => refresh());
byId("more-events").addEventListener("click", () => {
    showAllEvents = true;
    renderEvents();
});
search.addEventListener("input", () => data && renderRules());
filter.addEventListener("change", () => data && renderRules());
refresh();
