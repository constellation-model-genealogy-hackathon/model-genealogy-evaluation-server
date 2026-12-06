import { readFileSync } from "node:fs";
import { randomBytes, randomUUID } from "node:crypto";
import { benchmarkSamples } from "../src/lineageSamples";
import { expect, test, type APIRequestContext, type Page } from "@playwright/test";

const adminKey = "synthetic-administrator-key-for-browser-tests";
const auth = (key: string) => ({ Authorization: `Bearer ${key}` });
const predictions = JSON.parse(readFileSync(new URL("../../examples/submission.synthetic.json", import.meta.url), "utf8"));

async function register(request: APIRequestContext, name: string) {
    const response = await request.post("/v1/teams", {
        headers: auth(adminKey), data: { name, openrouter_api_key: `sk-or-v1-${randomBytes(32).toString("hex")}` },
    });
    expect(response.status()).toBe(201);
    return await response.json() as { id: string; api_key: string };
}

async function submit(request: APIRequestContext, key: string) {
    const response = await request.post("/v1/submissions", { headers: auth(key), data: predictions });
    expect(response.status()).toBe(201);
}

async function signIn(page: Page, key: string) {
    await page.getByLabel(/API key/).fill(key);
    await page.getByRole("button", { name: "Sign in", exact: true }).click();
}

function twoPagePdf() {
    const drawing = "0 0 0 rg\n12 12 30 30 re f\n";
    const page = "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 160 100] /Contents 4 0 R >>";
    const objects = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Pages /Kids [3 0 R 5 0 R] /Count 2 >>",
        page,
        `<< /Length ${drawing.length} >>\nstream\n${drawing}endstream`,
        page,
    ];
    let data = "%PDF-1.4\n";
    const offsets = objects.map((object, index) => {
        const offset = data.length;
        data += `${index + 1} 0 obj\n${object}\nendobj\n`;
        return offset;
    });
    const start = data.length;
    data += `xref\n0 6\n0000000000 65535 f \n`;
    for (const offset of offsets) data += `${String(offset).padStart(10, "0")} 00000 n \n`;
    return Buffer.from(data + `trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n${start}\n%%EOF\n`);
}

test("judges open write-up references and inspect private matrices beside the write-up", async ({ page, request }) => {
    const team = await register(request, "Judging fixture");
    const response = await request.post("/v1/submissions", { headers: auth(team.api_key), data: predictions });
    expect(response.status()).toBe(201);
    const { id } = (await response.json()).submission;
    const commit = "a".repeat(40);
    const pixel = Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4nGNgYGD4DwABBAEAX+XDSwAAAABJRU5ErkJggg==", "base64");
    const relativeImage = `https://raw.githubusercontent.com/example/fixture/${commit}/plots/delta.png`;
    const externalImage = "https://images.example.org/method.png";
    const paperPath = "vector_math/paper.pdf";
    const paperUrl = `https://github.com/example/fixture/blob/${commit}/${paperPath}`;
    await page.route(`https://raw.githubusercontent.com/example/fixture/${commit}/${paperPath}`, (route) =>
        route.fulfill({ contentType: "application/pdf", headers: { "Access-Control-Allow-Origin": "*" }, body: twoPagePdf() }));
    for (const url of [relativeImage, externalImage]) {
        await page.route(url, (route) => route.fulfill({ contentType: "image/png", body: pixel }));
    }
    await page.route(`**/v1/admin/judging/${team.id}/writeup`, (route) => route.fulfill({
        json: {
            writeup: {
                commit,
                url: `https://github.com/example/fixture/blob/${commit}/WRITEUP.md`,
                markdown: `# Our method\nSee submission #1, \`${id}\`, and [the result](/v1/teams/${team.id}/submissions/${id}).\n\n
See ${paperPath} for the full paper.\n\n
![Weight delta](plots/delta.png)\n\n
<img src="${externalImage}" alt="Method diagram" onerror="window.imageErrorRan = true">`,
            },
            isolation_writeup: {
                commit,
                url: `https://github.com/example/fixture/blob/${commit}/WRITEUP_ISOLATION.md`,
                markdown: "# Isolation method\nSee submission #1.",
            },
            paper: { commit, path: paperPath, url: paperUrl },
        },
    }));
    await page.goto(`/judging?team=${team.id}`);
    await signIn(page, adminKey);
    const writeup = page.getByRole("region", { name: "Write-up" });
    const scores = page.getByRole("region", { name: "Score history" });
    await expect(writeup.getByRole("heading", { name: "Our method" })).toBeVisible();
    expect((await scores.boundingBox())!.y).toBeLessThan((await writeup.boundingBox())!.y);
    for (const alt of ["Weight delta", "Method diagram"]) {
        const image = writeup.getByRole("img", { name: alt });
        await expect(image).toBeVisible();
        await expect.poll(() => image.evaluate((element: HTMLImageElement) => element.naturalWidth)).toBe(1);
        expect(await image.getAttribute("onerror")).toBeNull();
    }
    await expect(scores.getByRole("link", { name: "Submission #1" })).toBeVisible();
    const chart = await scores.getByRole("img", { name: /Score over time/ }).boundingBox();
    const submissions = await scores.locator(".judging-submissions").boundingBox();
    expect(submissions!.x).toBeGreaterThan(chart!.x + chart!.width);
    expect(submissions!.y).toBeCloseTo(chart!.y);
    for (const text of ["submission #1", id, "the result"]) {
        await expect(writeup.getByRole("link", { name: text, exact: true }))
            .toHaveAttribute("href", `/judging?team=${team.id}&submission=${id}`);
    }
    await writeup.getByRole("link", { name: "submission #1", exact: true }).click();
    const detail = page.getByRole("region", { name: "Submission details" });
    await detail.getByLabel("Checkpoint").selectOption("demo-private-a");
    await expect(detail.getByRole("heading", { name: "demo-private-a" })).toBeVisible();
    await expect(detail.getByRole("table", { name: "Prediction heatmap" })).toBeVisible();
    await expect(detail.getByRole("table", { name: "Reference heatmap" })).toBeVisible();
    await expect(writeup.getByRole("heading", { name: "Our method" })).toBeVisible();
    expect((await writeup.boundingBox())!.x).toBeLessThan((await detail.boundingBox())!.x);
    await writeup.getByRole("button", { name: "Isolation track" }).click();
    await expect(writeup.getByRole("heading", { name: "Isolation method" })).toBeVisible();
    await expect(writeup.getByRole("link", { name: /GitHub/ })).toHaveAttribute("href", /WRITEUP_ISOLATION\.md$/);
    await expect(detail.getByRole("heading", { name: "Submission #1" })).toBeVisible();
    await writeup.getByRole("button", { name: "Main track" }).click();
    await expect(writeup.getByRole("heading", { name: "Our method" })).toBeVisible();
    await writeup.getByRole("link", { name: paperPath }).click();
    const pdf = writeup.getByRole("region", { name: "PDF viewer" });
    await expect(pdf.getByLabel("PDF page 1")).toBeVisible();
    await expect(pdf.getByText("Page 1 of 2")).toBeVisible();
    await pdf.getByRole("button", { name: "Next page" }).click();
    await expect(pdf.getByLabel("PDF page 2")).toBeVisible();
    await expect(detail.getByRole("heading", { name: "Submission #1" })).toBeVisible();
    await page.reload();
    await expect(detail.getByRole("heading", { name: "Submission #1" })).toBeVisible();
});

test("organizer preview runs the full text-only announcement sequence locally", async ({ page, request }) => {
    await page.goto("/admin");
    await signIn(page, adminKey);
    const editor = page.getByRole("region", { name: "Announcements" });
    const preview = editor.getByRole("button", { name: "Preview", exact: true });
    const dialog = page.getByRole("dialog", { name: "Announcement" });
    await expect(editor.getByRole("button", { name: "Publish to site" })).toBeDisabled();
    const message = "An organizer-only preview.\nA second line.";
    await editor.getByLabel("Announcement message").fill(message);
    await preview.click();
    expect(await dialog.textContent()).toBe(message);
    await expect(dialog.getByRole("button")).toHaveCount(0);
    const text = dialog.locator(".announcement-message");
    await expect(text).toHaveCSS("text-align", "center");
    await expect(text).toHaveCSS("background-color", "rgba(0, 0, 0, 0)");
    await expect(text).toHaveCSS("border-top-width", "0px");
    expect(await dialog.evaluate((overlay) => {
        function timeline(element: Element) {
            const effect = element.getAnimations()[0].effect as KeyframeEffect;
            const { delay = 0, duration } = effect.getTiming();
            return effect.getKeyframes().map((frame) => [
                Math.round(delay + Number(duration) * frame.computedOffset),
                Number(frame.opacity),
            ]);
        }
        const bounds = overlay.getBoundingClientRect();
        return {
            coversViewport: bounds.x === 0 && bounds.y === 0 && bounds.width === innerWidth && bounds.height === innerHeight,
            backdrop: timeline(overlay.querySelector(".announcement-backdrop")!),
            message: timeline(overlay.querySelector(".announcement-message")!),
        };
    })).toEqual({
        coversViewport: true,
        backdrop: [[0, 0], [2000, 1], [9000, 1], [11000, 0]],
        message: [[2000, 0], [4000, 1], [7000, 1], [9000, 0]],
    });
    await expect(dialog).toHaveCount(0, { timeout: 13_000 });
    await expect(editor.getByLabel("Announcement message")).toHaveValue(message);
    expect(await (await request.get("/v1/announcement")).json()).toEqual({ announcement: null });
});

test("a completed public announcement stays seen and a new announcement plays", async ({ page }) => {
    await page.emulateMedia({ reducedMotion: "reduce" });
    let id = "first";
    await page.route("**/v1/announcement", (route) => route.fulfill({
        json: { announcement: { id, message: "Public test announcement." } },
    }));
    await page.goto("/guide");
    const dialog = page.getByRole("dialog", { name: "Announcement" });
    await expect(dialog.getByText("Public test announcement.")).toBeVisible();
    await expect(dialog.locator(".announcement-message")).toHaveCSS("opacity", "1");
    await expect(page.locator(".announcement-dialog")).toHaveCount(0, { timeout: 5000 });

    const loadedAnnouncement = page.waitForResponse("**/v1/announcement");
    await page.reload();
    await loadedAnnouncement;
    await expect(page.getByRole("heading", { name: "Submit predictions" })).toBeVisible();
    await expect(dialog).toHaveCount(0);

    id = "second";
    await expect(dialog).toBeVisible({ timeout: 13_000 });
});

test("team dashboard shows a two-second cooldown in the final public minute", async ({ page, request }) => {
    const team = await register(request, "Final-minute team");
    const lastMinute = "2026-12-06T02:29:00+00:00";
    await page.route(`**/v1/teams/${team.id}/dashboard`, async (route) => {
        const response = await route.fetch();
        await route.fulfill({ response, json: {
            ...await response.json(),
            server_time: lastMinute,
            submission_deadline: "2026-12-06T02:30:00+00:00",
            reduced_cooldown_from: "2026-12-06T02:20:00+00:00",
            reduced_cooldown_seconds: 300,
            last_minute_cooldown_from: lastMinute,
            last_minute_cooldown_seconds: 2,
        } });
    });
    await page.goto(`/dashboard#key=${team.api_key}`);
    await expect(page.getByText("One submission every 2 seconds")).toBeVisible();
});

test("live team dashboard renders both heatmap encodings, and shows public students only", async ({ page, request }) => {
    const team = await register(request, "Trace lab");
    const browserErrors: string[] = [];
    page.on("pageerror", (error) => browserErrors.push(error.message));
    page.on("console", (message) => {
        if (message.type() === "error") browserErrors.push(message.text());
    });
    await page.goto(`/dashboard#key=${team.api_key}`);
    await expect(page.getByRole("heading", { name: "Trace lab" })).toBeVisible();
    expect(page.url()).not.toContain(team.api_key);
    await expect(page.getByText("Awaiting first submission")).toBeVisible();
    await expect(page.getByText("One submission every 10 minutes")).toBeVisible();
    await submit(request, team.api_key);

    const latest = page.getByRole("button", { name: "Explore latest private score" });
    await expect(latest).toHaveText("50.000", { timeout: 15_000 });
    await expect(page.getByRole("button", { name: "Explore best private score" })).toHaveText("50.000");
    await expect(page.locator(".cooldown .metric-value")).toHaveText(/^\d{1,2}:\d{2}$/);
    await latest.click();
    const students = page.getByRole("complementary", { name: "Public student models" });
    await expect(students.getByRole("button")).toHaveCount(2);
    await expect(students.getByRole("button", { name: "demo-private-a" })).toHaveCount(0);
    const prediction = page.getByRole("table", { name: "Prediction heatmap" });
    const reference = page.getByRole("table", { name: "Reference heatmap" });
    await expect(prediction).toBeVisible();
    await expect(reference).toBeVisible();
    await expect(page.getByText("Amount · 0 to 1B (log color)")).toBeVisible();
    await expect(page.getByText("Rounder corners indicate higher variance")).toBeVisible();
    await expect(page.getByText(/Reference cells use/)).toHaveCount(0);
    await expect(prediction.getByTitle("Mean: 6M tokens.", { exact: true })).toBeVisible();
    const amount = prediction.getByTitle("Mean: 10M tokens. Variance: 4 M².");
    const probability = prediction.getByTitle("P(distilled) = 0.15", { exact: true });
    await expect(amount).toHaveCSS("background-color", /rgb\(/);
    expect(await amount.evaluate((element) => element.style.backgroundColor)).not.toEqual(
        await probability.evaluate((element) => element.style.backgroundColor),
    );
    expect(parseFloat(await amount.evaluate((element) => getComputedStyle(element).borderTopLeftRadius))).toBeGreaterThan(
        parseFloat(await probability.evaluate((element) => getComputedStyle(element).borderTopLeftRadius)),
    );
    await expect(reference.getByTitle("Reference: 12M tokens")).toHaveText("12M");
    await students.getByRole("button", { name: "demo-public-b" }).click();
    await expect(prediction.getByRole("columnheader", { name: "demo-teacher-a" })).toHaveCount(0);
    await expect(prediction.getByTitle("P(distilled) = 0.8", { exact: true })).toBeVisible();
    await page.setViewportSize({ width: 390, height: 844 });
    await expect(reference).toBeVisible();
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
    expect(browserErrors).toEqual([]);
    await page.getByRole("link", { name: "API guide" }).click();
    await expect(page.getByRole("heading", { name: "Submit predictions" })).toBeVisible();
    await expect(page.getByText(/Brier|default variance|amount baseline/i)).toHaveCount(0);
});

test("team dashboard updates and copies assigned SSH credentials", async ({ page, request, context }) => {
    const team = await register(request, "Node telemetry team");
    await page.goto(`/dashboard#key=${team.api_key}`);
    const node = page.getByRole("region", { name: "Node resources" });
    await expect(node.getByText("No node assigned.")).toBeVisible();
    await expect(page.getByText("Team dashboard", { exact: true })).toHaveCount(0);
    const nodeId = randomUUID();
    const registration = await request.put(`/v1/teams/${team.id}/node`, {
        headers: auth(adminKey), data: { node_id: nodeId, name: "team01", ssh_host: "node.example.org",
            ssh_user: "team01", ssh_port: 2222, ssh_password: "team-fixture-password" },
    });
    expect(registration.status()).toBe(200);
    const gib = 1024 ** 3;
    const report = await request.put(`/v1/nodes/${nodeId}/metrics`, {
        headers: auth((await registration.json()).node_key),
        data: {
            cpu_percent: 37.5, memory: { used_bytes: 96 * gib, total_bytes: 512 * gib },
            storage: [{ label: "Root disk", used_bytes: 120 * gib, total_bytes: 200 * gib, available_bytes: 68 * gib }],
            gpus: Array.from({ length: 8 }, (_, index) => ({
                index, name: "NVIDIA H100", utilization_percent: 81 - index,
                memory: index === 7 ? null : { used_bytes: 20 * gib, total_bytes: 80 * gib },
                temperature_c: 62 - index,
            })),
        },
    });
    expect(report.status()).toBe(204);
    await expect(node.getByText(/team01 · Online/)).toBeVisible({ timeout: 15_000 });
    await expect(node.getByRole("meter", { name: "CPU" })).toHaveAttribute("aria-valuetext", "37.5%");
    await expect(node.getByRole("meter", { name: "RAM", exact: true })).toHaveAttribute("aria-valuetext", "96 GiB / 512 GiB");
    await expect(node.getByText("68 GiB available")).toHaveCount(0);
    const submissionHeading = page.getByRole("heading", { name: "Submission history" });
    expect((await node.boundingBox())!.y).toBeLessThan((await submissionHeading.boundingBox())!.y);
    await context.grantPermissions(["clipboard-read", "clipboard-write"]);
    await node.getByRole("button", { name: "SSH access" }).click();
    const dialog = page.getByRole("dialog", { name: "SSH access" });
    await dialog.getByRole("button", { name: "Copy SSH command" }).click();
    expect(await page.evaluate(() => navigator.clipboard.readText())).toBe("ssh -o PubkeyAuthentication=no -p 2222 team01@node.example.org");
    await dialog.getByRole("button", { name: "Copy password" }).click();
    expect(await page.evaluate(() => navigator.clipboard.readText())).toBe("team-fixture-password");
    const copied = dialog.getByText("Copied", { exact: true });
    await expect(copied).toHaveCount(2);
    const dialogBounds = (await dialog.boundingBox())!;
    for (const status of await copied.all()) {
        const bounds = (await status.boundingBox())!;
        expect(bounds.y + bounds.height).toBeLessThan(dialogBounds.y + dialogBounds.height);
    }
    const close = dialog.getByRole("button", { name: "Close SSH access" });
    await expect(close).toHaveCSS("background-color", "rgba(0, 0, 0, 0)");
    await expect(close).toHaveCSS("border-top-width", "0px");
    await close.click();
    await expect(dialog).toHaveCount(0);
    await node.getByRole("button", { name: "SSH access" }).click();
    const reopened = (await dialog.boundingBox())!;
    await page.mouse.click(reopened.x + 8, reopened.y + 8);
    await expect(dialog).toBeVisible();
    await page.mouse.click(reopened.x - 8, reopened.y + 8);
    await expect(dialog).toHaveCount(0);
    await page.getByRole("button", {name: "Copy agent prompt"}).click();
    const prompt = await page.evaluate(() => navigator.clipboard.readText());
    expect(prompt).toContain("/v1/submissions?dry_run=true");
    expect(prompt).not.toContain(team.api_key);
    const gpuGrid = node.getByRole("group", { name: "GPU usage" });
    const cards = gpuGrid.getByRole("region", { name: /^GPU \d+$/ });
    await expect(cards).toHaveCount(8);
    await expect(gpuGrid).not.toContainText("NVIDIA H100");
    const first = cards.first();
    await expect(first.getByRole("heading", { name: "GPU 0" })).toBeVisible();
    await expect(first.getByText("62 °C")).toBeVisible();
    await expect(first.getByRole("meter", { name: "Utilization" })).toHaveAttribute("aria-valuetext", "81%");
    await expect(first.getByRole("meter", { name: "VRAM" })).toHaveAttribute("aria-valuetext", "20 GiB / 80 GiB");
    await expect(cards.last().getByText("Unavailable")).toBeVisible();
    for (const width of [1280, 390]) {
        await page.setViewportSize({ width, height: 844 });
        const bounds = await Promise.all((await cards.all()).map(async (card) => (await card.boundingBox())!));
        expect(new Set(bounds.map(({ x }) => x)).size).toBe(2);
        expect(new Set(bounds.map(({ y }) => y)).size).toBe(4);
        expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
    }
});

test("organizer sign-in survives reload and clears on revocation or sign-out", async ({ page }) => {
    await page.goto("/admin");
    await signIn(page, adminKey);
    await expect(page.getByRole("heading", { name: "Team roster" })).toBeVisible();
    await page.reload();
    await expect(page.getByRole("heading", { name: "Team roster" })).toBeVisible();

    await page.getByRole("link", { name: "Compare teams" }).click();
    await page.route("**/v1/me", (route) => route.fulfill({ status: 503 }), { times: 1 });
    await page.reload();
    await expect(page.getByRole("alert")).toHaveText("Request failed (503).");
    await page.reload();
    await expect(page.getByRole("heading", { name: "Compare teams" })).toBeVisible();

    await page.route("**/v1/me", (route) => route.fulfill({ status: 401 }), { times: 1 });
    await page.reload();
    await expect(page.getByRole("alert")).toHaveText("Request failed (401).");
    await page.reload();
    await expect(page.getByRole("heading", { name: "Organizer sign-in" })).toBeVisible();
    await expect(page.getByRole("alert")).toHaveCount(0);

    await signIn(page, adminKey);
    await page.getByRole("button", { name: "Sign out" }).click();
    await page.goto("/admin");
    await expect(page.getByRole("heading", { name: "Organizer sign-in" })).toBeVisible();
    await expect(page.getByRole("navigation")).toHaveCount(0);
});

test("organizers register and compare teams, team key rotation revokes the old key", async ({ page, request, context }) => {
    await page.goto("/");
    await expect(page.getByRole("heading", { name: "Model Genealogy Hackathon" })).toBeVisible();
    await expect(page.getByRole("heading", { name: "Team sign-in" })).toBeVisible();
    await expect(page.getByRole("navigation")).toHaveCount(0);
    const lineage = page.getByRole("region", { name: "Model lineage" });
    await expect(lineage.getByRole("list", { name: "Teacher models" })).toHaveText("GPTClaudeGemini");
    await expect(lineage.getByRole("list", { name: "Student models" })).toHaveText("DeepSeekKimiZ.aiQwen");
    await expect(lineage.locator(".lineage-models .sr-only")).toHaveCount(7);
    const pause = lineage.getByRole("button", { name: "Pause animation" });
    await pause.focus();
    await pause.press("Enter");
    await expect(pause).toHaveAttribute("aria-pressed", "true");
    const canvas = lineage.locator("canvas");
    await canvas.scrollIntoViewIfNeeded();
    const position = await canvas.evaluate((element) => {
        if (!(element instanceof HTMLCanvasElement)) throw new Error("Expected a canvas");
        const surface = element;
        const rect = surface.getBoundingClientRect();
        const ratio = surface.width / rect.width;
        const data = surface.getContext("2d")!.getImageData(0, 0, surface.width, surface.height).data;
        for (let y = Math.ceil(160 * ratio); y < 260 * ratio; y++) {
            for (let x = 0; x < surface.width; x++) {
                const offset = (y * surface.width + x) * 4;
                if (data[offset] === 22 && data[offset + 1] === 133 && data[offset + 2] === 109 && data[offset + 3] === 255) {
                    return { x: rect.left + x / ratio, y: rect.top + y / ratio };
                }
            }
        }
        throw new Error("Could not find a GPT particle");
    });
    await page.mouse.move(position.x, position.y);
    const datasetNames = benchmarkSamples.map(({ name }) => name);
    await expect.poll(async () =>
        datasetNames.includes(await lineage.getByRole("status").locator("strong").innerText()),
    ).toBe(true);
    await expect(lineage.locator(".lineage-prompt")).not.toBeEmpty();
    const label = lineage.getByRole("status");
    await expect(label).toHaveCSS("background-color", "rgba(0, 0, 0, 0)");
    await expect(label).toHaveCSS("animation-name", "lineage-reveal");
    expect(await label.evaluate((element) => {
        const lineY = element.getBoundingClientRect().top;
        const title = element.querySelector("strong")!.getBoundingClientRect();
        const prompt = element.querySelector(".lineage-prompt")!.getBoundingClientRect();
        return title.bottom < lineY && prompt.top > lineY;
    })).toBe(true);
    await page.getByLabel("API key").hover();
    await expect(lineage.getByRole("status")).toHaveCount(0);
    const inspect = lineage.getByRole("button", { name: "Inspect a sample" });
    await inspect.press("Enter");
    await expect(lineage.getByRole("status")).toBeVisible();
    await inspect.press("Escape");
    await expect(lineage.getByRole("status")).toHaveCount(0);
    await page.goto("/admin");
    await expect(page.getByRole("heading", { name: "Organizer sign-in" })).toBeVisible();
    await expect(page.getByRole("navigation")).toHaveCount(0);
    await signIn(page, adminKey);
    await expect(page.getByRole("navigation")).toBeVisible();
    const header = page.getByRole("banner");
    await expect(header).toHaveCSS("background-color", "rgb(227, 237, 223)");
    await expect(header.getByText("Organizer", { exact: true })).toBeVisible();
    await expect(header.getByRole("link", { name: "API guide" })).toHaveCount(0);
    await page.getByLabel("Team name").fill("Lineage group");
    const openRouterKey = "sk-or-v1-" + "ab".repeat(32);
    await expect(page.getByRole("button", { name: "Create team" })).toBeDisabled();
    await page.getByLabel("OpenRouter API key").fill(openRouterKey);
    await page.getByRole("button", { name: "Create team" }).click();
    await expect(page.getByRole("heading", { name: "Lineage group" })).toBeVisible();
    await expect(page.getByRole("link", { name: "Read the submission guide" })).toHaveCount(0);
    const teams = await request.get("/v1/teams", { headers: auth(adminKey) });
    const team = (await teams.json()).items.find(({ name }: { name: string }) => name === "Lineage group");
    await register(request, "Unlinked team");
    const setup = await request.get(`/v1/teams/${team.id}/repository-setup-key`, { headers: auth(adminKey) });
    const repository = "https://github.com/example/lineage-methods";
    const registered = await request.put(`/v1/teams/${team.id}/repository`, {
        headers: auth((await setup.json()).repository_setup_key), data: { github_repo_url: repository },
    });
    expect(registered.status()).toBe(200);
    await context.grantPermissions(["clipboard-read", "clipboard-write"]);
    const participant = await context.newPage();
    await participant.route("**/openrouter-usage", (route) => route.fulfill({
        json: {
            usage: {
                budget_usd: 500, spent_usd: 34.75, remaining_usd: 465.25,
                models: [{ model: "provider/example", spent_usd: 31.10, requests: 25 }],
                models_partial: false, as_of: "2026-12-05T21:00:00Z",
            },
        },
    }));
    await participant.goto("/dashboard");
    await signIn(participant, team.api_key);
    await expect(participant.getByRole("heading", { name: "Lineage group" })).toBeVisible();
    await participant.getByText("Team settings").click();
    await expect(participant.getByLabel("GitHub repository URL")).toHaveCount(0);
    await expect(participant.getByLabel("OpenRouter API key")).toHaveCount(0);
    await participant.getByRole("button", { name: "Copy OpenRouter key" }).click();
    expect(await participant.evaluate(() => navigator.clipboard.readText())).toEqual(openRouterKey);
    await expect(participant.getByRole("link", { name: "GitHub repo" })).toHaveAttribute("href", repository);
    const usage = participant.getByRole("region", { name: "OpenRouter usage" });
    const bar = usage.getByRole("group", { name: "$34.75 spent, $465.25 remaining" });
    await expect(bar).toBeVisible();
    await expect(usage.getByRole("table")).toHaveCount(0);
    const modelSegment = usage.getByRole("button", { name: "provider/example, 25 requests · $31.10 spent" });
    expect((await modelSegment.boundingBox())!.width / (await bar.boundingBox())!.width).toBeCloseTo(31.1 / 500, 2);
    await modelSegment.hover();
    await expect(usage.getByRole("tooltip")).toHaveText(/provider\/example.*25 requests · \$31.10 spent/);
    const remaining = usage.getByRole("button", { name: "Remaining budget, $465.25 remaining" });
    const tooltip = usage.getByRole("tooltip");
    await remaining.hover({ position: { x: 20, y: 5 } });
    await expect(tooltip).toHaveText(/\$465.25 remaining/);
    const firstPosition = (await tooltip.boundingBox())!;
    await remaining.hover({ position: { x: 70, y: 9 } });
    const secondPosition = (await tooltip.boundingBox())!;
    expect(secondPosition.x - firstPosition.x).toBeCloseTo(50, 0);
    expect(secondPosition.y - firstPosition.y).toBeCloseTo(4, 0);
    await remaining.hover({ position: { x: (await remaining.boundingBox())!.width - 2, y: 9 } });
    const rightPosition = (await tooltip.boundingBox())!;
    expect(rightPosition.x + rightPosition.width).toBeLessThanOrEqual(participant.viewportSize()!.width - 9);
    await participant.mouse.down();
    await participant.mouse.up();
    await expect(remaining).toHaveAttribute("aria-pressed", "true");
    const selectedOutline = /color\(srgb 0\.517647 0\.541176 0\.505882\) 0px 0px 0px 3px inset/;
    await expect(remaining).toHaveCSS("box-shadow", selectedOutline);
    expect(await tooltip.boundingBox()).toEqual(rightPosition);
    await participant.mouse.move(1, 1);
    await expect(remaining).toHaveCSS("box-shadow", selectedOutline);
    const barBounds = (await bar.boundingBox())!;
    const pinnedBounds = (await tooltip.boundingBox())!;
    expect(pinnedBounds.x).toBeCloseTo(barBounds.x, 0);
    expect(pinnedBounds.y).toBeGreaterThan(barBounds.y + barBounds.height);
    await modelSegment.hover();
    await expect(tooltip).toContainText("25 requests");
    await participant.mouse.move(1, 1);
    await expect(tooltip).toContainText("$465.25 remaining");
    expect(await tooltip.boundingBox()).toEqual(pinnedBounds);
    await participant.getByRole("heading", { name: "Lineage group" }).click();
    await expect(tooltip).toHaveCount(0);
    await expect(remaining).toHaveAttribute("aria-pressed", "false");
    await expect(remaining).toHaveCSS("box-shadow", "none");
    await modelSegment.focus();
    await participant.keyboard.press("Tab");
    await participant.keyboard.press("Shift+Tab");
    await expect(usage.getByRole("tooltip")).toContainText("25 requests");
    await page.getByRole("link", { name: "Teams", exact: true }).click();
    const rosterRow = page.locator(".roster-row").filter({ hasText: "Lineage group" });
    await expect(rosterRow.getByRole("link", { name: "GitHub repo" })).toHaveAttribute("href", repository);
    const withoutRepo = page.locator(".roster-row").filter({ hasText: "Unlinked team" });
    const left = async (row: typeof rosterRow) => (await row.getByText("Active", { exact: true }).boundingBox())!.x;
    expect(await left(rosterRow)).toBeCloseTo(await left(withoutRepo), 1);
    const viewport = page.viewportSize()!;
    await page.setViewportSize({ width: 390, height: 844 });
    expect(await left(rosterRow)).toBeCloseTo(await left(withoutRepo), 1);
    await page.setViewportSize(viewport);
    await rosterRow.getByRole("link", { name: "Open dashboard" }).click();
    participant.once("dialog", (dialog) => void dialog.accept());
    await participant.getByRole("button", { name: "Rotate team key" }).click();
    await expect.poll(async () =>
        (await request.get("/v1/me", { headers: auth(team.api_key) })).status(),
    ).toBe(401);
    await expect(participant.getByRole("heading", { name: "Lineage group" })).toBeVisible();
    await expect(participant.getByRole("button", { name: "Copy API key" })).toBeVisible();
    const updated = await request.get(`/v1/teams/${team.id}`, { headers: auth(adminKey) });
    await submit(request, (await updated.json()).api_key);
    await expect(page.getByRole("heading", { name: "Latest private score" })).toBeVisible();
    await page.getByRole("button", { name: "Refresh", exact: true }).click();
    const table = page.getByRole("table");
    await expect(table.getByRole("columnheader")).toHaveText(["Submitted", "Private score", "Public score"]);
    const cells = table.getByRole("row").nth(1).getByRole("cell");
    await expect(cells.nth(2)).toHaveText("96.573");
    await expect(cells.nth(2).getByRole("button")).toHaveCount(0);
    const privateScore = cells.nth(1).getByRole("button");
    await privateScore.click();
    await expect(privateScore).toHaveAttribute("aria-pressed", "true");
    await expect(page.getByRole("heading", { name: "Submission details" })).toBeVisible();
    await page.getByRole("link", { name: "Compare teams" }).click();
    await expect(page.getByText("Each dot is a submission.", { exact: false })).toHaveCount(0);
    await expect(page.getByRole("columnheader", { name: "Best private" })).toBeVisible();
    await expect(page.getByRole("row").filter({ hasText: "Lineage group" })).toContainText("96.573");
    await expect(participant.getByRole("link", { name: "Results", exact: true })).toHaveCount(0);
    await participant.getByRole("link", { name: "Score history" }).click();
    await expect(participant.getByRole("heading", { name: "Score history" })).toBeVisible();
    await expect(participant.getByRole("heading", { name: "Private scores", exact: true })).toBeVisible();
    await expect(participant.getByRole("img", { name: /Score over time, 1 submission, 1 record high/ })).toBeVisible();
    await expect(participant.getByRole("table")).toHaveCount(0);
    await expect(participant.getByText("Lineage group")).toHaveCount(0);
    await participant.getByRole("button", { name: "Sign out" }).click();
    await expect(participant.getByRole("heading", { name: "Team sign-in" })).toBeVisible();
    await expect(participant.getByRole("navigation")).toHaveCount(0);
});


test("comparison connects record highs and recalculates when a team is hidden", async ({ page }) => {
    const item = (id: string, name: string, scores: [number, number][]) => ({
        id, name,
        latest_private_score: scores.at(-1)![1],
        best_private_score: Math.max(...scores.map(([, score]) => score)),
        latest_public_score: 12,
        best_public_score: 13,
        score_history: scores.map(([minute, score]) => ({
            submitted_at: new Date(Date.UTC(2026, 11, 1, 0, minute)).toISOString(), score,
        })),
    });
    await page.route("**/v1/admin/standings?history=true", (route) => route.fulfill({
        json: { items: [
            item("a", "Aster", [[0, 2], [30, 1], [60, 4]]),
            item("z", "Zinnia", [[15, 3], [75, 5]]),
        ] },
    }));
    await page.addInitScript(() => {
        const trace = { line: [] as number[][], points: [] as number[][] };
        Object.assign(window, { chartTrace: trace });
        const prototype = CanvasRenderingContext2D.prototype;
        let path: number[][] = [];
        const begin = prototype.beginPath;
        const move = prototype.moveTo;
        const line = prototype.lineTo;
        const arc = prototype.arc;
        const stroke = prototype.stroke;
        prototype.beginPath = function () { path = []; return begin.call(this); };
        prototype.moveTo = function (x, y) { path.push([x, y]); return move.call(this, x, y); };
        prototype.lineTo = function (x, y) { path.push([x, y]); return line.call(this, x, y); };
        prototype.arc = function (...args) {
            if (args[2] === 5) trace.points.push(args.slice(0, 2) as number[]);
            return arc.apply(this, args);
        };
        prototype.stroke = function (...args: [] | [Path2D]) {
            if (this.lineWidth === 2 && this.strokeStyle === "#26352d") {
                trace.line = path;
                trace.points = [];
            }
            return Reflect.apply(stroke, this, args);
        };
    });
    await page.goto("/compare");
    await signIn(page, adminKey);
    const legend = page.getByRole("list", { name: "Teams ranked by best private score" });
    await expect(legend.getByRole("button").first()).toContainText("Zinnia");
    await expect(page.getByRole("img", { name: /5 submissions, 4 record highs/ })).toBeVisible();
    const zinnia = legend.getByRole("button", { name: /Zinnia/ });
    await zinnia.click();
    await expect(zinnia).toHaveAttribute("aria-pressed", "false");
    await expect(page.getByRole("img", { name: /3 submissions, 2 record highs/ })).toBeVisible();
    await expect.poll(() => page.evaluate(() => {
        const trace = (window as Window & { chartTrace?: { line: number[][]; points: number[][] } }).chartTrace;
        return trace?.points.length === 3 && JSON.stringify(trace.line) === JSON.stringify([trace.points[0], trace.points[2]]);
    })).toBe(true);
    await zinnia.click();
    await expect(page.getByRole("img", { name: /5 submissions, 4 record highs/ })).toBeVisible();
});
