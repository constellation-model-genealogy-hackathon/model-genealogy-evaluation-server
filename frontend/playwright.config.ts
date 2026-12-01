import { fileURLToPath } from "node:url";
import { defineConfig } from "@playwright/test";

const port = Number(process.env.GENEALOGY_TEST_PORT ?? 8785);
const baseURL = `http://127.0.0.1:${port}`;

export default defineConfig({
    testDir: "tests",
    use: { baseURL, browserName: "chromium" },
    webServer: {
        command: "uv run --locked python tests/browser_server.py",
        cwd: fileURLToPath(new URL("..", import.meta.url)),
        url: `${baseURL}/healthz`,
        gracefulShutdown: { signal: "SIGINT", timeout: 5000 },
    },
});
