import { useReducedMotion, type Transition } from "motion/react";

export const spring = {
  snappy: { type: "spring", stiffness: 520, damping: 40, mass: 1 } as Transition,
  gentle: { type: "spring", stiffness: 260, damping: 32, mass: 1 } as Transition,
};
export const EASE_OUT = [0.22, 1, 0.36, 1] as const;

/** Entrance used by sections: rise 12px + fade, once. Reduced motion: fade only. */
export function useReveal(delay = 0) {
  const reduce = useReducedMotion();
  return {
    initial: reduce ? { opacity: 0 } : { opacity: 0, y: 12 },
    whileInView: { opacity: 1, y: 0 },
    viewport: { once: true, margin: "0px 0px -8% 0px" },
    transition: { duration: reduce ? 0.01 : 0.36, ease: EASE_OUT, delay: reduce ? 0 : delay },
  };
}
