const byId = id => document.getElementById(id);
const dialog = document.querySelector("dialog");
const search = byId("search");
const filter = byId("filter");
const feedback = byId("feedback");
const list = byId("rules");
const priority = ["weak", "ready", "candidate", "queued", "proposed", "active", "healed", "retired"];
const count = (n, noun) => `${n} ${noun}${n === 1 ? "" : "s"}`;
const date = timestamp => new Date(timestamp).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
let rules = [];
let selection;

async function request(path, options) {
    const response = await fetch(path, options);
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || `Request failed (${response.status}).`);
    return data;
}

function review(rule, action) {
    selection = { id: rule.id, revision: rule.revision, status: rule.status, action };
    const edit = action === "edit";
    const reject = action === "reject";
    const label = { edit: "Edit", reject: "Reject", promote: "Promote" }[action];
    byId("action-title").textContent = `${label} rule #${rule.id}${edit ? "" : "?"}`;
    byId("selected").textContent = edit ? rule.title : rule.rule_text;
    byId("editor").hidden = !edit;
    byId("text").disabled = !edit;
    byId("text").value = rule.rule_text;
    byId("confirm").textContent = edit ? "Save" : label;
    byId("confirm").className = reject ? "danger" : "primary";
    let explanation = rule.scope === "user"
        ? "Dream will queue this text now. The next nightly run updates the public dotfiles instructions."
        : `Dream will list this as a proposal for ${rule.scope}. It will not change the repository.`;
    if (reject) {
        explanation = "Dream will retire this rule and keep its history. The next nightly run removes retired rules from the instructions.";
    } else if (edit && ["candidate", "ready"].includes(rule.status)) {
        explanation = `This edits the text only. The rule stays ${rule.status}.`;
    }
    if (!reject && rule.scope === "user") explanation += " Keep secrets and internal links out of the text.";
    byId("explain").textContent = explanation;
    byId("error").textContent = "";
    dialog.showModal();
    (edit ? byId("text") : byId("cancel")).focus();
}

function card(rule) {
    const details = byId("card").content.firstElementChild.cloneNode(true);
    const find = selector => details.querySelector(selector);
    details.id = `rule-${rule.id}`;
    find(".title").textContent = rule.title;
    find(".badge").textContent = rule.status;
    find(".badge").dataset.status = rule.status;
    find(".meta").textContent = `#${rule.id} · ${rule.scope} · ${count(rule.repeat_count, "correction")} · ${count(rule.session_count, "session")}`;
    find(".instruction").textContent = rule.rule_text;
    find(".wrong").textContent = rule.wrong_behavior;
    find(".right").textContent = rule.right_behavior;
    find(".actions").hidden = rule.status === "retired";
    find(".primary").hidden = !["candidate", "ready"].includes(rule.status);
    for (const button of details.querySelectorAll("button")) {
        button.onclick = () => review(rule, button.dataset.action);
    }
    for (const correction of rule.corrections) {
        const item = document.createElement("li");
        const quote = document.createElement("blockquote");
        quote.textContent = correction.user_text;
        const session = document.createElement("code");
        session.textContent = correction.session_id;
        item.append(date(correction.ts), quote, "Session ", session);
        find("ol").append(item);
    }
    return details;
}

function render(focusId) {
    const query = search.value.trim().toLowerCase();
    const matches = rules.filter(rule =>
        (!filter.value || rule.status === filter.value) &&
        [rule.title, rule.scope, rule.rule_text, `#${rule.id}`].some(field => field.toLowerCase().includes(query))
    );
    list.replaceChildren(...matches.map(card));
    if (!matches.length) {
        list.textContent = rules.length ? "No matching rules." : "No rules yet. Run Dream to review new turns.";
        return;
    }
    const current = byId(focusId) || list.firstElementChild;
    current.open = true;
    if (focusId) current.querySelector("summary").focus();
}

async function refresh(message = "", focusId = list.querySelector("[open]")?.id) {
    byId("refresh").disabled = true;
    feedback.className = "";
    feedback.textContent = message;
    try {
        const data = await request("snapshot");
        const { days, active, weak, healed, rate } = data.healing;
        rules = data.rules.sort((a, b) => priority.indexOf(a.status) - priority.indexOf(b.status)
            || b.repeat_count - a.repeat_count || b.id - a.id);
        const total = rules.reduce((sum, r) => sum + r.corrections.length, 0);
        byId("counts").textContent = `${count(rules.length, "rule")} · ${count(total, "correction")}`;
        byId("stats").hidden = false;
        byId("rate").textContent = rate === null ? "N/A" : `${rate}%`;
        byId("healed").textContent = healed;
        byId("weak").textContent = weak;
        byId("active").textContent = active;
        byId("measure").textContent = rate === null
            ? `No completed checks yet. A rule heals after ${days} days without another correction.`
            : `Healed and weak count completed checks. Active rules are still in their ${days}-day check.`;
        byId("through").textContent = data.scanned_through ? `Local turns through ${date(data.scanned_through)}` : "";
        const previous = filter.value;
        filter.replaceChildren(new Option("All statuses", ""));
        for (const status of priority) {
            const n = rules.filter(r => r.status === status).length;
            if (n) filter.add(new Option(`${status[0].toUpperCase()}${status.slice(1)} (${n})`, status));
        }
        filter.value = rules.some(r => r.status === previous) ? previous : "";
        render(focusId);
    } catch (error) {
        feedback.className = "failure";
        feedback.textContent = `${message} Could not refresh. ${error.message}`;
        if (!rules.length) byId("counts").textContent = "Local ledger unavailable";
    } finally {
        byId("refresh").disabled = false;
    }
}

dialog.querySelector("form").onsubmit = async event => {
    event.preventDefault();
    const { id, action } = selection;
    byId("confirm").disabled = byId("cancel").disabled = true;
    try {
        const result = await request("review", {
            method: "POST", headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ ...selection, text: action === "edit" ? byId("text").value : undefined }),
        });
        dialog.close();
        const update = { queued: "queued for the nightly dotfiles update", proposed: "proposed for the repository", retired: "retired" };
        await refresh(`Rule #${id} ${update[result.status] || "saved"}.`, `rule-${id}`);
    } catch (error) {
        byId("error").textContent = error.message;
    } finally {
        byId("confirm").disabled = byId("cancel").disabled = false;
    }
};
dialog.oncancel = event => { if (byId("confirm").disabled) event.preventDefault(); };
byId("cancel").onclick = () => dialog.close();
byId("refresh").onclick = () => refresh();
search.oninput = filter.onchange = () => render();
refresh();
