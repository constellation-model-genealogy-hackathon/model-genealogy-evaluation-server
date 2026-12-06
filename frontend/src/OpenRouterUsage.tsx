import { type PointerEvent, useEffect, useRef, useState } from "react";
import { type Api, useResource } from "./api";

type ModelUsage = { model: string; spent_usd: number; requests: number };
type Usage = {
    spent_usd: number;
    remaining_usd: number | null;
    models: ModelUsage[] | null;
};

type Segment = {
    title: string;
    detail: string;
    weight: number;
    kind: "model" | "pending" | "remaining";
};

const dollars = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" });
const count = new Intl.NumberFormat("en-US");

function segmentsFor(usage: Usage): Segment[] {
    const models = usage.models ?? [];
    const reported = models.reduce((total, model) => total + Math.max(0, model.spent_usd), 0);
    const scale = reported > usage.spent_usd ? Math.max(0, usage.spent_usd) / reported : 1;
    const segments: Segment[] = models.map((model) => ({
        title: model.model,
        detail: `${count.format(model.requests)} ${model.requests === 1 ? "request" : "requests"} · ${dollars.format(model.spent_usd)} spent`,
        weight: Math.max(0, model.spent_usd) * scale,
        kind: "model",
    }));
    const pending = usage.spent_usd - reported;
    if (pending >= 0.005) {
        segments.push({ title: "Spend awaiting model breakdown", detail: `${dollars.format(pending)} spent`, weight: pending, kind: "pending" });
    }
    if (usage.remaining_usd !== null && usage.remaining_usd > 0) {
        segments.push({ title: "Remaining budget", detail: `${dollars.format(usage.remaining_usd)} remaining`, weight: usage.remaining_usd, kind: "remaining" });
    }
    if (!segments.some((segment) => segment.weight > 0)) {
        segments.push({ title: "OpenRouter usage", detail: `${dollars.format(usage.spent_usd)} spent`, weight: 1, kind: "remaining" });
    }
    return segments;
}

function positionTooltip(segment: HTMLButtonElement, source: "pointer" | "focus", x: number, below: number, above: number) {
    const bar = segment.parentElement;
    const tooltip = segment.querySelector<HTMLElement>(".usage-tooltip");
    if (!bar || !tooltip) return;

    const { left, top } = bar.getBoundingClientRect();
    const { clientWidth, clientHeight } = document.documentElement;
    const gap = 10;
    const tooltipLeft = Math.max(gap, Math.min(x + gap, clientWidth - tooltip.offsetWidth - gap));
    const tooltipTop = below + gap + tooltip.offsetHeight <= clientHeight - gap
        ? below + gap
        : Math.max(gap, above - tooltip.offsetHeight - gap);
    tooltip.style.setProperty(`--usage-${source}-left`, `${tooltipLeft - left}px`);
    tooltip.style.setProperty(`--usage-${source}-top`, `${tooltipTop - top}px`);
}

function followPointer(event: PointerEvent<HTMLButtonElement>) {
    if (event.pointerType === "touch") return;
    const segment = event.currentTarget;
    segment.toggleAttribute("data-hovered", true);
    positionTooltip(segment, "pointer", event.clientX, event.clientY, event.clientY);
}

export function OpenRouterUsage({ request, teamId }: { request: Api; teamId: string }) {
    const [pinned, setPinned] = useState<string | null>(null);
    const bar = useRef<HTMLDivElement>(null);
    useEffect(() => {
        if (!pinned) return;
        function clearSelection(event: MouseEvent) {
            if (event.target instanceof Node && !bar.current?.contains(event.target)) setPinned(null);
        }
        document.addEventListener("click", clearSelection, true);
        return () => document.removeEventListener("click", clearSelection, true);
    }, [pinned]);
    const resource = useResource<{ usage: Usage | null }>(request, `/v1/teams/${teamId}/openrouter-usage`, 60_000);
    const usage = resource.data?.usage;
    const summary = usage && [
        `${dollars.format(usage.spent_usd)} spent`,
        usage.remaining_usd === null ? null : `${dollars.format(usage.remaining_usd)} remaining`,
    ].filter(Boolean).join(", ");
    return <section className="openrouter-usage" aria-label="OpenRouter usage">
        <span className="usage-label">OpenRouter usage</span>
        {usage ? <div ref={bar} className="usage-bar" role="group" aria-label={summary || undefined}>
            {segmentsFor(usage).map((segment) => {
                const id = `${segment.kind}:${segment.title}`;
                return <button key={id} type="button"
                    className={`usage-segment usage-${segment.kind}`}
                    style={{ flexGrow: segment.weight }}
                    onPointerEnter={followPointer} onPointerMove={followPointer}
                    onPointerLeave={(event) => event.currentTarget.removeAttribute("data-hovered")}
                    onClick={() => setPinned((previous) => previous === id ? null : id)}
                    onFocus={(event) => {
                        const segment = event.currentTarget;
                        const { left, bottom, top } = segment.getBoundingClientRect();
                        positionTooltip(segment, "focus", left, bottom, top);
                    }}
                    aria-pressed={pinned === id}
                    aria-label={`${segment.title}, ${segment.detail}`}>
                    <span className="usage-tooltip" role="tooltip">
                        <strong>{segment.title}</strong>
                        <span>{segment.detail}</span>
                    </span>
                </button>;
            })}
        </div> : resource.error || resource.data
            ? <small className="notice" role="alert">{resource.error ?? "OpenRouter key missing. An organizer must assign one."}</small>
            : <small role="status">Loading…</small>}
    </section>;
}
