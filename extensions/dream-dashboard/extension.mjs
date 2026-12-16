import { CanvasError, createCanvas, joinSession } from "@microsoft/copilot-sdk/extension";
import manifest from "./extension.json" with { type: "json" };
import { snapshot, startServer } from "./server.mjs";

const [declaration] = manifest.canvases;
const servers = new Map();

async function summary() {
    try {
        const { rules, healing, scanned_through } = await snapshot();
        const statuses = {};
        let corrections = 0;
        for (const rule of rules) {
            statuses[rule.status] = (statuses[rule.status] ?? 0) + 1;
            corrections += rule.corrections.length;
        }
        return { rules: rules.length, statuses, corrections, healing, scanned_through };
    } catch (error) {
        throw new CanvasError("dream_read_failed", error.message);
    }
}

const dashboard = createCanvas({
    ...declaration,
    actions: [{ ...declaration.actions[0], handler: summary }],
    async open({ instanceId }) {
        if (!servers.has(instanceId)) {
            servers.set(instanceId, startServer().catch(error => {
                servers.delete(instanceId);
                throw error;
            }));
        }
        const { url } = await servers.get(instanceId);
        return { title: declaration.displayName, url };
    },
    async onClose({ instanceId }) {
        const pending = servers.get(instanceId);
        servers.delete(instanceId);
        if (pending) {
            const { server } = await pending;
            await new Promise(resolve => server.close(resolve));
        }
    },
});

await joinSession({ canvases: { definitions: [dashboard] } });
