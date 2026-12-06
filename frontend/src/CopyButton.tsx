import { type ReactNode, useState } from "react";

export function CopyButton({ value, children }: { value: string; children: ReactNode }) {
    const [status, setStatus] = useState("");
    async function copy() {
        try {
            await navigator.clipboard.writeText(value);
            setStatus("Copied");
        } catch {
            setStatus("Select and copy");
        }
    }
    return <div className="copy">
        <button className="secondary" onClick={() => void copy()}>{children}</button>
        <small role="status">{status}</small>
        {status === "Select and copy" && <textarea aria-label="Copy value" rows={value.includes("\n") ? 6 : 1}
            readOnly value={value} onFocus={(event) => event.target.select()} />}
    </div>;
}
