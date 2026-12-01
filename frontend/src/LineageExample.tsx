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
const hoverRadius = 21;
const releaseDelay = 500;
const accelerationDuration = 800;
const leaderDuration = 260;
const clamp = (value: number, min: number, max: number) => Math.max(min, Math.min(value, max));
const nodeCenter = (index: number, count: number) => (index + 0.5) / count;

interface Point { x: number; y: number }
interface Stream { teacher: number; student: number }
interface Particle extends Stream, Point {
    phase: number;
    speed: number;
    promptIndex: number;
    bendSeed: number;
    wavePhase: number;
    waveStrength: number;
    resumeAt: number;
}
interface Selection { particle: Particle; pinned: boolean; startedAt: number; revealed: boolean }
interface Callout { left: number; width: number; bend: Point; tipX: number }

const streams: Stream[] = teachers.flatMap((_, teacher) =>
    students.map((_, student) => ({ teacher, student })),
);

function streamPoint(particle: Particle, width: number): Point {
    const progress = particle.phase;
    const from = nodeCenter(particle.teacher, teachers.length);
    const to = nodeCenter(particle.student, students.length);
    const eased = progress * progress * (3 - 2 * progress);
    // The taper keeps the motion smooth and the endpoints fixed.
    const taper = Math.sin(progress * Math.PI) ** 2;
    const wave = Math.sin(3 * Math.PI * progress + particle.wavePhase)
        + 0.25 * Math.sin(7 * Math.PI * progress - particle.wavePhase);
    const drift = taper * wave * particle.waveStrength * Math.min(30, width * 0.06);
    return {
        x: width * (from + (to - from) * eased) + drift,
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
            wavePhase: Math.random() * 2 * Math.PI,
            waveStrength: 0.45 + Math.random() * 0.55,
            resumeAt: -Infinity,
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
    return <ul className="lineage-models" aria-label={`${kind} models`}
        style={{ top: (kind === "Teacher" ? teacherY : studentY) - 27 }}>
        {models.map((model, index) => <li key={model.name}>
            <span className="lineage-model-logo" style={{ borderColor: kind === "Teacher" ? teachers[index].color : undefined }}>
                <img alt="" width={34} height={34} src={`/assets/lineage/${model.logo}.png`} />
            </span>
            <span className="sr-only">{model.name}</span>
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
    const [labelParticle, setLabelParticle] = useState<Particle | null>(null);
    const [paused, setPaused] = useState(false);

    function select(particle: Particle | null, pinned = false) {
        const previous = held.current;
        if (!particle && !previous) return;
        if (previous && previous.particle === particle) {
            previous.pinned = pinned;
            return;
        }
        const now = performance.now();
        if (previous) previous.particle.resumeAt = now + releaseDelay;
        held.current = particle ? { particle, pinned, startedAt: now, revealed: false } : null;
        dirty.current = true;
        setLabelParticle(null);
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
            if (!moving && !dirty.current && (!held.current || held.current.revealed)) return;
            dirty.current = false;
            const width = boardWidth.current;
            const context = ctx!;
            context.clearRect(0, 0, width, height);
            const selection = held.current;
            const selected = selection?.particle;
            for (const dot of dots) {
                if (moving && dot !== selected) {
                    const speed = clamp((time - dot.resumeAt) / accelerationDuration, 0, 1);
                    dot.phase += dot.speed * speed * elapsed;
                    if (dot.phase >= 1) {
                        dot.phase %= 1;
                        dot.wavePhase = Math.random() * 2 * Math.PI;
                        dot.waveStrength = 0.45 + Math.random() * 0.55;
                    }
                }
                const point = streamPoint(dot, width);
                dot.x = point.x;
                dot.y = point.y;
                context.fillStyle = teachers[dot.teacher].color;
                context.beginPath();
                context.arc(dot.x, dot.y, dot === selected ? 8 : 4.5, 0, Math.PI * 2);
                context.globalAlpha = 0.2;
                context.fill();
                context.beginPath();
                context.arc(dot.x, dot.y, dot === selected ? 4 : 2.35, 0, Math.PI * 2);
                context.globalAlpha = 1;
                context.fill();
            }
            if (selection && selected) {
                const { bend, tipX } = calloutAt(selected, width);
                const progress = motion.matches ? 1 : clamp((time - selection.startedAt) / leaderDuration, 0, 1);
                const diagonalLength = Math.hypot(bend.x - selected.x, bend.y - selected.y);
                const horizontalLength = Math.abs(tipX - bend.x);
                const distance = progress * (diagonalLength + horizontalLength);
                const diagonalProgress = Math.min(1, distance / diagonalLength);
                context.beginPath();
                context.moveTo(selected.x, selected.y);
                context.lineTo(
                    selected.x + (bend.x - selected.x) * diagonalProgress,
                    selected.y + (bend.y - selected.y) * diagonalProgress,
                );
                if (distance > diagonalLength) {
                    const horizontalProgress = Math.min(1, (distance - diagonalLength) / horizontalLength);
                    context.lineTo(bend.x + (tipX - bend.x) * horizontalProgress, bend.y);
                }
                context.lineWidth = 1.25;
                context.strokeStyle = teachers[selected.teacher].color;
                context.stroke();
                if (progress === 1 && !selection.revealed) {
                    selection.revealed = true;
                    setLabelParticle(selected);
                }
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
        const current = held.current?.particle;
        if (event.type === "pointermove" && current && Math.hypot(x - current.x, y - current.y) <= hoverRadius + 5) {
            return current;
        }
        let distance = event.pointerType === "touch" ? 30 : hoverRadius;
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

    const sample = labelParticle ? datasets[labelParticle.teacher] : undefined;
    const callout = labelParticle ? calloutAt(labelParticle, boardWidth.current) : undefined;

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
            {labelParticle && sample && callout && <div className="lineage-callout" role="status"
                data-direction={callout.tipX < callout.bend.x ? "left" : "right"}
                style={{ left: callout.left, top: callout.bend.y, width: callout.width }}>
                <strong>{sample.name}</strong>
                <span className="lineage-prompt">{sample.prompts[labelParticle.promptIndex]}</span>
            </div>}
        </div>
    </section>;
}
