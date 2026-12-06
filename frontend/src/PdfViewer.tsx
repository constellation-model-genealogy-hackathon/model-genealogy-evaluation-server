import { useEffect, useRef, useState } from "react";
import { getDocument, GlobalWorkerOptions, type PDFDocumentProxy, type RenderTask } from "pdfjs-dist";
import workerSrc from "pdfjs-dist/build/pdf.worker.min.mjs?url";

GlobalWorkerOptions.workerSrc = workerSrc;

export default function PdfViewer({ url }: { url: string }) {
    const canvas = useRef<HTMLCanvasElement>(null);
    const [document, setDocument] = useState<PDFDocumentProxy>();
    const [page, setPage] = useState(1);
    const [renderedPage, setRenderedPage] = useState<number>();
    const [error, setError] = useState<string>();

    useEffect(() => {
        let active = true;
        const loading = getDocument({ url, withCredentials: false, useWasm: false });
        void loading.promise.then((pdf) => {
            if (active) setDocument(pdf);
        }, () => {
            if (active) setError("Couldn’t load this PDF.");
        });
        return () => {
            active = false;
            void loading.destroy().catch(() => {});
        };
    }, [url]);

    useEffect(() => {
        const target = canvas.current;
        if (!document || !target) return;
        let active = true;
        let rendering: RenderTask | undefined;
        setRenderedPage(undefined);
        setError(undefined);
        void document.getPage(page).then(async (sheet) => {
            if (!active) return;
            const viewport = sheet.getViewport({ scale: 1.7 });
            target.width = Math.ceil(viewport.width);
            target.height = Math.ceil(viewport.height);
            rendering = sheet.render({ canvas: target, viewport });
            await rendering.promise;
            if (active) setRenderedPage(page);
        }).catch(() => {
            if (active) setError("Couldn’t render this PDF page.");
        });
        return () => {
            active = false;
            rendering?.cancel();
        };
    }, [document, page]);

    return <section aria-label="PDF viewer" className="judging-pdf">
        {document && <div className="actions">
            <button className="secondary" disabled={page === 1} onClick={() => setPage(page - 1)}>Previous page</button>
            <span role="status">Page {page} of {document.numPages}</span>
            <button className="secondary" disabled={page === document.numPages} onClick={() => setPage(page + 1)}>Next page</button>
        </div>}
        {!document && !error && <p role="status">Loading PDF…</p>}
        {error && <p role="alert">{error}</p>}
        <canvas ref={canvas} aria-label={`PDF page ${page}`} aria-busy={renderedPage !== page} hidden={renderedPage !== page} />
    </section>;
}
