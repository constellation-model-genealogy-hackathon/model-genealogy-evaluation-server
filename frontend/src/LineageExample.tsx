import { useState } from "react";

const teachers = ["Cedar", "Flint", "Vale"] as const;
type Teacher = (typeof teachers)[number];

const lineages: { label: string; teachers: Teacher[] }[] = [
    { label: "Reasoning", teachers: ["Cedar", "Flint"] },
    { label: "Math", teachers: ["Flint"] },
    { label: "Instruction following", teachers: ["Cedar", "Vale"] },
    { label: "Agentic", teachers: ["Vale"] },
];

export function LineageExample() {
    const [selected, select] = useState(0);
    const lineage = lineages[selected];
    return <section className="panel lineage" aria-labelledby="lineage-title">
        <div className="lineage-intro">
            <h2 id="lineage-title">Explore a model lineage</h2>
            <p>In this fictional example, one student learns from different teachers. Choose a capability to follow its lineage.</p>
            <div className="lineage-controls" role="group" aria-label="Capability">
                {lineages.map(({ label }, index) => <button key={label} type="button"
                    aria-pressed={selected === index} onClick={() => select(index)}>{label}</button>)}
            </div>
        </div>
        <div className="lineage-diagram" aria-label="Teacher and student models">
            <ul className="lineage-teachers" aria-label="Teachers">
                {teachers.map((teacher) => {
                    const contributes = lineage.teachers.includes(teacher);
                    return <li key={teacher} data-contributes={contributes}>
                        <div className="lineage-node">
                            <strong>{teacher}</strong>
                            <small>{contributes ? "Contributes" : "No contribution"}</small>
                        </div>
                        <span className="lineage-branch" aria-hidden="true" />
                    </li>;
                })}
            </ul>
            <span className="lineage-arrow" aria-hidden="true" />
            <div className="lineage-node lineage-student">
                <strong>Juniper</strong>
                <small>Student model</small>
            </div>
        </div>
        <p className="sr-only" role="status">
            {lineage.label} in Juniper traces to {lineage.teachers.join(" and ")}.
        </p>
    </section>;
}
