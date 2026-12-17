import { execFile } from "node:child_process";
import { randomUUID } from "node:crypto";
import { once } from "node:events";
import { readFile } from "node:fs/promises";
import { createServer } from "node:http";
import { homedir } from "node:os";
import { join } from "node:path";
import { promisify } from "node:util";

const run = promisify(execFile);
const script = join(homedir(), ".copilot/skills/dream/scripts/dream.py");
const assets = new Map([
    ["", ["dashboard.html", "text/html"]],
    ["dashboard.css", ["dashboard.css", "text/css"]],
    ["dashboard.js", ["dashboard.js", "text/javascript"]],
]);

async function dream(...args) {
    try {
        const { stdout } = await run("python3", [script, ...args], { timeout: 15000, maxBuffer: 32 * 1024 * 1024 });
        return JSON.parse(stdout);
    } catch (error) {
        if (error.stderr) throw new Error(error.stderr.trim());
        throw error;
    }
}

export const snapshot = () => dream("dashboard");

async function review({ action, id, revision, status, text, merge_id, source_revision, target_revision }) {
    const snapshotData = await snapshot();
    if (action === "unmerge") {
        const merge = snapshotData.merges.find(item => item.id === merge_id);
        if (!merge || merge.undone_at || !merge.undoable
            || merge.source_current_revision !== source_revision
            || merge.target_current_revision !== target_revision) {
            throw new Error("This merge changed. Refresh the dashboard and review it again.");
        }
        return dream(
            "unmerge", "--merge-id", String(merge_id),
            "--if-current", `merged:${source_revision},${merge.target_status}:${target_revision}`,
            "--actor", "dashboard",
        );
    }
    const { rules } = snapshotData;
    const rule = rules.find(r => r.id === id);
    if (!rule || rule.revision !== revision || rule.status !== status || status === "retired") {
        throw new Error("This rule changed. Refresh the dashboard and review it again.");
    }
    const args = ["--rule-id", String(id), "--if-current", `${status}:${revision}`, "--actor", "dashboard"];
    const via = rule.scope === "user" ? ["--via", "instructions"] : ["--via", "proposal", "--ref", rule.scope];
    if (action === "reject") return dream("retire", ...args, "--reason", "Rejected in the Dream dashboard");
    if (action === "promote" && ["candidate", "ready"].includes(status)) {
        return dream("promote", ...args, ...via, "--force");
    }
    if (action === "apply" && status === "proposed" && rule.scope !== "user") {
        const result = await dream(
            "promote", ...args, "--via", "manual", "--ref", "Applied in Dream dashboard",
        );
        return { ...result, scope: rule.scope };
    }
    if (action === "edit" && typeof text === "string" && !text.includes("\0")) {
        return dream("strengthen", ...args, ...via, `--rule-text=${text}`);
    }
    throw new Error("Select a valid action for this rule.");
}

export async function startServer() {
    const prefix = `/${randomUUID()}/`;
    const server = createServer(async (req, res) => {
        res.setHeader("Cache-Control", "no-store");
        res.setHeader("Referrer-Policy", "no-referrer");
        res.setHeader("X-Content-Type-Options", "nosniff");
        res.setHeader("Content-Security-Policy", "default-src 'self'; base-uri 'none'; object-src 'none'; form-action 'none'");
        res.setHeader("Content-Type", "application/json; charset=utf-8");
        if (req.headers.host !== host || !req.url.startsWith(prefix)) return res.writeHead(404).end();
        const route = req.url.slice(prefix.length);
        try {
            if (req.method === "GET" && assets.has(route)) {
                const [name, mime] = assets.get(route);
                const content = await readFile(new URL(name, import.meta.url));
                res.setHeader("Content-Type", `${mime}; charset=utf-8`);
                return res.end(content);
            }
            if (req.method === "GET" && route === "snapshot") {
                return res.end(JSON.stringify(await snapshot()));
            }
            const detail = /^(run|turn)\/(\d+)$/.exec(route);
            if (req.method === "GET" && detail) {
                return res.end(JSON.stringify(await dream("dashboard", `--${detail[1]}-id`, detail[2])));
            }
            if (req.method === "POST" && route === "review") {
                if (req.headers.origin !== `http://${host}` || req.headers["content-type"] !== "application/json") {
                    return res.writeHead(403).end();
                }
                let body = "";
                for await (const chunk of req.setEncoding("utf8")) {
                    body += chunk;
                    if (body.length > 4096) return res.writeHead(413).end();
                }
                const result = await review(JSON.parse(body));
                return res.end(JSON.stringify(result));
            }
            res.writeHead(404).end();
        } catch (error) {
            res.writeHead(500).end(JSON.stringify({ error: error.message }));
        }
    });
    server.listen(0, "127.0.0.1");
    await once(server, "listening");
    const host = `127.0.0.1:${server.address().port}`;
    return { server, url: `http://${host}${prefix}` };
}
