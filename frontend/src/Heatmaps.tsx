import { type RefObject, useRef, useState } from "react";
import {
    type Api, type Cell, type Detail, type StudentDetail,
    capabilities, capabilityNames, score, useResource,
} from "./api";

const number = new Intl.NumberFormat(undefined, { maximumSignificantDigits: 4 });
const label = (value: number) => number.format(value);
const probabilityColor = (p: number) => `hsl(220 64% ${96 - 61 * p}%)`;
const amountColor = (p: number) => `hsl(155 45% ${95 - 65 * p}%)`;

function HeatCell({ forecast, truth, scale }: { forecast: Cell; truth?: number; scale: number }) {
    const isProbability = typeof forecast === "number";
    const isReference = truth !== undefined;
    if (isProbability) {
        const value = isReference ? Number(truth > 0) : forecast;
        return <span className="heat-cell" style={{
            backgroundColor: probabilityColor(value), color: value > 0.59 ? "white" : undefined,
        }} title={isReference ? `Reference: ${truth}M tokens` : `P(distilled) = ${value}`}>
            {label(value)}
            {isReference && <span className="sr-only">, {label(truth)} million tokens</span>}
        </span>;
    }
    const value = isReference ? truth : forecast.mean;
    const strength = Math.min(1, Math.log1p(value) / Math.log1p(scale));
    const sigma = Math.sqrt(forecast.variance ?? 0);
    const borderRadius = isReference ? 2 : 2 + 15 * (sigma / (sigma + scale));
    const title = isReference ? `Reference: ${truth}M tokens`
        : `Mean: ${forecast.mean}M tokens.` + (forecast.variance === undefined ? "" : ` Variance: ${forecast.variance} M².`);
    return <span className="heat-cell" style={{
        backgroundColor: amountColor(strength), borderRadius, color: strength > 0.56 ? "white" : undefined,
    }} title={title}>
        {label(value)}M
        {!isReference && forecast.variance !== undefined && <span className="sr-only">, variance {forecast.variance} million tokens squared</span>}
    </span>;
}

function Heatmap({ student, reference, scale, scrollRef, syncWith }: {
    student: StudentDetail; reference?: boolean; scale: number;
    scrollRef: RefObject<HTMLDivElement | null>; syncWith: RefObject<HTMLDivElement | null>;
}) {
    const heading = reference ? "Reference" : "Prediction";
    return <figure>
        <figcaption>{heading}</figcaption>
        <div className="heatmap-scroll" tabIndex={0} aria-label={`${heading} heatmap, scrollable`}
            ref={scrollRef}
            onScroll={(event) => {
                const offset = event.currentTarget.scrollLeft;
                if (syncWith.current && syncWith.current.scrollLeft !== offset) syncWith.current.scrollLeft = offset;
            }}>
            <table className="heatmap" aria-label={`${heading} heatmap`}>
                <thead>
                    <tr><th scope="col">Capability</th>
                        {student.teachers.map((id) => <th scope="col" key={id}>{id}</th>)}
                    </tr>
                </thead>
                <tbody>{capabilities.map((capability) =>
                    <tr key={capability}>
                        <th scope="row">{capabilityNames[capability]}</th>
                        {student.teachers.map((id) =>
                            <td key={id}><HeatCell
                                forecast={student.predictions[capability][id]}
                                truth={reference ? student.reference[capability][id] : undefined}
                                scale={scale}
                            /></td>,
                        )}
                    </tr>,
                )}</tbody>
            </table>
        </div>
    </figure>;
}

export function SubmissionExplorer({ request, teamId, id, close }:
    { request: Api; teamId: string; id: string; close: () => void }) {
    const state = useResource<Detail>(request, `/v1/teams/${teamId}/submissions/${id}`);
    const [selected, select] = useState<string>();
    const predictionScroll = useRef<HTMLDivElement>(null);
    const referenceScroll = useRef<HTMLDivElement>(null);
    const student = state.data?.students.find(({ id }) => id === selected) ?? state.data?.students[0];
    let scale = 1;
    if (student) {
        for (const capability of capabilities) {
            for (const teacher of student.teachers) {
                const forecast = student.predictions[capability][teacher];
                if (typeof forecast !== "number") {
                    scale = Math.max(scale, forecast.mean, student.reference[capability][teacher]);
                }
            }
        }
    }
    return <section className="panel explorer" id="submission-detail" aria-label="Submission details">
        <div className="section-head">
            <div><h2>Submission details</h2>
                {state.data && <p className="muted">Public score {score(state.data.public_score)} / 100</p>}
            </div>
            <button className="secondary" onClick={close}>Close details</button>
        </div>
        {state.error && <p role="alert">{state.error} <button className="secondary" onClick={state.refresh}>Retry</button></p>}
        {!state.data && !state.error && <p role="status">Loading submission…</p>}
        {student && state.data && <>
            <div className="explorer-body">
                <aside aria-label="Public student models">
                    <h3>Public students <span>{state.data.students.length}</span></h3>
                    <ul className="student-list">
                        {state.data.students.map((model) => <li key={model.id}>
                            <button type="button" aria-pressed={model.id === student.id} onClick={() => select(model.id)}>
                                {model.id}
                            </button>
                        </li>)}
                    </ul>
                </aside>
                <div className="matrices">
                    <h3>{student.id}</h3>
                    <div className="heatmaps">
                        <Heatmap key={`prediction-${student.id}`} student={student} scale={scale}
                            scrollRef={predictionScroll} syncWith={referenceScroll} />
                        <Heatmap key={`reference-${student.id}`} student={student} reference scale={scale}
                            scrollRef={referenceScroll} syncWith={predictionScroll} />
                    </div>
                    <div className="legends" aria-label="Heatmap legend">
                        <div><span className="gradient probability" /> Probability · 0 to 1</div>
                        <div><span className="gradient amount" /> Amount · 0 to {label(scale)}M (log color)</div>
                        <div><span className="rounding"><i /><i /></span> Rounder corners indicate higher reported variance</div>
                    </div>
                    <p className="muted help-text">Reference cells use the corresponding prediction’s scale. Hover a cell for its exact value.</p>
                </div>
            </div>
        </>}
    </section>;
}
