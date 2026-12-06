import type { InlineCode, PhrasingContent, Root, Text } from "mdast";
import { type MouseEvent, lazy, Suspense, useEffect, useRef, useState } from "react";
import Markdown from "react-markdown";
import rehypeRaw from "rehype-raw";
import rehypeSanitize from "rehype-sanitize";
import remarkGfm from "remark-gfm";
import { visit as visitTree } from "unist-util-visit";
import { type Api, type Score, type Standing, dateTime, score, useResource } from "./api";
import { SubmissionExplorer } from "./Heatmaps";
import { ScoreHistory } from "./ScoreHistory";

type Visit = (href: string, scroll?: boolean) => void;
type History = { github_repo_url: string | null; submissions: Score[] };
type Writeup = { url: string; commit: string; markdown: string };
type Paper = { url: string; commit: string; path: string };
type Writeups = { writeup: Writeup | null; isolation_writeup: Writeup | null; isolation_unavailable?: boolean; paper?: Paper };
const PdfViewer = lazy(() => import("./PdfViewer"));

const judgingHref = (team: string, submission?: string) =>
    `/judging?${new URLSearchParams(submission ? { team, submission } : { team })}`;

function follow(event: MouseEvent<HTMLAnchorElement>, href: string, visit: Visit) {
    if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    visit(href, !window.matchMedia("(min-width: 945px)").matches);
}

function writeupReferences(teamId: string, entries: Score[], paper?: Paper) {
    const ids = new Set(entries.map(({ id }) => id));
    const pattern = /\bsubmission\s+#?([1-9]\d*)\b|\b([\da-f]{8}-(?:[\da-f]{4}-){3}[\da-f]{12})\b|([\w./-]+\.pdf)\b/gi;
    return () => (tree: Root) => {
        visitTree(tree, ["text", "inlineCode"], (node, index, parent) => {
            if (index === undefined || !parent || parent.type === "link" || parent.type === "linkReference") return;
            if (node.type !== "text" && node.type !== "inlineCode") return;
            const part = (value: string): Text | InlineCode =>
                node.type === "inlineCode" ? { type: "inlineCode", value } : { type: "text", value };
            const linked: PhrasingContent[] = [];
            let offset = 0;
            for (const match of node.value.matchAll(pattern)) {
                const id = match[1] ? entries[Number(match[1]) - 1]?.id : match[2]?.toLowerCase();
                const url = paper && match[3]?.replace(/^\.\//, "") === paper.path ? paper.url
                    : id && ids.has(id) ? judgingHref(teamId, id) : undefined;
                if (!url) continue;
                if (match.index > offset) linked.push(part(node.value.slice(offset, match.index)));
                linked.push({ type: "link", url, children: [part(match[0])] });
                offset = match.index + match[0].length;
            }
            if (!linked.length) return;
            if (offset < node.value.length) linked.push(part(node.value.slice(offset)));
            (parent.children as PhrasingContent[]).splice(index, 1, ...linked);
            return index + linked.length;
        });
    };
}

function linkedSubmission(href: string, entries: Score[]) {
    const link = parseUrl(href, location.origin);
    if (link?.origin !== location.origin) return undefined;
    const id = link.searchParams.get("submission") ?? link.pathname.match(/\/submissions\/([\da-f-]+)\/?$/i)?.[1];
    return entries.find((entry) => entry.id === id)?.id;
}

function parseUrl(path: string, base: string): URL | undefined {
    try {
        return new URL(path, base);
    } catch {
        return undefined;
    }
}

function assetSource(path: string, writeupUrl: string): string | undefined {
    const target = parseUrl(path, writeupUrl);
    if (target?.protocol !== "https:") return undefined;
    const blob = target.hostname === "github.com" && target.pathname.match(/^\/([^/]+\/[^/]+)\/blob\/(.+)$/);
    return blob ? `https://raw.githubusercontent.com/${blob[1]}/${blob[2]}` : target.href;
}

function WriteupArticle({ writeup, entries, team, visit, paper, openPaper }: {
    writeup: Writeup; entries: Score[]; team: string; visit: Visit; paper?: Paper; openPaper: () => void;
}) {
    return <article className="judging-markdown">
        <Markdown remarkPlugins={[remarkGfm, writeupReferences(team, entries, paper)]}
            rehypePlugins={[rehypeRaw, rehypeSanitize]}
            components={{
                a({ href, children }) {
                    if (!href) return <>{children}</>;
                    const id = linkedSubmission(href, entries);
                    if (id) {
                        const target = judgingHref(team, id);
                        return <a href={target} onClick={(event) => follow(event, target, visit)}>{children}</a>;
                    }
                    const target = parseUrl(href, writeup.url);
                    if (!target || !["http:", "https:", "mailto:"].includes(target.protocol)) return <>{children}</>;
                    if (target.href === paper?.url) {
                        return <a href={target.href} onClick={(event) => follow(event, target.href, openPaper)}>{children}</a>;
                    }
                    return <a href={target.href} target="_blank" rel="noopener noreferrer">{children}</a>;
                },
                img({ src, alt, title, width, height }) {
                    const source = src && assetSource(src, writeup.url);
                    return source
                        ? <img src={source} alt={alt ?? ""} title={title} width={width} height={height}
                            loading="lazy" decoding="async" referrerPolicy="no-referrer" />
                        : <>{alt}</>;
                },
            }}>{writeup.markdown}</Markdown>
    </article>;
}

function ResourceError({ error, refresh }: { error: string; refresh: () => void }) {
    return <p className="notice" role="alert">{error} <button className="secondary" onClick={refresh}>Retry</button></p>;
}

function TeamJudging({ request, team, requestedSubmission, visit }: {
    request: Api; team: Standing; requestedSubmission: string | null; visit: Visit;
}) {
    const path = `/v1/admin/judging/${team.id}`;
    const history = useResource<History>(request, `${path}/history`, 15_000);
    const writeup = useResource<Writeups>(request, `${path}/writeup`);
    const [view, setView] = useState<"main" | "isolation" | "paper">("main");
    const viewer = useRef<HTMLDivElement>(null);
    const writeupPanel = useRef<HTMLElement>(null);
    const entries = history.data?.submissions ?? [];
    const selectedIndex = entries.findIndex(({ id }) => id === requestedSubmission);
    const selected = entries[selectedIndex];
    const main = writeup.data?.writeup;
    const isolation = writeup.data?.isolation_writeup;
    const paper = writeup.data?.paper;
    const paperSource = paper && assetSource(paper.url, paper.url);
    const viewingPaper = !!paperSource && (view === "paper" || (!main && !isolation));
    const viewingIsolation = !viewingPaper && !!isolation && (view === "isolation" || !main);
    const writeupData = viewingIsolation ? isolation : main;
    const source = viewingPaper ? paper : writeupData;
    useEffect(() => {
        const panel = viewer.current;
        if (selected && panel && panel.getBoundingClientRect().top > window.innerHeight - 130) {
            panel.scrollIntoView({ block: "start" });
        }
    }, [selected?.id]);

    function openPaper() {
        setView("paper");
        writeupPanel.current?.scrollIntoView({ block: "start" });
    }

    return <>
        <section className="panel judging-scores" aria-labelledby="judging-scores-title">
            <h2 id="judging-scores-title">Score history</h2>
            {history.error && <ResourceError error={history.error} refresh={history.refresh} />}
            {!history.data && !history.error && <p role="status">Loading submissions…</p>}
            {history.data && requestedSubmission && !selected && <p role="status">Submission not found for this team.</p>}
            {history.data && !entries.length && <p>No official submissions.</p>}
            {entries.length > 0 && <div className="judging-history-content">
                <div>
                    <ScoreHistory series={[{ id: team.id, name: team.name, best: team.best_private_score ?? 0,
                        points: entries.map((entry) => ({ submitted_at: entry.submitted_at, score: entry.private_score })),
                    }]} />
                </div>
                <div className="table-scroll judging-submissions">
                    <table className="data-table">
                        <thead><tr><th scope="col">Submission</th><th scope="col">Private</th><th scope="col">Public</th></tr></thead>
                        <tbody>{entries.map((entry, index) => {
                            const href = judgingHref(team.id, entry.id);
                            return <tr key={entry.id}>
                                <th scope="row"><a href={href} aria-current={entry.id === selected?.id ? "true" : undefined}
                                    onClick={(event) => follow(event, href, visit)}>Submission #{index + 1}</a>
                                    <small><time dateTime={entry.submitted_at}>{dateTime(entry.submitted_at)}</time></small>
                                </th>
                                <td>{score(entry.private_score)}</td><td>{score(entry.public_score)}</td>
                            </tr>;
                        }).reverse()}</tbody>
                    </table>
                </div>
            </div>}
        </section>
        <div className={selected ? "judging-grid with-submission" : "judging-grid"}>
            <section className="panel judging-writeup" ref={writeupPanel} aria-labelledby="judging-writeup-title">
                <div className="section-head">
                    <h2 id="judging-writeup-title">Write-up</h2>
                    {source && <a href={source.url} target="_blank" rel="noopener noreferrer"
                        title={source.commit}>GitHub · {source.commit.slice(0, 7)}</a>}
                    <button className="secondary" onClick={writeup.refresh}>Refresh write-up</button>
                </div>
                {((main && isolation) || paperSource) && <div className="actions judging-track" role="group" aria-label="Write-up view">
                    {main && <button className="secondary" aria-pressed={!viewingIsolation && !viewingPaper}
                        onClick={() => setView("main")}>Main track</button>}
                    {isolation && <button className="secondary" aria-pressed={viewingIsolation}
                        onClick={() => setView("isolation")}>Isolation track</button>}
                    {paperSource && <button className="secondary" aria-pressed={viewingPaper}
                        onClick={openPaper}>Paper PDF</button>}
                </div>}
                {isolation && !main && !paperSource && <p className="muted">Isolation track</p>}
                {writeup.error && <ResourceError error={writeup.error} refresh={writeup.refresh} />}
                {writeup.data?.isolation_unavailable && <p className="muted" role="status">Couldn’t check for an isolation write-up.</p>}
                {!writeup.data && !writeup.error && <p role="status">Loading write-up…</p>}
                {writeup.data && !source && <p>{history.data && !history.data.github_repo_url
                    ? "No GitHub repository linked." : "No write-up published."}</p>}
                {viewingPaper && paperSource ? <Suspense fallback={<p role="status">Loading PDF…</p>}>
                    <PdfViewer key={paperSource} url={paperSource} />
                </Suspense> : writeupData && <WriteupArticle writeup={writeupData} entries={entries}
                    team={team.id} visit={visit} paper={paper} openPaper={openPaper} />}
            </section>
            {selected && <div className="judging-side" ref={viewer}>
                <SubmissionExplorer key={selected.id} request={request} teamId={team.id} id={selected.id}
                    title={`Submission #${selectedIndex + 1}`} organizer
                    close={() => visit(judgingHref(team.id), false)} />
            </div>}
        </div>
    </>;
}

export function Judging({ request, url, visit }: { request: Api; url: URL; visit: Visit }) {
    const standings = useResource<{ items: Standing[] }>(request, "/v1/admin/standings", 30_000);
    const items = standings.data?.items ?? [];
    const requestedTeam = url.searchParams.get("team");
    const team = requestedTeam ? items.find(({ id }) => id === requestedTeam) : items[0];

    return <>
        <div className="page-intro judging-intro">
            <h1>Judging</h1>
            {items.length > 0 && <label>Team<select value={team?.id ?? ""} onChange={(event) => visit(judgingHref(event.target.value))}>
                {!team && <option value="">Choose a team</option>}
                {items.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}
            </select></label>}
        </div>
        {standings.error && <ResourceError error={standings.error} refresh={standings.refresh} />}
        {!standings.data && !standings.error && <p role="status">Loading teams…</p>}
        {standings.data && !items.length && <p>No active teams.</p>}
        {standings.data && requestedTeam && !team && <p role="status">Team not found.</p>}
        {team && <TeamJudging key={team.id} request={request} team={team} visit={visit}
            requestedSubmission={url.searchParams.get("submission")} />}
    </>;
}
