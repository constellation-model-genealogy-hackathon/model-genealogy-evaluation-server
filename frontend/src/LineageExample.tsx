import { type PointerEvent, useEffect, useRef, useState } from "react";

const teachers = [
    { name: "GPT", logo: "gpt", color: "#16856d" },
    { name: "Claude", logo: "claude", color: "#c45b37" },
    { name: "Gemini", logo: "gemini", color: "#4969c2" },
];

const students = [
    { name: "DeepSeek", logo: "deepseek" },
    { name: "Kimi", logo: "kimi" },
    { name: "Z.ai", logo: "zai" },
    { name: "Qwen", logo: "qwen" },
];

const datasets = [
    {
        name: "Proof Sketches",
        prompts: [
            "Find the smallest integer whose square ends in the digits 44.",
            "Explain why two odd numbers always have an even sum.",
        ],
    },
    {
        name: "Constraint Writing",
        prompts: [
            "Write a weather report in exactly two sentences without using adjectives.",
            "Summarize the story using only words with one syllable.",
        ],
    },
    {
        name: "Tool Decisions",
        prompts: [
            "Use the calendar to find a time when all three teammates are free.",
            "Find the cheapest nonstop train and check whether the ticket is refundable.",
        ],
    },
];

const teacherY = 92;
const studentY = 340;
const startY = teacherY + 36;
const endY = studentY - 34;
const clamp = (value: number, min: number, max: number) => Math.max(min, Math.min(value, max));
const nodeCenter = (index: number, count: number) => (index + 0.5) / count;

interface Point { x: number; y: number }
interface Stream { teacher: number; student: number }
interface Particle extends Stream, Point {
    phase: number;
    speed: number;
    promptIndex: number;
    bendSeed: number;
}
interface Selection { particle: Particle; pinned: boolean }
interface Callout { left: number; width: number; bend: Point; tipX: number }

const streams: Stream[] = teachers.flatMap((_, teacher) =>
    students.map((_, student) => ({ teacher, student })),
);

function streamPoint(stream: Stream, progress: number, width: number): Point {
    const from = nodeCenter(stream.teacher, teachers.length);
    const to = nodeCenter(stream.student, students.length);
    const eased = progress * progress * (3 - 2 * progress);
    const spread = (stream.teacher - 1) * 9 + (stream.student - 1.5) * 5;
    return {
        x: width * (from + (to - from) * eased) + spread * Math.sin(progress * Math.PI),
        y: startY + (endY - startY) * progress,
    };
}

function createParticles(): Particle[] {
    return streams.flatMap((stream, index) =>
        Array.from({ length: 6 }, (_, offset) => ({
            ...stream,
            phase: (offset * 0.167 + index * 0.097) % 1,
            speed: 0.13 + ((index + offset * 3) % 8) * 0.013,
            promptIndex: (index + offset) % 2,
            bendSeed: (index * 17 + offset * 29) % 97,
            x: 0, y: 0,
        })),
    );
}

function calloutAt(particle: Particle, boardWidth: number): Callout {
    const margin = 10;
    const leftRoom = particle.x - margin;
    const rightRoom = boardWidth - particle.x - margin;
    const preferred = particle.bendSeed % 2 === 0 ? 1 : -1;
    const preferredRoom = preferred > 0 ? rightRoom : leftRoom;
    const direction = preferredRoom >= 160 ? preferred : rightRoom >= leftRoom ? 1 : -1;
    const room = direction > 0 ? rightRoom : leftRoom;
    const dx = clamp(30 + particle.bendSeed % 55, 20, room * 0.33);
    const dy = 25 + particle.bendSeed % 43;
    const vertical = particle.bendSeed % 4 < 2 ? -1 : 1;
    const minY = teacherY + 43;
    const maxY = studentY - 45;
    const firstY = particle.y + vertical * dy;
    const bendY = firstY >= minY && firstY <= maxY
        ? firstY
        : clamp(particle.y - vertical * dy, minY, maxY);
    const bend = { x: particle.x + direction * dx, y: bendY };
    const width = Math.min(220, room - dx);
    const tipX = bend.x + direction * width;
    return { left: Math.min(bend.x, tipX), width, bend, tipX };
}

function ModelNodes({ kind }: { kind: "Teacher" | "Student" }) {
    const models = kind === "Teacher" ? teachers : students;
    return <ul className={`lineage-models lineage-models-${kind.toLowerCase()}`} aria-label={`${kind} models`}
        style={{ top: (kind === "Teacher" ? teacherY : studentY) - 27 }}>
        {models.map((model, index) => <li key={model.name}>
            <span className="lineage-model-logo" style={{ borderColor: kind === "Teacher" ? teachers[index].color : undefined }}>
                <img alt="" width={34} height={34} src={`/assets/lineage/${model.logo}.png`} />
            </span>
            <span>{model.name}</span>
        </li>)}
    </ul>;
}

export function LineageExample() {
    const board = useRef<HTMLDivElement>(null);
    const canvas = useRef<HTMLCanvasElement>(null);
    const particles = useRef<Particle[] | null>(null);
    const held = useRef<Selection | null>(null);
    const boardWidth = useRef(0);
    const sampleIndex = useRef(0);
    const dirty = useRef(true);
    const animationPaused = useRef(false);
    const [selection, setSelection] = useState<Selection | null>(null);
    const [paused, setPaused] = useState(false);

    function select(particle: Particle | null, pinned = false) {
        if (!particle && !held.current) return;
        if (particle === held.current?.particle && pinned === held.current.pinned) return;
        const next = particle ? { particle, pinned } : null;
        held.current = next;
        dirty.current = true;
        setSelection(next);
    }

    useEffect(() => {
        const stage = board.current!;
        const surface = canvas.current!;
        const ctx = surface.getContext("2d");
        if (!ctx) return;
        const dots = particles.current ?? createParticles();
        particles.current = dots;
        const motion = window.matchMedia("(prefers-reduced-motion: reduce)");
        let height = 0;
        let frame = 0;
        let previous: number | undefined;
        const updateSize = () => {
            boardWidth.current = stage.clientWidth;
            height = stage.clientHeight;
            const pixelRatio = Math.min(2, window.devicePixelRatio || 1);
            surface.width = boardWidth.current * pixelRatio;
            surface.height = height * pixelRatio;
            ctx.setTransform(pixelRatio, 0, 0, pixelRatio, 0, 0);
            if (held.current) select(null);
            dirty.current = true;
        };
        const resize = new ResizeObserver(updateSize);
        resize.observe(stage);
        updateSize();

        function draw(time: number) {
            frame = requestAnimationFrame(draw);
            const elapsed = previous === undefined ? 0 : Math.min((time - previous) / 1000, 0.05);
            previous = time;
            const moving = !motion.matches && !animationPaused.current;
            if (!moving && !dirty.current) return;
            dirty.current = false;
            const width = boardWidth.current;
            const context = ctx!;
            context.clearRect(0, 0, width, height);
            for (const stream of streams) {
                context.beginPath();
                for (let step = 0; step <= 24; step++) {
                    const point = streamPoint(stream, step / 24, width);
                    if (!step) context.moveTo(point.x, point.y);
                    else context.lineTo(point.x, point.y);
                }
                context.globalAlpha = 0.17;
                context.strokeStyle = teachers[stream.teacher].color;
                context.lineWidth = 1;
                context.stroke();
            }
            const selected = held.current?.particle;
            for (const dot of dots) {
                if (moving && dot !== selected) dot.phase = (dot.phase + dot.speed * elapsed) % 1;
                const point = streamPoint(dot, dot.phase, width);
                dot.x = point.x;
                dot.y = point.y;
                const tail = streamPoint(dot, Math.max(0, dot.phase - 0.035), width);
                context.strokeStyle = teachers[dot.teacher].color;
                context.fillStyle = context.strokeStyle;
                context.globalAlpha = 0.34;
                context.lineWidth = 1.5;
                context.beginPath();
                context.moveTo(tail.x, tail.y);
                context.lineTo(dot.x, dot.y);
                context.stroke();
                context.beginPath();
                context.arc(dot.x, dot.y, dot === selected ? 8 : 4.5, 0, Math.PI * 2);
                context.globalAlpha = 0.2;
                context.fill();
                context.beginPath();
                context.arc(dot.x, dot.y, dot === selected ? 4 : 2.35, 0, Math.PI * 2);
                context.globalAlpha = 1;
                context.fill();
            }
            if (selected) {
                const { bend, tipX } = calloutAt(selected, width);
                context.beginPath();
                context.moveTo(selected.x, selected.y);
                context.lineTo(bend.x, bend.y);
                context.lineTo(tipX, bend.y);
                context.lineWidth = 1.25;
                context.strokeStyle = teachers[selected.teacher].color;
                context.stroke();
            }
        }
        frame = requestAnimationFrame(draw);
        return () => {
            resize.disconnect();
            cancelAnimationFrame(frame);
        };
    }, []);

    function nearest(event: PointerEvent<HTMLDivElement>) {
        const rect = event.currentTarget.getBoundingClientRect();
        const x = event.clientX - rect.left;
        const y = event.clientY - rect.top;
        let distance = event.pointerType === "touch" ? 22 : 12;
        let match: Particle | null = null;
        for (const particle of particles.current ?? []) {
            const separation = Math.hypot(x - particle.x, y - particle.y);
            if (separation < distance) {
                match = particle;
                distance = separation;
            }
        }
        return match;
    }

    function inspectSample() {
        const candidates = (particles.current ?? []).filter((dot) => dot !== held.current?.particle
            && dot.phase >= 0.26 && dot.phase <= 0.73);
        if (!candidates.length) return;
        select(candidates[sampleIndex.current++ % candidates.length], true);
    }

    const particle = selection?.particle;
    const sample = particle ? datasets[particle.teacher] : undefined;
    const callout = particle ? calloutAt(particle, boardWidth.current) : undefined;

    return <section className="lineage" aria-label="Model lineage" aria-describedby="lineage-description" onKeyDown={(event) => {
        if (event.key === "Escape") select(null);
    }}>
        <p className="sr-only" id="lineage-description">
            Illustrative paths and samples. Hover or tap a particle, or use the sample button.
        </p>
        <div className="lineage-controls">
            <button type="button" onClick={inspectSample}>Inspect a sample</button>
            <button type="button" aria-pressed={paused} onClick={() => {
                animationPaused.current = !animationPaused.current;
                dirty.current = true;
                setPaused(animationPaused.current);
            }}>Pause animation</button>
        </div>
        <div ref={board} className="lineage-board"
            onPointerMove={(event) => {
                if (event.pointerType !== "touch" && !held.current?.pinned) select(nearest(event));
            }}
            onPointerLeave={() => { if (!held.current?.pinned) select(null); }}
            onPointerDown={(event) => {
                const target = nearest(event);
                if (held.current?.pinned && target === held.current.particle) select(null);
                else select(target, true);
            }}>
            <canvas ref={canvas} aria-hidden="true" />
            <ModelNodes kind="Teacher" />
            <ModelNodes kind="Student" />
            {particle && sample && callout && <div className="lineage-callout" role="status"
                style={{ left: callout.left, top: callout.bend.y, width: callout.width }}>
                <strong>{sample.name}</strong>
                <span className="lineage-prompt">{sample.prompts[particle.promptIndex]}</span>
            </div>}
        </div>
    </section>;
}
