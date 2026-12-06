import { useId, useLayoutEffect, useRef } from "react";

const fadeMs = 2000;
const holdMs = 3000;
const messageMs = fadeMs * 2 + holdMs;
const totalMs = fadeMs * 2 + messageMs;

export function AnnouncementDialog({ message, finish }: {
    message: string; finish: () => void;
}) {
    const dialog = useRef<HTMLDialogElement>(null);
    const backdrop = useRef<HTMLDivElement>(null);
    const text = useRef<HTMLParagraphElement>(null);
    const description = useId();
    useLayoutEffect(() => {
        const overlay = dialog.current;
        const background = backdrop.current;
        const messageElement = text.current;
        if (!overlay || !background || !messageElement) return;
        overlay.showModal();
        const reducedMotion = matchMedia("(prefers-reduced-motion: reduce)").matches;
        const backdropAnimation = background.animate(reducedMotion ? [{ opacity: 1 }, { opacity: 1 }] : [
            { opacity: 0, offset: 0 },
            { opacity: 1, offset: fadeMs / totalMs },
            { opacity: 1, offset: 1 - fadeMs / totalMs },
            { opacity: 0, offset: 1 },
        ], { duration: reducedMotion ? holdMs : totalMs, fill: "both" });
        const messageAnimation = reducedMotion ? null : messageElement.animate([
            { opacity: 0, offset: 0 },
            { opacity: 1, offset: fadeMs / messageMs },
            { opacity: 1, offset: 1 - fadeMs / messageMs },
            { opacity: 0, offset: 1 },
        ], { delay: fadeMs, duration: messageMs, fill: "both" });
        backdropAnimation.onfinish = finish;

        return () => {
            backdropAnimation.onfinish = null;
            backdropAnimation.cancel();
            messageAnimation?.cancel();
            overlay.close();
        };
    }, [finish]);

    return <dialog ref={dialog} className="announcement-dialog" aria-label="Announcement" aria-describedby={description}
        onCancel={(event) => { event.preventDefault(); finish(); }}>
        <div ref={backdrop} className="announcement-backdrop" aria-hidden="true" />
        <p ref={text} className="announcement-message" id={description}>{message}</p>
    </dialog>;
}
