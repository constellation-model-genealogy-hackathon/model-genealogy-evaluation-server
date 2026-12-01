import { readFileSync } from "node:fs";
import { benchmarkSamples } from "../src/lineageSamples";
import { expect, test, type APIRequestContext, type Page } from "@playwright/test";

const adminKey = "synthetic-administrator-key-for-browser-tests";
const auth = (key: string) => ({ Authorization: `Bearer ${key}` });
const predictions = JSON.parse(readFileSync(new URL("../../examples/submission.synthetic.json", import.meta.url), "utf8"));

async function register(request: APIRequestContext, name: string) {
    const response = await request.post("/v1/teams", { headers: auth(adminKey), data: { name } });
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
    await submit(request, team.api_key);

    const latest = page.getByRole("button", { name: "Explore latest public score" });
    await expect(latest).toHaveText("91.553", { timeout: 15_000 });
    await expect(page.getByRole("button", { name: "Explore best public score" })).toHaveText("91.553");
    await expect(page.locator(".cooldown")).toContainText(/\d\d:\d\d/);
    await latest.click();
    const students = page.getByRole("complementary", { name: "Public student models" });
    await expect(students.getByRole("button")).toHaveCount(2);
    await expect(students.getByRole("button", { name: "demo-private-a" })).toHaveCount(0);
    const prediction = page.getByRole("table", { name: "Prediction heatmap" });
    const reference = page.getByRole("table", { name: "Reference heatmap" });
    await expect(prediction).toBeVisible();
    await expect(reference).toBeVisible();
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
    await expect(header).toHaveCSS("background-color", "rgb(228, 237, 244)");
    await expect(header.getByText("Organizer", { exact: true })).toBeVisible();
    await expect(header.getByRole("link", { name: "API guide" })).toHaveCount(0);
    await page.getByLabel("Team name").fill("Lineage group");
    await page.getByRole("button", { name: "Create team" }).click();
    await expect(page.getByRole("heading", { name: "Lineage group" })).toBeVisible();
    await expect(page.getByRole("link", { name: "Read the submission guide" })).toHaveCount(0);
    const teams = await request.get("/v1/teams", { headers: auth(adminKey) });
    const team = (await teams.json()).items.find(({ name }: { name: string }) => name === "Lineage group");
    const participant = await context.newPage();
    await participant.goto("/dashboard");
    await signIn(participant, team.api_key);
    await expect(participant.getByRole("heading", { name: "Lineage group" })).toBeVisible();
    await participant.getByText("Team settings").click();
    participant.once("dialog", (dialog) => void dialog.accept());
    await participant.getByRole("button", { name: "Rotate team key" }).click();
    await expect.poll(async () =>
        (await request.get("/v1/me", { headers: auth(team.api_key) })).status(),
    ).toBe(401);
    await expect(participant.getByRole("heading", { name: "Lineage group" })).toBeVisible();
    await expect(participant.getByRole("button", { name: "Copy API key" })).toBeVisible();
    const updated = await request.get(`/v1/teams/${team.id}`, { headers: auth(adminKey) });
    await submit(request, (await updated.json()).api_key);
    await page.getByRole("link", { name: "Compare teams" }).click();
    await expect(page.getByRole("columnheader", { name: "Best private" })).toBeVisible();
    await expect(page.getByRole("row").filter({ hasText: "Lineage group" })).toContainText("91.553");
    await participant.getByRole("link", { name: "Results", exact: true }).click();
    await expect(participant.getByRole("heading", { name: "Public results" })).toBeVisible();
    await expect(participant.getByRole("table")).toContainText("91.553");
    await expect(participant.getByText("Lineage group")).toHaveCount(0);
    await participant.getByRole("button", { name: "Sign out" }).click();
    await expect(participant.getByRole("heading", { name: "Team sign-in" })).toBeVisible();
    await expect(participant.getByRole("navigation")).toHaveCount(0);
});
