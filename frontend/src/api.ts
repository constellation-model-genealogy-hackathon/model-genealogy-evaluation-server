import { useEffect, useState } from "react";

export interface Identity {
    role: "admin" | "team";
    team_id: string | null;
}

export interface Team {
    id: string;
    name: string;
    api_key: string | null;
    github_repo_url: string | null;
    archived_at: string | null;
}

export interface Score {
    id: string;
    submitted_at: string;
    public_score: number;
    private_score: number;
}

export interface PublicSchedule {
    submission_deadline?: string;
    reduced_cooldown_from?: string;
    reduced_cooldown_seconds?: number;
    last_minute_cooldown_from?: string;
    last_minute_cooldown_seconds?: number;
}

export interface NodeMemory { used_bytes: number; total_bytes: number }

export interface TeamNode {
    name: string;
    status: "waiting" | "online" | "stale";
    last_seen_at: string | null;
    metrics: {
        cpu_percent: number | null;
        memory: NodeMemory;
        storage: (NodeMemory & { label: string; available_bytes: number })[];
        gpus: { index: number; name: string; utilization_percent: number | null; memory: NodeMemory | null; temperature_c: number | null }[] | null;
    } | null;
}

export interface Dashboard extends PublicSchedule {
    team: Team & { openrouter_api_key?: string | null };
    cooldown_seconds: number;
    latest: Score | null;
    history: Score[];
    best_public_score: number | null;
    best_private_score: number | null;
    next_submission_at: string | null;
    server_time: string;
    node: TeamNode | null;
}

export const capabilities = ["reasoning", "math", "IF", "agentic"] as const;
export const capabilityNames = { reasoning: "Reasoning", math: "Math", IF: "IF", agentic: "Agentic" };
export type Capability = (typeof capabilities)[number];
export type Cell = number | { mean: number; variance?: number };
export interface StudentDetail {
    id: string;
    split?: "public" | "private";
    teachers: string[];
    predictions: Record<Capability, Record<string, Cell>>;
    reference: Record<Capability, Record<string, number>>;
}

export interface Detail extends Score {
    students: StudentDetail[];
}

export interface Manifest extends PublicSchedule {
    id: string;
    students: Record<string, { split: "public" | "private"; teachers: string[] }>;
    cooldown_seconds: number;
}

export interface ScorePoint {
    submitted_at: string;
    score: number;
}

export interface Standing {
    id: string;
    name: string;
    latest_public_score: number | null;
    best_public_score: number | null;
    latest_private_score: number | null;
    best_private_score: number | null;
    score_history?: ScorePoint[];
}

export class ApiError extends Error {
    constructor(readonly status: number, message: string) {
        super(message);
    }
}

export function api(key: string | null, revoked?: () => void) {
    return async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
        const headers = new Headers(init.headers);
        if (key) headers.set("Authorization", `Bearer ${key}`);
        if (init.body) headers.set("Content-Type", "application/json");
        const response = await fetch(path, {
            ...init, headers, credentials: "omit", referrerPolicy: "no-referrer", cache: "no-store",
        });
        if (response.status === 401 && key) revoked?.();
        if (!response.ok) {
            const data = await response.json().catch(() => null);
            throw new ApiError(response.status, data?.error?.message ?? `Request failed (${response.status}).`);
        }
        return response.status === 204 ? undefined as T : await response.json() as T;
    };
}

export type Api = ReturnType<typeof api>;
export const publicApi = api(null);

export function useResource<T>(request: Api, path: string, pollMs?: number) {
    const [state, setState] = useState<{ data?: T; error?: string; updated?: number }>({});
    const [revision, reload] = useState(0);
    useEffect(() => {
        const controller = new AbortController();
        let timer: ReturnType<typeof setTimeout> | undefined;
        let pending = false;
        async function read() {
            if (pending) return;
            clearTimeout(timer);
            pending = true;
            try {
                const data = await request<T>(path, { signal: controller.signal });
                if (!controller.signal.aborted) setState({ data, updated: Date.now() });
            } catch (error) {
                if (!controller.signal.aborted) setState((previous) => ({
                    ...previous, error: error instanceof Error ? error.message : "Request failed.",
                }));
            } finally {
                pending = false;
                if (pollMs && !controller.signal.aborted && !document.hidden) {
                    timer = setTimeout(read, pollMs);
                }
            }
        }
        const onVisibility = () => document.hidden ? clearTimeout(timer) : void read();
        if (pollMs) document.addEventListener("visibilitychange", onVisibility);
        void read();
        return () => {
            controller.abort();
            clearTimeout(timer);
            document.removeEventListener("visibilitychange", onVisibility);
        };
    }, [request, path, pollMs, revision]);
    return { ...state, refresh: () => reload((value) => value + 1) };
}

export const score = (value?: number | null) => value == null ? "—" : value.toFixed(3);
export const dateTime = (value: string) => new Date(value).toLocaleString([], {
    month: "short", day: "numeric", hour: "numeric", minute: "2-digit", second: "2-digit",
});
