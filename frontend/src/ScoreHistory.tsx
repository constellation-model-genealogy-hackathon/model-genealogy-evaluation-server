import { useEffect, useMemo, useRef, useState } from "react";
import { type ScorePoint, dateTime, score } from "./api";

export interface ScoreSeries {
    id: string;
    name: string;
    best: number;
    points: ScorePoint[];
}

interface InkPoint {
    x: number;
    y: number;
    score: number;
    time: number;
    date: string;
    name: string;
    color: string;
}

const palette = ["#246252", "#365bad", "#a24627", "#724ca5", "#947019", "#2b708d", "#a2356a"];
const formatAxisDate = new Intl.DateTimeFormat(undefined, { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });

export function ScoreHistory({ series, compare = false }: { series: ScoreSeries[]; compare?: boolean }) {
    const [hidden, setHidden] = useState<Set<string>>(() => new Set());
    const [hover, setHover] = useState<InkPoint>();
    const colors = useRef(new Map<string, string>());
    const canvas = useRef<HTMLCanvasElement>(null);
    const hits = useRef<InkPoint[]>([]);
    const ranked = useMemo(() => [...series].sort((a, b) => b.best - a.best || a.name.localeCompare(b.name)), [series]);

    for (const team of ranked) {
        if (!colors.current.has(team.id)) {
            const index = colors.current.size;
            colors.current.set(team.id, palette[index] ?? `hsl(${(index * 137.508) % 360} 58% 37%)`);
        }
    }

    const allPoints = useMemo(() => ranked.flatMap(({ id, name, points }) => points.map((point) => ({
        team: id,
        name,
        date: point.submitted_at,
        time: Date.parse(point.submitted_at),
        score: point.score,
    }))).sort((a, b) => a.time - b.time || b.score - a.score), [ranked]);
    const visible = useMemo(() => allPoints.filter((point) => !hidden.has(point.team)), [allPoints, hidden]);
    const records = useMemo(() => {
        let high = -Infinity;
        return visible.filter((point) => {
            if (point.score <= high) return false;
            high = point.score;
            return true;
        });
    }, [visible]);

    useEffect(() => {
        const element = canvas.current;
        const ctx = element?.getContext("2d");
        if (!element || !ctx || !visible.length) return;
        let minScore = 100;
        let maxScore = 0;
        for (const point of allPoints) {
            minScore = Math.min(minScore, point.score);
            maxScore = Math.max(maxScore, point.score);
        }
        const low = Math.max(0, Math.floor((minScore - 5) / 10) * 10);
        const high = Math.min(100, Math.ceil((maxScore + 5) / 10) * 10);
        const first = allPoints[0].time;
        const last = allPoints[allPoints.length - 1].time;
        const xPad = Math.max(5 * 60_000, (last - first) * 0.05);
        const draw = () => {
            const width = element.clientWidth;
            const height = element.clientHeight;
            const scale = window.devicePixelRatio || 1;
            element.width = Math.round(width * scale);
            element.height = Math.round(height * scale);
            ctx.setTransform(scale, 0, 0, scale, 0, 0);
            const left = 42;
            const right = width - 18;
            const top = 16;
            const bottom = height - 44;
            const x = (time: number) => left + (time - first + xPad) / (last - first + 2 * xPad) * (right - left);
            const y = (value: number) => bottom - (value - low) / (high - low) * (bottom - top);
            ctx.font = "12px system-ui";
            ctx.textAlign = "right";
            ctx.textBaseline = "middle";
            ctx.lineWidth = 1;
            ctx.strokeStyle = "#d4d8cb";
            ctx.fillStyle = "#566153";
            const step = high - low >= 50 ? 20 : 10;
            for (let value = low; value <= high; value += step) {
                const row = y(value);
                ctx.beginPath();
                ctx.moveTo(left, row);
                ctx.lineTo(right, row);
                ctx.stroke();
                ctx.fillText(String(value), left - 8, row);
            }
            ctx.textAlign = "center";
            ctx.textBaseline = "top";
            const ticks = first === last ? 1 : width > 560 ? 4 : 2;
            for (let i = 0; i < ticks; i++) {
                const time = first + (last - first) * i / Math.max(1, ticks - 1);
                const text = formatAxisDate.format(time);
                const padding = ctx.measureText(text).width / 2 + 4;
                ctx.fillText(text, Math.max(padding, Math.min(width - padding, x(time))), bottom + 11);
            }
            ctx.strokeStyle = "#26352d";
            ctx.lineWidth = 2;
            if (records.length > 1) {
                ctx.beginPath();
                for (const [index, point] of records.entries()) {
                    if (index === 0) ctx.moveTo(x(point.time), y(point.score));
                    else ctx.lineTo(x(point.time), y(point.score));
                }
                ctx.stroke();
            }
            hits.current = visible.map((point) => ({
                ...point, x: x(point.time), y: y(point.score), color: colors.current.get(point.team)!,
            }));
            for (const point of hits.current) {
                ctx.beginPath();
                ctx.arc(point.x, point.y, 5, 0, 2 * Math.PI);
                ctx.fillStyle = point.color;
                ctx.fill();
                ctx.strokeStyle = "#fffef9";
                ctx.lineWidth = 1.4;
                ctx.stroke();
            }
        };
        const resize = new ResizeObserver(draw);
        resize.observe(element);
        draw();
        return () => resize.disconnect();
    }, [allPoints, records, visible]);

    function toggle(id: string) {
        setHover(undefined);
        setHidden((current) => {
            const next = new Set(current);
            if (next.has(id)) next.delete(id);
            else next.add(id);
            return next;
        });
    }

    return <>
        {compare && ranked.length > 0 && <ul className="chart-legend" aria-label="Teams ranked by best private score">
            {ranked.map((team) => <li key={team.id}>
                <button type="button" className="secondary" aria-pressed={!hidden.has(team.id)} onClick={() => toggle(team.id)}>
                    <span className="chart-swatch" aria-hidden="true" style={{ background: colors.current.get(team.id) }} />
                    {team.name} <small>{score(team.best)}</small>
                </button>
            </li>)}
        </ul>}
        {visible.length ? <>
            <p className="chart-description">Each dot is a submission. The line connects scores that set a new best.</p>
            <canvas ref={canvas} className="score-chart" role="img"
                aria-label={`Score over time, ${visible.length} submission${visible.length === 1 ? "" : "s"}, ${records.length} record high${records.length === 1 ? "" : "s"}`}
                onPointerMove={(event) => {
                    const bounds = event.currentTarget.getBoundingClientRect();
                    const target = { x: event.clientX - bounds.left, y: event.clientY - bounds.top };
                    let radius = 12;
                    let closest: InkPoint | undefined;
                    for (const point of hits.current) {
                        const distance = Math.hypot(point.x - target.x, point.y - target.y);
                        if (distance < radius) { radius = distance; closest = point; }
                    }
                    setHover(closest);
                }}
                onPointerLeave={() => setHover(undefined)}
            />
            <p className="chart-point muted">{hover && <>{compare && <>{hover.name} · </>}{score(hover.score)} · {dateTime(hover.date)}</>}</p>
        </> : <p>{allPoints.length ? "Select a team to show its scores." : "No submissions yet."}</p>}
    </>;
}
