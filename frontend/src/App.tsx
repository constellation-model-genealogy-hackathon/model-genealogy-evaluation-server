import { type FormEvent, type MouseEvent, type ReactNode, lazy, Suspense, useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
    type Api, type Dashboard, type Identity, type Manifest, type Score, type Standing, type Team,
    api, ApiError, dateTime, publicApi, score, useResource,
} from "./api";
import { SubmissionExplorer } from "./Heatmaps";
import { LineageExample } from "./LineageExample";
import { NodeUsage } from "./NodeUsage";
import { CopyButton } from "./CopyButton";
import { agentPrompt } from "./agentPrompt";
import { OpenRouterUsage } from "./OpenRouterUsage";
import { ScoreHistory, type ScoreSeries } from "./ScoreHistory";
import { AnnouncementDialog } from "./AnnouncementDialog";

type Session = { key: string; identity: Identity; id: number };
type Visit = (href: string, scroll?: boolean) => void;
type Announcement = { id: string; message: string };

const errorMessage = (error: unknown) => error instanceof Error ? error.message : "Request failed.";
const uuid = /^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/;
const teamPath = (id: string) => `/v1/teams/${id}`;
const teamHref = (id: string) => `/dashboard?team=${id}`;
const organizerStorageKey = "genealogy-organizer-key";
const Judging = lazy(() => import("./Judging").then((module) => ({ default: module.Judging })));
const announcementPath = "/v1/announcement";
const dismissedAnnouncementKey = "genealogy-dismissed-announcement";
const announcementExample = "Thanks for taking part in the hackathon.";

function savedOrganizerKey(): string | null {
    try {
        return sessionStorage.getItem(organizerStorageKey);
    } catch {
        return null;
    }
}

function rememberOrganizer(key: string | null) {
    try {
        if (key) sessionStorage.setItem(organizerStorageKey, key);
        else sessionStorage.removeItem(organizerStorageKey);
    } catch {
        // The dashboard still works in memory if browser storage is blocked.
    }
}

function Link({ href, visit, children, current }: {
    href: string; visit: Visit; children: ReactNode; current?: boolean;
}) {
    const follow = (event: MouseEvent<HTMLAnchorElement>) => {
        if (event.button !== 0 || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
        event.preventDefault();
        visit(href);
    };
    return <a href={href} onClick={follow} aria-current={current ? "page" : undefined}>{children}</a>;
}

function Notice({ error, refresh }: { error?: string; refresh?: () => void }) {
    return error ? <div className="notice" role="alert">{error}
        {refresh && <button className="secondary" onClick={refresh}>Retry</button>}
    </div> : null;
}

function Login({ signIn, busy, error, organizer }: {
    signIn: (key: string) => void; busy: boolean; error?: string; organizer: boolean;
}) {
    const [value, setValue] = useState("");
    return <>
        <section className="splash" aria-labelledby="splash-title">
            <div className="splash-intro">
                <h1 id="splash-title">Model Genealogy Hackathon</h1>
                <p>Trace which teachers shaped a model’s capabilities. Sign in to view your team’s predictions and results.</p>
            </div>
            <section className="panel login" aria-labelledby="sign-in-title">
                <h2 id="sign-in-title">{organizer ? "Organizer sign-in" : "Team sign-in"}</h2>
                <form onSubmit={(event) => { event.preventDefault(); signIn(value.trim()); }}>
                    <label>{organizer ? "Organizer API key" : "API key"}
                        <input type="password" required value={value} autoComplete="off" onChange={(event) => setValue(event.target.value)} />
                    </label>
                    <button disabled={busy || !value.trim()}>{busy ? "Signing in…" : "Sign in"}</button>
                    <Notice error={error} />
                </form>
            </section>
        </section>
        {!organizer && <LineageExample />}
    </>;
}

function TeamKey({ keyValue, openRouterKey, repo }: { keyValue: string; openRouterKey?: string | null; repo: string | null }) {
    const link = new URL("/dashboard", window.location.origin);
    link.hash = new URLSearchParams({ key: keyValue }).toString();
    return <div className="actions">
        <CopyButton value={keyValue}>Copy API key</CopyButton>
        {openRouterKey ? <CopyButton value={openRouterKey}>Copy OpenRouter key</CopyButton> :
            <button className="secondary" disabled>Copy OpenRouter key</button>}
        <CopyButton value={link.href}>Copy dashboard link</CopyButton>
        <CopyButton value={agentPrompt(location.origin, repo)}>Copy agent prompt</CopyButton>
    </div>;
}

function useAction() {
    const [action, setAction] = useState<{ busy?: boolean; error?: string; message?: string }>({});
    const inflight = useRef(false);
    async function run(operation: () => Promise<string>) {
        if (inflight.current) return;
        inflight.current = true;
        setAction({ busy: true });
        try {
            setAction({ message: await operation() });
        } catch (error) {
            setAction({ error: errorMessage(error) });
        } finally {
            inflight.current = false;
        }
    }
    return { ...action, run };
}

function AnnouncementEditor({ request, active, preview, refresh }: {
    request: Api; active?: Announcement | null; preview: (message: string) => void; refresh: () => void;
}) {
    const [draft, setDraft] = useState("");
    const message = draft.trim();
    const action = useAction();

    return <section className="panel announcement-editor" aria-labelledby="announcement-editor-title">
        <h2 id="announcement-editor-title">Announcements</h2>
        {active ? <div className="announcement-active">
            <strong>Live announcement</strong>
            <p className="announcement-message">{active.message}</p>
        </div> : active === null && <p className="muted">No announcement is live.</p>}
        <label>Announcement message
            <textarea rows={3} maxLength={2000} value={draft} onChange={(event) => setDraft(event.target.value)} />
        </label>
        <div className="actions">
            <button className="secondary" aria-haspopup="dialog" onClick={() => preview(message || announcementExample)}>Preview</button>
            <button disabled={action.busy || !message} onClick={() => void action.run(async () => {
                await request(announcementPath, { method: "POST", body: JSON.stringify({ message }) });
                refresh();
                return "Announcement published.";
            })}>Publish to site</button>
            {active && <button className="secondary" disabled={action.busy} onClick={() => void action.run(async () => {
                await request(announcementPath, { method: "DELETE" });
                refresh();
                return "Announcement removed.";
            })}>Remove announcement</button>}
        </div>
        <Notice error={action.error} />
        {action.message && <p role="status">{action.message}</p>}
    </section>;
}

function Admin({ request, visit, activeAnnouncement, previewAnnouncement, refreshAnnouncement }: {
    request: Api; visit: Visit; activeAnnouncement?: Announcement | null;
    previewAnnouncement: (message: string) => void; refreshAnnouncement: () => void;
}) {
    const resource = useResource<{ items: Team[] }>(request, "/v1/teams", 30_000);
    const [name, setName] = useState("");
    const [openRouterKey, setOpenRouterKey] = useState("");
    const action = useAction();
    function create(event: FormEvent) {
        event.preventDefault();
        void action.run(async () => {
            const team = await request<Team>("/v1/teams", {
                method: "POST", body: JSON.stringify({ name, openrouter_api_key: openRouterKey.trim() }),
            });
            visit(teamHref(team.id));
            return "Team created.";
        });
    }
    return <>
        <div className="page-intro"><h1>Teams</h1><p>Register teams and manage their dashboard access.</p></div>
        <section className="panel">
            <form className="row-form" onSubmit={create}>
                <label>Team name<input required maxLength={100} value={name} onChange={(event) => setName(event.target.value)} /></label>
                <label>OpenRouter API key<input type="password" required autoComplete="off" spellCheck={false}
                    value={openRouterKey} onChange={(event) => setOpenRouterKey(event.target.value)} /></label>
                <button disabled={action.busy || !name.trim() || !openRouterKey.trim()}>Create team</button>
            </form>
            <Notice error={action.error} />
        </section>
        <AnnouncementEditor request={request} active={activeAnnouncement}
            preview={previewAnnouncement} refresh={refreshAnnouncement} />
        <section className="panel">
            <div className="section-head"><h2>Team roster</h2><button className="secondary" onClick={resource.refresh}>Refresh</button></div>
            <Notice error={resource.error} />
            {!resource.data && !resource.error && <p role="status">Loading teams…</p>}
            {resource.data?.items.length === 0 && <p>No teams registered yet.</p>}
            {resource.data?.items.map((team) => <div className="roster-row" key={team.id}>
                <strong>{team.name}</strong>
                <span className="muted">{team.archived_at ? "Archived" : "Active"}</span>
                <div className="actions">
                    {team.github_repo_url && <a href={team.github_repo_url} target="_blank" rel="noopener noreferrer">GitHub repo</a>}
                    <Link href={teamHref(team.id)} visit={visit}>Open dashboard</Link>
                </div>
            </div>)}
        </section>
    </>;
}

const deadlineFormat = new Intl.DateTimeFormat("en-US", {
    timeZone: "America/Los_Angeles", month: "short", day: "numeric",
    hour: "numeric", minute: "2-digit", timeZoneName: "short",
});

function SubmissionTiming({ data, received }: { data: Dashboard; received: number }) {
    const [now, setNow] = useState(Date.now);
    useEffect(() => {
        const timer = window.setInterval(() => setNow(Date.now()), 1000);
        return () => window.clearInterval(timer);
    }, []);
    const serverNow = Date.parse(data.server_time) + Math.max(0, now - received);
    const deadline = data.submission_deadline;
    const reduced = data.reduced_cooldown_from;
    const lastMinute = data.last_minute_cooldown_from;
    const closed = !!data.team.archived_at || (!!deadline && serverNow >= Date.parse(deadline));
    let cooldown = reduced && serverNow >= Date.parse(reduced)
        ? data.reduced_cooldown_seconds ?? data.cooldown_seconds : data.cooldown_seconds;
    if (lastMinute && serverNow >= Date.parse(lastMinute)) {
        cooldown = data.last_minute_cooldown_seconds ?? cooldown;
    }
    const interval = cooldown < 60 ? `${cooldown} seconds` : `${cooldown / 60} minutes`;
    const remaining = data.next_submission_at
        ? Math.max(0, Math.ceil((Date.parse(data.next_submission_at) - serverNow) / 1000)) : 0;
    const noTimeLeft = !data.next_submission_at && !!deadline && !!data.latest
        && Date.parse(data.latest.submitted_at) + cooldown * 1000 >= Date.parse(deadline);
    const display = closed ? "Closed" : noTimeLeft ? "Cooling down" : remaining
        ? `${Math.floor(remaining / 60)}:${String(remaining % 60).padStart(2, "0")}` : "Ready";
    return <>
        <div className="metric-value">{display}</div>
        <small>{deadline ? <>Deadline <time dateTime={deadline}>{deadlineFormat.format(Date.parse(deadline))}</time>
            {!closed && <><br />One submission every {interval}</>}</>
            : `One submission every ${interval}`}</small>
    </>;
}

function Workspace({ request, teamId, session, replaceKey, suspendRevocation, visit }: {
    request: Api; teamId: string; session: Session; replaceKey: (key: string) => void; suspendRevocation: (paused: boolean) => void; visit: Visit;
}) {
    const resource = useResource<Dashboard>(request, `${teamPath(teamId)}/dashboard`, 10_000);
    const data = resource.data;
    const [selected, select] = useState<string>();
    const [name, setName] = useState<string>();
    const [openRouterKey, setOpenRouterKey] = useState("");
    const action = useAction();
    function inspect(item: Score) {
        select(item.id);
        requestAnimationFrame(() => document.getElementById("submission-detail")?.scrollIntoView({ block: "start" }));
    }
    if (!data) return <section className="panel">
        <Notice error={resource.error} refresh={resource.refresh} />
        {!resource.error && <p role="status">Loading team dashboard…</p>}
    </section>;
    const { team, latest, history } = data;
    const isAdmin = session.identity.role === "admin";
    const activeKey = isAdmin ? team.api_key : session.key;
    const bestScore = data.best_private_score;
    const best = bestScore == null ? undefined : history.find((item) => item.private_score === bestScore);
    return <>
        <div className="page-intro workspace-intro">
            <div><h1>{team.name}</h1>{team.archived_at && <p>Archived team</p>}
                {team.github_repo_url && <a href={team.github_repo_url} target="_blank" rel="noopener noreferrer">GitHub repo</a>}
            </div>
            {activeKey && <TeamKey key={activeKey} keyValue={activeKey} openRouterKey={team.openrouter_api_key} repo={team.github_repo_url} />}
        </div>
        <Notice error={resource.error} refresh={resource.refresh} />
        <div className="metrics">
            <section className="metric">
                <h2>Latest private score</h2>
                {latest ? <button className="metric-value" onClick={() => inspect(latest)} aria-label="Explore latest private score">
                    {score(latest.private_score)}
                </button> : <div className="metric-value">—</div>}
                <small>{latest ? dateTime(latest.submitted_at) : "Awaiting first submission"}</small>
            </section>
            <section className="metric">
                <h2>Best private score</h2>
                {best ? <button className="metric-value" onClick={() => inspect(best)} aria-label="Explore best private score">
                    {score(bestScore)}
                </button> : <div className="metric-value">—</div>}
                <small>Out of 100 points</small>
            </section>
            <section className="metric cooldown">
                <h2>Next submission</h2>
                <SubmissionTiming data={data} received={resource.updated!} />
            </section>
        </div>
        <p className="secondary-scores">
            Public scores <span>Latest <strong>{score(latest?.public_score)}</strong></span>
            <span>Best <strong>{score(data.best_public_score)}</strong></span>
        </p>
        {!team.archived_at && <OpenRouterUsage request={request} teamId={teamId} />}
        {!team.archived_at && <NodeUsage node={data.node} request={request} teamId={teamId} />}
        <section className="panel">
            <div className="section-head">
                <h2>Submission history</h2>
                <button className="secondary" onClick={resource.refresh}>Refresh</button>
            </div>
            {history.length === 0 ? <p>No submissions yet.{!isAdmin && <> <Link href="/guide" visit={visit}>Read the submission guide</Link>.</>}</p> :
                <div className="table-scroll">
                    <table className="data-table">
                        <thead><tr><th scope="col">Submitted</th><th scope="col">Private score</th>
                            <th scope="col">Public score</th></tr></thead>
                        <tbody>{history.map((item) => <tr key={item.id}>
                            <td><time dateTime={item.submitted_at}>{dateTime(item.submitted_at)}</time></td>
                            <td><button className="text-button" aria-pressed={selected === item.id}
                                onClick={() => inspect(item)}>{score(item.private_score)}</button></td>
                            <td>{score(item.public_score)}</td>
                        </tr>)}</tbody>
                    </table>
                </div>}
        </section>
        {selected && <SubmissionExplorer
            key={selected} request={request} teamId={teamId} id={selected} close={() => select(undefined)}
        />}
        {!team.archived_at && <details className="panel team-settings">
            <summary>Team settings</summary>
            <form className="row-form" onSubmit={(event) => {
                event.preventDefault();
                void action.run(async () => {
                    await request(teamPath(teamId), { method: "PATCH", body: JSON.stringify({ name: name ?? team.name }) });
                    setName(undefined);
                    resource.refresh();
                    return "Team name saved.";
                });
            }}>
                <label>Team name<input required maxLength={100} value={name ?? team.name} onChange={(event) => setName(event.target.value)} /></label>
                <button disabled={action.busy || !(name ?? team.name).trim()}>Save name</button>
            </form>
            {isAdmin && <form className="row-form" onSubmit={(event) => {
                event.preventDefault();
                void action.run(async () => {
                    await request(`${teamPath(teamId)}/openrouter-key`, {
                        method: "PUT", body: JSON.stringify({ openrouter_api_key: openRouterKey.trim() }),
                    });
                    setOpenRouterKey("");
                    resource.refresh();
                    return "OpenRouter key saved.";
                });
            }}>
                <label>OpenRouter API key<input type="password" required autoComplete="off" spellCheck={false}
                    value={openRouterKey} onChange={(event) => setOpenRouterKey(event.target.value)} /></label>
                <button disabled={action.busy || !openRouterKey.trim()}>Save OpenRouter key</button>
            </form>}
            <div className="actions">
                <button className="secondary" disabled={action.busy} onClick={() => {
                    if (!window.confirm("Rotate the shared key? The current key will stop working immediately.")) return;
                    void action.run(async () => {
                        if (!isAdmin) suspendRevocation(true);
                        try {
                            const updated = await request<Team>(`${teamPath(teamId)}/api-key/rotate`, { method: "POST" });
                            if (!isAdmin && updated.api_key) replaceKey(updated.api_key);
                            return "API key rotated.";
                        } finally {
                            if (!isAdmin) suspendRevocation(false);
                            resource.refresh();
                        }
                    });
                }}>Rotate team key</button>
                {isAdmin && <button className="danger" disabled={action.busy} onClick={() => {
                    if (!window.confirm("Archive this team and revoke its shared key? Submission history will be retained.")) return;
                    void action.run(async () => {
                        await request(teamPath(teamId), { method: "DELETE" });
                        resource.refresh();
                        return "Team archived.";
                    });
                }}>Archive team</button>}
            </div>
            <Notice error={action.error} />
            {action.message && <p role="status">{action.message}</p>}
        </details>}
    </>;
}

function TeamScoreHistory({ request, teamId }: { request: Api; teamId: string }) {
    const resource = useResource<Dashboard>(request, `${teamPath(teamId)}/dashboard`, 10_000);
    const series: ScoreSeries[] = resource.data ? [{
        id: teamId,
        name: resource.data.team.name,
        best: resource.data.best_private_score ?? 0,
        points: resource.data.history.map((item) => ({ submitted_at: item.submitted_at, score: item.private_score })),
    }] : [];
    return <>
        <div className="page-intro"><h1>Score history</h1><p>Your private scores over time.</p></div>
        <section className="panel">
            <div className="section-head"><h2>Private scores</h2><button className="secondary" onClick={resource.refresh}>Refresh</button></div>
            <Notice error={resource.error} />
            {!resource.data && !resource.error && <p role="status">Loading score history…</p>}
            {resource.data && <ScoreHistory series={series} />}
        </section>
    </>;
}

function OrganizerResults({ request, compare, visit }: { request: Api; compare: boolean; visit: Visit }) {
    const resource = useResource<{ items: Standing[] }>(
        request, compare ? "/v1/admin/standings?history=true" : "/v1/admin/standings", 30_000,
    );
    const items = resource.data?.items ?? [];
    const series: ScoreSeries[] = items.flatMap((team) =>
        team.best_private_score != null && team.score_history?.length ? [{
            id: team.id,
            name: team.name,
            best: team.best_private_score,
            points: team.score_history,
        }] : [],
    );
    return <>
        <div className="page-intro"><h1>{compare ? "Compare teams" : "Results"}</h1>
            <p>{compare ? "Private scores across active teams." : "Active teams ordered by best private score."}</p></div>
        <Notice error={resource.error} />
        {!resource.data && !resource.error && <p role="status">Loading results…</p>}
        {compare && resource.data && <section className="panel">
            <div className="section-head"><h2>Private scores over time</h2><button className="secondary" onClick={resource.refresh}>Refresh</button></div>
            <ScoreHistory series={series} compare />
        </section>}
        {resource.data && <section className="panel">
            <div className="section-head"><h2>Standings</h2>{!compare && <button className="secondary" onClick={resource.refresh}>Refresh</button>}</div>
            {!items.length ? <p>No active teams.</p> : <div className="table-scroll">
                <table className="data-table">
                    <thead><tr><th scope="col">Team</th><th scope="col">Latest private</th><th scope="col">Best private</th>
                        <th scope="col">Latest public</th><th scope="col">Best public</th></tr></thead>
                    <tbody>{items.map((team) => <tr key={team.id}>
                        <th scope="row"><Link href={teamHref(team.id)} visit={visit}>{team.name}</Link></th>
                        <td>{score(team.latest_private_score)}</td><td>{score(team.best_private_score)}</td>
                        <td>{score(team.latest_public_score)}</td><td>{score(team.best_public_score)}</td>
                    </tr>)}</tbody>
                </table>
            </div>}
        </section>}
    </>;
}

function Guide() {
    const manifest = useResource<Manifest>(publicApi, "/v1/challenge");
    return <>
        <div className="page-intro"><h1>Submit predictions</h1><p>Send JSON to the evaluation API with your team key.</p></div>
        <section className="panel guide">
            <h2>Submission request</h2>
            <pre>{`curl --fail-with-body -X POST "${location.origin}/v1/submissions" \\\n  -H "Authorization: Bearer $TEAM_API_KEY" \\\n  -H "Content-Type: application/json" \\\n  --data-binary @submission.json`}</pre>
            <p>For an official entry, include every student ID from the <a href="/v1/challenge">challenge manifest</a>, including the private set.
                Each student maps capabilities (<code>reasoning</code>, <code>math</code>, <code>IF</code>, <code>agentic</code>) to teacher predictions.</p>
            <pre>{`{
  "student-id": {
    "teacher-c": 1.0,
    "reasoning": {
      "teacher-a": 0.9,
      "teacher-b": {"mean": 12, "variance": 4}
    }
  }
}`}</pre>
            <p>Put a teacher ID directly under the student to use the same probability for all four capabilities.
                A capability-specific forecast overrides that default. Use a number from 0 to 1 for a teacher-wide
                guess. Token estimates go under a capability and use a mean in millions of tokens and optional variance in millions squared.</p>
            <p>Use only the teacher IDs allowed for that student. Omitted cells default to zero.
                An all-zero submission scores 50 on each challenge split.</p>
            <p>Add <code>?dry_run=true</code> and include at least one public student. The preview scores the public students
                you included without using a submission slot. Compare previews using the same students.
                Official entries return both overall scores.</p>
            <Notice error={manifest.error} refresh={manifest.refresh} />
            {manifest.data && <p>
                Each accepted entry starts a {manifest.data.cooldown_seconds / 60}-minute cooldown.
                {manifest.data.reduced_cooldown_from && manifest.data.reduced_cooldown_seconds &&
                    <> The cooldown drops to {manifest.data.reduced_cooldown_seconds / 60} minutes at{" "}
                        <time dateTime={manifest.data.reduced_cooldown_from}>
                            {deadlineFormat.format(Date.parse(manifest.data.reduced_cooldown_from))}
                        </time>.</>}
                {manifest.data.last_minute_cooldown_from && manifest.data.last_minute_cooldown_seconds &&
                    <> The cooldown drops to {manifest.data.last_minute_cooldown_seconds} seconds at{" "}
                        <time dateTime={manifest.data.last_minute_cooldown_from}>
                            {deadlineFormat.format(Date.parse(manifest.data.last_minute_cooldown_from))}
                        </time>.</>}
                {manifest.data.submission_deadline && <> Submit by{" "}
                    <time dateTime={manifest.data.submission_deadline}>
                        {deadlineFormat.format(Date.parse(manifest.data.submission_deadline))}
                    </time>.</>}
            </p>}
        </section>
    </>;
}

function consumeInvite(): string | null {
    const url = new URL(location.href);
    const fragments = new URLSearchParams(url.hash.slice(1));
    if (!fragments.has("key")) return null;
    url.hash = "";
    history.replaceState(null, "", url);
    return fragments.getAll("key").length === 1 ? fragments.get("key") : null;
}

export function App() {
    const [url, setUrl] = useState(() => new URL(location.href));
    const [session, setSession] = useState<Session | null>(null);
    const [login, setLogin] = useState<{ busy?: boolean; error?: string }>({});
    const sequence = useRef(0);
    const rotatingSession = useRef<number | null>(null);
    const pending = useRef<AbortController | null>(null);
    const [invite] = useState(consumeInvite);
    const [playingAnnouncement, setPlayingAnnouncement] = useState<{ id?: string; message: string } | null>(null);
    const [seenAnnouncement, setSeenAnnouncement] = useState(() => {
        try {
            return localStorage.getItem(dismissedAnnouncementKey);
        } catch {
            return null;
        }
    });
    const announcements = useResource<{ announcement: Announcement | null }>(publicApi, announcementPath, 10_000);
    const activeAnnouncement = announcements.data?.announcement;

    useEffect(() => {
        if (!playingAnnouncement && activeAnnouncement && activeAnnouncement.id !== seenAnnouncement) {
            setPlayingAnnouncement(activeAnnouncement);
        }
    }, [playingAnnouncement, activeAnnouncement, seenAnnouncement]);

    const finishAnnouncement = useCallback(() => {
        const id = playingAnnouncement?.id;
        if (id) {
            setSeenAnnouncement(id);
            try {
                localStorage.setItem(dismissedAnnouncementKey, id);
            } catch {
                // The announcement has still been seen in this tab.
            }
        }
        setPlayingAnnouncement(null);
    }, [playingAnnouncement]);

    function clearAnnouncementPreview() {
        setPlayingAnnouncement((current) => current?.id ? current : null);
    }

    function signIn(key: string, restoring = false) {
        clearAnnouncementPreview();
        pending.current?.abort();
        const controller = new AbortController();
        pending.current = controller;
        const id = ++sequence.current;
        if (!restoring) rememberOrganizer(null);
        setSession(null);
        setLogin({ busy: true });
        void api(key)<Identity>("/v1/me", { signal: controller.signal }).then((identity) => {
            if (controller.signal.aborted) return;
            rememberOrganizer(identity.role === "admin" ? key : null);
            setSession({ key, identity, id });
            setLogin({});
        }).catch((error: unknown) => {
            if (controller.signal.aborted) return;
            if (error instanceof ApiError && (error.status === 401 || error.status === 403)) rememberOrganizer(null);
            setLogin({ error: errorMessage(error) });
        });
    }

    useEffect(() => {
        const pop = () => {
            clearAnnouncementPreview();
            setUrl(new URL(location.href));
            const incoming = consumeInvite();
            if (incoming) signIn(incoming);
        };
        window.addEventListener("popstate", pop);
        const key = invite || savedOrganizerKey();
        if (key) signIn(key, !invite);
        return () => {
            pending.current?.abort();
            window.removeEventListener("popstate", pop);
        };
    }, [invite]);

    const request = useMemo(() => session ? api(session.key, () => {
        if (sequence.current !== session.id || rotatingSession.current === session.id) return;
        ++sequence.current;
        clearAnnouncementPreview();
        rememberOrganizer(null);
        setSession(null);
        setLogin({ error: "This key is no longer active. Sign in with a current key." });
    }) : publicApi, [session]);

    function visit(href: string, scroll = true) {
        if (session && sequence.current !== session.id) return;
        navigate(href, scroll);
    }

    function navigate(href: string, scroll = true) {
        clearAnnouncementPreview();
        history.pushState(null, "", href);
        setUrl(new URL(location.href));
        if (scroll) window.scrollTo(0, 0);
    }

    const pathname = url.pathname === "/" ? "/dashboard" : url.pathname;
    const admin = session?.identity.role === "admin";
    const requestedTeam = url.searchParams.get("team");
    const teamId = session?.identity.team_id ?? (requestedTeam && uuid.test(requestedTeam) ? requestedTeam : null);
    const routes = [
        ...(admin ? [["/admin", "Teams"], ["/compare", "Compare teams"], ["/judging", "Judging"]] : []),
        ...(!admin || teamId ? [[admin && teamId ? teamHref(teamId) : "/dashboard", "Dashboard"]] : []),
        ["/results", admin ? "Results" : "Score history"],
        ...(!admin ? [["/guide", "API guide"]] : []),
    ];
    const publicPage = pathname === "/guide";
    let view: ReactNode;
    if (pathname === "/guide") view = <Guide />;
    else if (!session) view = <Login signIn={signIn} busy={!!login.busy} error={login.error} organizer={["/admin", "/compare", "/judging"].includes(pathname)} />;
    else if (admin && (pathname === "/admin" || (pathname === "/dashboard" && !teamId))) {
        view = <Admin request={request} visit={visit} activeAnnouncement={activeAnnouncement}
            previewAnnouncement={(message) => setPlayingAnnouncement({ message })} refreshAnnouncement={announcements.refresh} />;
    } else if (admin && pathname === "/judging") {
        view = <Suspense fallback={<p role="status">Loading judging…</p>}>
            <Judging key={session.id} request={request} url={url} visit={visit} />
        </Suspense>;
    } else if (admin && (pathname === "/compare" || pathname === "/results")) {
        view = <OrganizerResults key={`${session.id}:${pathname}`} request={request} compare={pathname === "/compare"} visit={visit} />;
    } else if (pathname === "/results" && teamId) {
        view = <TeamScoreHistory key={session.id} request={request} teamId={teamId} />;
    } else if (pathname === "/dashboard" && teamId) {
        view = <Workspace key={`${session.id}:${teamId}`} request={request} session={session} teamId={teamId} visit={visit}
            suspendRevocation={(paused) => {
                if (paused) rotatingSession.current = session.id;
                else if (rotatingSession.current === session.id) rotatingSession.current = null;
            }}
            replaceKey={(key) => {
                if (sequence.current !== session.id) return;
                const id = ++sequence.current;
                setSession({ ...session, key, id });
            }} />;
    } else {
        view = <section className="panel"><p>Organizer access is required.</p><Link href="/dashboard" visit={visit}>Back to dashboard</Link></section>;
    }
    return <>
        <a className="skip" href="#main">Skip to content</a>
        {(session || publicPage) && <header className={admin ? "site-header organizer-header" : "site-header"}>
            <div className="wrap header-inner">
                <div className="header-brand">
                    <Link href={admin ? "/admin" : "/dashboard"} visit={visit}>
                        <span className="brand"><span className="mark" aria-hidden="true">↳</span>Model Genealogy Hackathon</span>
                    </Link>
                    {admin && <span className="organizer-label">Organizer</span>}
                </div>
                {session && <nav aria-label="Main navigation">
                    {routes.map(([href, label]) => <Link key={href} href={href} visit={visit}
                        current={href.split("?")[0] === pathname || (admin && pathname === "/dashboard" && !teamId && href === "/admin")}>{label}</Link>)}
                    <button className="text-button" onClick={() => {
                        pending.current?.abort();
                        ++sequence.current;
                        rememberOrganizer(null);
                        setSession(null);
                        setLogin({});
                        navigate("/dashboard");
                    }}>Sign out</button>
                </nav>}
            </div>
        </header>}
        <main id="main" className="wrap" tabIndex={-1}>{view}</main>
        {playingAnnouncement && <AnnouncementDialog message={playingAnnouncement.message} finish={finishAnnouncement} />}
    </>;
}
