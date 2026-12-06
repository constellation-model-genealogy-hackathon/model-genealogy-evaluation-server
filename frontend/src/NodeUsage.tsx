import { type CSSProperties, type MouseEvent, useEffect, useRef, useState } from "react";
import { dateTime, type Api, type NodeMemory, type TeamNode, useResource } from "./api";
import { CopyButton } from "./CopyButton";

const statuses = { online: "Online", waiting: "Waiting for first report", stale: "Stale" };
const units = new Intl.NumberFormat("en-US", { maximumFractionDigits: 1 });

function size(bytes: number): string {
    const gib = bytes / 1024 ** 3;
    return gib >= 1024 ? `${units.format(gib / 1024)} TiB` : `${units.format(gib)} GiB`;
}

function capacity(memory: NodeMemory): string {
    return `${size(memory.used_bytes)} / ${size(memory.total_bytes)}`;
}

function UsageMeter({ label, value, max, detail }: {
    label: string; value: number | null; max: number; detail: string;
}) {
    return <div className="node-usage-meter">
        <strong>{label}</strong>
        <span>{detail}</span>
        {value === null ? <span className="node-usage-track" aria-hidden="true" /> :
            <meter aria-label={label} aria-valuetext={detail} min={0} max={max} value={value}
                style={{ "--usage-fill": `hsl(${120 * (1 - Math.min(1, value / max))} 58% 37%)` } as CSSProperties} />}
    </div>;
}

function clickedBackdrop(event: MouseEvent<HTMLDialogElement>): boolean {
    if (event.target !== event.currentTarget) return false;
    const { left, right, top, bottom } = event.currentTarget.getBoundingClientRect();
    return event.clientX < left || event.clientX > right || event.clientY < top || event.clientY > bottom;
}

function NodeAccessDialog({ request, teamId, close }: { request: Api; teamId: string; close: () => void }) {
    const dialog = useRef<HTMLDialogElement>(null);
    const pointerStartedOnBackdrop = useRef(false);
    const { data, error } = useResource<{ command: string; password: string }>(
        request, `/v1/teams/${teamId}/node-access`,
    );
    useEffect(() => { dialog.current?.showModal(); }, []);
    return <dialog ref={dialog} className="node-access-dialog" aria-labelledby="node-access-title" onClose={close}
        onPointerDown={(event) => { pointerStartedOnBackdrop.current = clickedBackdrop(event); }}
        onClick={(event) => {
            if (pointerStartedOnBackdrop.current && clickedBackdrop(event)) event.currentTarget.close();
        }}>
        <form className="section-head" method="dialog">
            <h2 id="node-access-title">SSH access</h2>
            <button className="node-access-close" aria-label="Close SSH access" autoFocus><span aria-hidden="true">×</span></button>
        </form>
        {error ? <p role="alert">{error}</p> : data ? <>
            <p>Run the SSH command in a terminal, then paste the password at the prompt.</p>
            <pre>{data.command}</pre>
            <div className="actions">
                <CopyButton value={data.command}>Copy SSH command</CopyButton>
                <CopyButton value={data.password}>Copy password</CopyButton>
            </div>
        </> : <p role="status">Loading SSH details…</p>}
    </dialog>;
}

export function NodeUsage({ node, request, teamId }: { node: TeamNode | null; request: Api; teamId: string }) {
    const [showAccess, setShowAccess] = useState(false);
    const metrics = node?.metrics;
    return <section className="panel node-usage" aria-labelledby="node-usage-title">
        <div className="section-head">
            <div><h2 id="node-usage-title">Node resources</h2>
                {node && <small>{node.name} · {statuses[node.status]}
                    {node.last_seen_at && <> · Last report <time dateTime={node.last_seen_at}>{dateTime(node.last_seen_at)}</time></>}
                </small>}
            </div>
            {node && <button className="secondary" aria-haspopup="dialog" onClick={() => setShowAccess(true)}>SSH access</button>}
        </div>
        {node && showAccess && <NodeAccessDialog request={request} teamId={teamId} close={() => setShowAccess(false)} />}
        {!node && <p>No node assigned.</p>}
        {metrics && <>
            <div className="node-usage-meters">
                {metrics.cpu_percent == null ? <p>CPU usage unavailable.</p> :
                    <UsageMeter label="CPU" value={metrics.cpu_percent} max={100} detail={`${metrics.cpu_percent}%`} />}
                <UsageMeter label="RAM" value={metrics.memory.used_bytes} max={metrics.memory.total_bytes} detail={capacity(metrics.memory)} />
                {metrics.storage.map((disk) => <UsageMeter key={disk.label} label={disk.label} value={disk.used_bytes}
                    max={disk.total_bytes} detail={capacity(disk)} />)}
            </div>
            {metrics.gpus?.length ? <div className="node-gpu-grid" role="group" aria-label="GPU usage">
                {metrics.gpus.map((gpu) => <section key={gpu.index} className="node-gpu-card" aria-label={`GPU ${gpu.index}`}>
                    <header>
                        <h3>GPU {gpu.index}</h3>
                        <small>{gpu.temperature_c === null ? "—" : `${gpu.temperature_c} °C`}</small>
                    </header>
                    <UsageMeter label="Utilization" value={gpu.utilization_percent} max={100}
                        detail={gpu.utilization_percent === null ? "Unavailable" : `${gpu.utilization_percent}%`} />
                    <UsageMeter label="VRAM" value={gpu.memory?.used_bytes ?? null} max={gpu.memory?.total_bytes ?? 1}
                        detail={gpu.memory ? capacity(gpu.memory) : "Unavailable"} />
                </section>)}
            </div> : <p>{metrics.gpus === null ? "GPU metrics unavailable." : "No GPUs detected."}</p>}
        </>}
    </section>;
}
