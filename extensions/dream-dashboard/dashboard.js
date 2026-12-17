const byId = id => document.getElementById(id);
const dialog = document.querySelector("dialog");
const search = byId("search");
const filter = byId("filter");
const feedback = byId("feedback");
const ruleList = byId("rules");
const priority = ["weak", "ready", "candidate", "queued", "proposed", "active", "healed", "retired"];
const proposalLabel = "I added this rule";
const count = (n, noun) => `${n} ${noun}${n === 1 ? "" : "s"}`;
const date = value => value ? new Date(value).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" }) : "Unknown date";
const shortDate = value => value ? new Date(value).toLocaleDateString(undefined, { month: "short", day: "numeric" }) : "Unknown date";
let data;
let selection;
let showAllEvents = false;
let rulesById;
let corrections;
const pages = [];
const evidence = byId("evidence");

function element(tag, ...content) {
    const node = document.createElement(tag);
    node.append(...content);
    return node;
}

function drill(label, open) {
    const button = element("button", label);
    button.className = "drill";
    button.type = "button";
    button.addEventListener("click", open);
    return button;
}

function inspect(title, ...content) {
    const heading = element("h1", title);
    heading.tabIndex = -1;
    pages.push({ nodes: [...evidence.childNodes], focus: document.activeElement, scroll: window.scrollY });
    byId("overview").hidden = true;
    byId("detail").hidden = false;
    byId("home").hidden = pages.length === 1;
    evidence.replaceChildren(heading, ...content);
    heading.focus();
    window.scrollTo(0, 0);
}

function back(home = false) {
    if (!pages.length) return;
    const page = home ? pages.splice(0)[0] : pages.pop();
    evidence.replaceChildren(...page.nodes);
    byId("overview").hidden = pages.length > 0;
    byId("detail").hidden = !pages.length;
    byId("home").hidden = pages.length === 1;
    page.focus.focus({ preventScroll: true });
    window.scrollTo(0, page.scroll);
}

byId("back").addEventListener("click", () => back());
byId("home").addEventListener("click", () => back(true));
document.addEventListener("keydown", event => {
    if (event.key === "Escape" && !dialog.open) back();
});

function entries(rows, render, empty) {
    if (!rows.length) return element("p", empty);
    const list = element("ul", ...rows.map(row => element("li", render(row))));
    list.className = "entries";
    return list;
}

function ruleLink(id, label) {
    const rule = rulesById.get(id);
    if (!rule) return `Rule #${id} (not in the ledger)`;
    return drill(label || `#${id} ${rule.title}`, () => {
        if (rule.merged_into) {
            inspect(`Rule #${id}: ${rule.title}`, element("p", rule.rule_text),
                element("p", "Corrections now belong to ", ruleLink(rule.merged_into), "."));
            return;
        }
        inspect(`Rule #${id}: ${rule.title}`,
            element("p", `${rule.status} · ${rule.scope} · `,
                correctionLink(rule.corrections), " · ", sessionLink(rule)),
            ruleBody(rule));
    });
}

function showRules(title, rules) {
    inspect(title, entries(rules, rule => element("div", ruleLink(rule.id),
        element("p", `${rule.status} · ${rule.scope} · `, correctionLink(rule.corrections))), "No rules in this group."));
}

function sessionLink(rule) {
    const sessions = [...new Set(rule.corrections.map(item => item.session_id))];
    return drill(count(sessions.length, "session"), () => inspect(`Sessions for ${rule.title}`,
        entries(sessions, id => element("div", id, element("p",
            correctionLink(rule.corrections.filter(item => item.session_id === id)))), "No sessions recorded.")));
}

function correctionLink(items, label = count(items.length, "correction")) {
    return drill(label, () => inspect(label, entries(items, item =>
        element("div", turnLink(item.turn_id), ` · ${date(item.ts)} · `, ruleLink(item.rule_id),
            element("p", excerpt(item.user_text))), "No corrections in this group.")));
}

function excerpt(words) {
    const text = (words || "").replace(/\s+/g, " ").trim();
    return text.length > 120 ? `${text.slice(0, 119)}…` : text;
}

function turnLink(id, label = `Turn ${id}`) {
    return drill(label, async () => {
        const correction = corrections.get(id);
        const context = element("div", "Reading the local session…");
        context.setAttribute("role", "status");
        const saved = element("div");
        if (correction) {
            saved.append(ruleLink(correction.rule_id), element("h3", "Your correction"));
            saved.append(element("blockquote", correction.user_text));
            saved.append(eventComparison(["What went wrong", correction.wrong_behavior], ["What to do instead", correction.right_behavior]));
        }
        inspect(`Turn ${id}`, saved, context);
        try {
            const turn = await request(`turn/${id}`);
            if (correction) saved.querySelector("blockquote").textContent = turn.user_text || correction.user_text;
            else saved.append(element("h3", "Your message"), element("blockquote", turn.user_text));
            context.replaceChildren(element("h3", "Previous Copilot reply"),
                element("blockquote", turn.assistant || "No previous reply recorded."),
                element("p", [date(turn.ts), turn.repository].filter(Boolean).join(" · ")),
                element("p", "Session ", element("code", turn.session_id)));
        } catch (error) {
            context.replaceChildren(element("p", `Cannot read the original exchange. ${error.message}`));
            if (correction) context.append(element("p", `${date(correction.ts)} · ${correction.session_id}`));
        }
    });
}

function commitLink(ref) {
    if (!/^[0-9a-f]{7,40}$/i.test(ref)) return ref || "No commit recorded.";
    const link = element("a", `dotfiles ${ref.slice(0, 7)}`);
    link.href = `https://github.com/JasonMore/dotfiles/commit/${ref}`;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    link.title = `Open commit ${ref} on GitHub`;
    return link;
}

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
    const label = { edit: "Edit", reject: "Reject", apply: `Start ${data.healing.days}-day check`, promote: "Promote" }[action];
    byId("action-title").textContent = applying
        ? `Did you add rule #${rule.id} to ${rule.scope}?`
        : `${label} rule #${rule.id}${editing ? "" : "?"}`;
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
        explanation = "Dream will mark this rule active and check new sessions for the same correction. It will not edit the repository.";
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

function proposalHelp(rule) {
    return `Dream does not edit ${rule.scope}. After you add this rule to its Copilot instructions, confirm here to start a ${data.healing.days}-day check.`;
}

function decisionReason(item, rule) {
    if (item.reason === "ready") return element("span", correctionLink(rule.corrections), " in ", sessionLink(rule),
        ". Promote adds this exact text at the next nightly run.");
    if (item.reason === "proposal") return proposalHelp(rule);
    if (item.reason === "repeated_weak") return element("span", drill(`${rule.weak_count} failed checks`,
        () => showChecks("weak", rule.id)), ". Review this rule before another rewrite.");
    return "The instructions file is full. It does not include this rule.";
}

function decisionLink() {
    return drill(count(data.attention.length, "decision"), () => showRules("Needs you",
        data.attention.map(item => rulesById.get(item.id)).filter(Boolean)));
}

function renderAttention(focusNext = false) {
    const container = byId("attention");
    const items = [...(data.attention || [])].sort((a, b) => {
        const order = { repeated_weak: 0, ready: 1, proposal: 2, overflow: 3 };
        return (order[a.reason] ?? 4) - (order[b.reason] ?? 4) || a.id - b.id;
    });
    const ruleMap = new Map(data.rules.map(rule => [rule.id, rule]));
    container.replaceChildren();
    byId("needs-count").replaceChildren(items.length ? decisionLink() : "");
    byId("needs-empty").hidden = items.length > 0;
    byId("needs-empty").textContent = items.length
        ? ""
        : "No decisions wait. Dream keeps checking new turns and live rules.";

    for (const item of items) {
        const rule = ruleMap.get(item.id);
        if (!rule) continue;
        const node = document.getElementById("decision").content.firstElementChild.cloneNode(true);
        const badge = node.querySelector(".badge");
        badge.textContent = item.reason === "repeated_weak" ? "Review" : item.reason;
        badge.dataset.status = item.reason;
        node.querySelector(".title").append(ruleLink(rule.id));
        node.querySelector(".reason").append(decisionReason(item, rule));
        node.querySelector(".rule-text").textContent = rule.rule_text;
        const actions = node.querySelector(".actions");
        if (item.reason === "ready") actions.append(actionButton("Promote", "promote", true));
        if (item.reason === "proposal") actions.append(actionButton(proposalLabel, "apply", true));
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
    if (focusNext) {
        const firstAction = container.querySelector(".actions button");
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
        return;
    }
    const status = byId("statusline");
    if (waiting) status.replaceChildren(decisionLink(), waiting === 1 ? " waits." : " wait.");
    else status.replaceChildren("Nothing needs you. ", drill(nextCheckText(), () => showChecks()));
    const queued = data.queued_rules.length;
    byId("queued-note").hidden = !queued;
    byId("queued-note").replaceChildren(drill(count(queued, "approved rule"), () => showStatus("queued")),
        " will push in the next nightly run.");
}

function nextCheckText() {
    const live = data.rules.filter(rule => rule.status === "active" && rule.active_since);
    if (!live.length) return "No checks in progress.";
    const due = live.map(rule => Date.parse(rule.active_since) + data.healing.days * 86400000);
    const days = Math.max(0, Math.ceil((Math.min(...due) - Date.now()) / 86400000));
    return `Next check ends in ${count(days, "day")}.`;
}

function showStatus(status) {
    showRules(`${status[0].toUpperCase()}${status.slice(1)} rules`, data.rules.filter(rule => rule.status === status));
}

function showChecks(kind, id) {
    const checks = data.checks.filter(event => (!kind || event.kind === kind) && (!id || event.rule_id === id));
    const title = kind === "weak" ? "Weak checks" : kind === "healed" ? "Healed checks" : "How healing works";
    const active = data.rules.filter(rule => rule.status === "active" && (!id || rule.id === id));
    const content = [element("p", `A check ends when a correction repeats or Dream scans ${data.healing.days} days without a repeat. The heal rate is the share of completed checks without a repeat.`)];
    if (!kind) {
        content.push(element("h3", "Checks in progress"), entries(active, rule =>
            element("div", ruleLink(rule.id), ` · Live since ${date(rule.active_since)}`), "No active checks."));
    }
    inspect(title, ...content, element("h3", "Completed checks"), eventList(checks, "No matching checks have finished."));
}

function renderHealth() {
    const counts = data.counts || {};
    byId("rate").textContent = data.healing.rate === null ? "N/A" : `${data.healing.rate}%`;
    byId("healed").textContent = data.healing.healed;
    byId("weak").textContent = data.healing.weak;
    byId("active").textContent = data.healing.active;
    byId("rate").parentElement.onclick = () => showChecks();
    byId("healed").parentElement.onclick = () => showChecks("healed");
    byId("weak").parentElement.onclick = () => showChecks("weak");
    byId("active").parentElement.onclick = () => showStatus("active");
    byId("measure").replaceChildren(data.healing.rate === null ? "No completed checks yet. " : "Heal rate uses completed checks. ",
        drill(`How the ${data.healing.days}-day check works`, () => showChecks()));
    const statusNames = ["candidate", "ready", "queued", "proposed", "active", "healed", "weak", "retired"];
    byId("status-counts").replaceChildren(...statusNames
        .filter(status => counts[status])
        .map(status => {
            const item = document.createElement("li");
            item.dataset.status = status;
            item.append(drill(`${status}: ${counts[status]}`, () => showStatus(status)));
            return item;
        }));
    const recent = [...corrections.values()].filter(item => item.ts >= data.correction_cutoff);
    byId("correction-rate").replaceChildren(correctionLink(recent,
        `${data.corrections_per_day.rate} corrections per day over the last ${data.corrections_per_day.days} days`));
}

const runMetrics = [
    ["pairs_judged", "pair", null], ["corrections", "correction", "correction"],
    ["new_rules", "new rule", "created"], ["merges", "merge", "merged"],
    ["rewrites", "rewrite", "strengthened"], ["pushes", "push", "pushed"],
    ["healed", "healed check", "healed"], ["weak", "weak check", "weak"],
];

function runCounts(run, id) {
    const summary = element("div");
    summary.className = "run-counts";
    for (const [key, noun, kind] of runMetrics) {
        const n = run[key] || 0;
        const label = `${n} ${noun}${n === 1 ? "" : noun === "push" ? "es" : "s"}${kind ? "" : " judged"}`;
        summary.append(drill(label, async () => {
            const body = element("div", "Loading report…");
            body.setAttribute("role", "status");
            inspect(label, element("p", `Report from ${date(run.at)}`), body);
            try {
                const { events, pairs } = await request(`run/${id}`);
                if (kind) {
                    body.replaceChildren(eventList(events.filter(event => event.kind === kind), "None in this report."));
                } else if (pairs) {
                    body.replaceChildren(element("p", "Each pair contains your message and the previous Copilot reply."),
                        entries(pairs, pair => element("div", turnLink(pair.turn_id), " · ",
                            pair.is_correction ? "Correction" : pair.reason || "Not a correction"), "No pairs in this report."));
                } else {
                    body.replaceChildren(element("p", "The ledger cannot match every pair to this report. These corrections have a recorded event."),
                        eventList(events.filter(event => event.kind === "correction"), "No corrections in this report."));
                }
            } catch (error) {
                body.textContent = `Cannot read this report. ${error.message}`;
            }
        }));
    }
    return summary;
}

function eventList(events, empty) {
    return entries(events, event => element("div", element("time", date(event.ts)), eventText(event)));
}

function renderEvents() {
    const container = byId("events");
    const events = (data.events || []).filter(event =>
        event.id !== data.last_run?.id
    );
    const visible = showAllEvents ? events : events.slice(0, 30);
    container.replaceChildren();
    byId("run-summary").replaceChildren();
    byId("run-date").textContent = "";
    if (data.last_run) {
        byId("run-date").append(drill(shortDate(data.last_run.at), () => inspect(
            `Nightly report · ${date(data.last_run.at)}`, runCounts(data.last_run, data.last_run.id),
            ...data.last_run.notes.map(note => element("p", note)))));
        byId("run-summary").append(runCounts(data.last_run, data.last_run.id));
        for (const note of data.last_run.notes || []) {
            const item = document.createElement("p");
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
        node.querySelector("time").append(drill(date(event.ts), () => {
            const minute = event.ts.slice(0, 16);
            const group = events.filter(item => item.ts.startsWith(minute));
            inspect(date(event.ts), element("p", "Activity recorded in this minute, newest first. Select a turn for the original exchange."),
                eventList(group, "No recorded activity."));
        }));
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
    const details = event.data || {};
    const line = document.createElement("p");
    const label = {
        created: "New rule", ready: "Ready for review", queued: "Queued for the next instructions update",
        proposed: "Proposed for review", active: "Active", promoted: "Now live", weak: "Correction repeated",
        healed: "Check passed", retired: "Retired", edited: "Edited", strengthened: "Rewritten",
    }[event.kind];
    const text = document.createElement("div");
    text.className = "event-content";
    text.append(line);
    if (label) {
        line.append(`${label}: `, ruleLink(event.rule_id));
        if (event.kind === "promoted" && event.detail?.startsWith("instructions ")) {
            line.append(" · ", commitLink(event.detail.slice("instructions ".length)));
        } else if (["ready", "weak", "healed"].includes(event.kind) && event.detail) {
            line.append(" · ", ruleLink(event.rule_id, event.detail));
        }
    } else if (event.kind === "correction") {
        const correction = corrections.get(event.turn_id);
        line.append(event.turn_id ? turnLink(event.turn_id) : "Correction", " linked to ", ruleLink(event.rule_id));
        if (correction) {
            const quote = element("p", excerpt(correction.user_text));
            quote.className = "excerpt";
            text.append(quote);
        }
    } else if (event.kind === "pushed") {
        line.append("Updated Copilot instructions · ", commitLink(details.ref));
        for (const id of details.activated || []) text.append(element("p", "Activated ", ruleLink(id)));
    } else if (event.kind === "merged" || event.kind === "unmerged") {
        line.append(ruleLink(details.source), event.kind === "merged" ? " merged into " : " restored from ", ruleLink(details.target));
    } else if (event.kind === "run_summary") {
        line.textContent = "Nightly report";
        text.append(runCounts(details, event.id));
    } else if (event.kind === "init" || event.kind === "rewind") {
        line.append(drill(event.kind === "init" ? "Started scanning local sessions" : "Reopened earlier turns for review",
            () => inspect("Scan position", element("p", "The watermark is the last turn Dream scanned. Moving it back keeps past judgments."),
                element("p", event.detail))));
    } else {
        line.textContent = `${event.kind}: ${event.detail || ""}`;
    }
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
        const help = element("p", proposalHelp(rule));
        help.className = "muted proposal-help";
        container.before(help);
        container.append(actionButton(proposalLabel, "apply", true));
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
    track.setAttribute("aria-label", `Rule went live ${date(rule.active_since)}. Select a point to read the exchange.`);
    for (const correction of rule.corrections) {
        const timestamp = Date.parse(correction.ts);
        if (!Number.isFinite(timestamp)) continue;
        const dot = turnLink(correction.turn_id, "");
        const afterLive = timestamp > liveAt;
        dot.className = `timeline-dot${afterLive ? " after-live" : " live-point"}`;
        dot.style.left = `${((timestamp - start) / span) * 100}%`;
        dot.title = `${date(correction.ts)}${afterLive ? ", after rule went live" : ", before rule went live"}`;
        dot.setAttribute("aria-label", `Turn ${correction.turn_id}, ${dot.title}`);
        track.append(dot);
    }
    const due = liveAt + data.healing.days * 86400000;
    const days = Math.max(0, Math.ceil((due - Date.now()) / 86400000));
    const state = rule.status === "active" ? (days ? count(days, "day") + " until check" : "Check due") : rule.status;
    container.querySelector(".timeline-label").append(
        drill(`Live ${shortDate(rule.active_since)} · ${state}`, () => showChecks(null, rule.id)));
}

function ruleBody(rule, body = byId("rule").content.querySelector(".body").cloneNode(true)) {
    const find = selector => body.querySelector(selector);
    find(".instruction").textContent = rule.rule_text;
    if (rule.promoted_via === "instructions" && rule.promoted_ref) {
        find(".instruction").append(" · ", commitLink(rule.promoted_ref));
    }
    find(".wrong").textContent = rule.wrong_behavior;
    find(".right").textContent = rule.right_behavior;
    addTimeline(body, rule);
    addRuleActions(find(".actions"), rule);
    for (const correction of rule.corrections) {
        const when = element("time", turnLink(correction.turn_id, date(correction.ts)));
        when.dateTime = correction.ts;
        const item = element("li", turnLink(correction.turn_id), " · ", when);
        addCorrection(item, correction);
        item.append("Session ", element("code", correction.session_id));
        find(".corrections").append(item);
    }
    return body;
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
        find(".meta").append(ruleLink(rule.id, `#${rule.id}`), ` · ${rule.scope} · `,
            correctionLink(rule.corrections), " · ", sessionLink(rule));
        ruleBody(rule, find(".body"));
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
    rulesById = new Map([...data.rules, ...data.merged_rules].map(rule => [rule.id, rule]));
    const items = data.rules.flatMap(rule => rule.corrections).sort((a, b) => b.ts.localeCompare(a.ts));
    corrections = new Map(items.map(item => [item.turn_id, item]));
    byId("counts").replaceChildren(drill(count(data.rules.length, "rule"), () => showRules("All rules", data.rules)),
        " · ", correctionLink(items));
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
        back(true);
        const id = selection.id;
        const messages = {
            queued: `Rule #${id} is queued for the next nightly dotfiles update.`,
            proposed: `Rule #${id} is proposed for ${result.scope || "the repository"}.`,
            active: `Rule #${id} is active. Dream started its ${data.healing.days}-day check.`,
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
