/** Lists hide closed rows (₹0 and nothing open: closed platforms, sold-out funds, empty accounts); the API reports how
 *  many as `hidden_closed` and `include_closed=1` brings them back (docs/API.md "Closed items"). History is unaffected. */
export function ClosedToggle({ hidden, show, toggle, noun = "closed" }: { hidden: number | null | undefined; show: boolean; toggle: () => void; noun?: string }) {
  if (!show && !hidden) return null;
  return <button className="closed-toggle" onClick={toggle} aria-pressed={show}>{show ? `Hide ${noun}` : `${hidden} ${noun} hidden · show`}</button>;
}
