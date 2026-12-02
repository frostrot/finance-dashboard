import { AnimatePresence, motion, useReducedMotion } from "motion/react";
import { useEffect, useRef, type ReactNode } from "react";
import { Icon } from "./icons";
import { spring } from "../lib/motion";

/** Side sheet (bottom sheet on phones) for detail-on-demand. Esc or the scrim closes it; focus is trapped inside. */
export function Drawer({ open, onClose, title, eyebrow, children }: { open: boolean; onClose: () => void; title: ReactNode; eyebrow?: ReactNode; children: ReactNode }) {
  const reduce = useReducedMotion();
  const ref = useRef<HTMLDivElement>(null);
  const prev = useRef<Element | null>(null);
  useEffect(() => {
    if (!open) return;
    prev.current = document.activeElement;
    const t = setTimeout(() => ref.current?.querySelector<HTMLElement>("button, [href], [tabindex]")?.focus(), 30);
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") { e.stopPropagation(); onClose(); }
      if (e.key === "Tab" && ref.current) {
        const f = ref.current.querySelectorAll<HTMLElement>("button, [href], input, select, [tabindex]:not([tabindex='-1'])");
        if (!f.length) return;
        const first = f[0], last = f[f.length - 1];
        if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
        else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
      }
    };
    document.addEventListener("keydown", onKey, true);
    const ov = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    return () => { clearTimeout(t); document.removeEventListener("keydown", onKey, true); document.body.style.overflow = ov; (prev.current as HTMLElement | null)?.focus?.(); };
  }, [open, onClose]);
  const mobile = typeof window !== "undefined" && window.matchMedia("(max-width: 760px)").matches;
  const off = reduce ? { opacity: 0 } : mobile ? { y: "100%" } : { x: "104%" };
  return (
    <AnimatePresence>
      {open && (
        <>
          <motion.div className="scrim" onClick={onClose} initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }} transition={{ duration: reduce ? 0 : 0.2 }} />
          <motion.div ref={ref} className="drawer" role="dialog" aria-modal="true" aria-label={typeof title === "string" ? title : "Details"}
            initial={off} animate={{ x: 0, y: 0, opacity: 1 }} exit={off} transition={reduce ? { duration: 0 } : spring.gentle}>
            <div className="drawer-head">
              <div>{eyebrow && <div className="eyebrow" style={{ marginBottom: 4 }}>{eyebrow}</div>}<h2 className="drawer-title">{title}</h2></div>
              <button className="icon-btn" onClick={onClose} aria-label="Close"><Icon name="close" /></button>
            </div>
            <div className="drawer-body">{children}</div>
          </motion.div>
        </>
      )}
    </AnimatePresence>
  );
}
