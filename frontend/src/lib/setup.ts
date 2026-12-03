import type { Snapshot } from "../api/DataContext";
import type { FireGoal, FireGoalSetup } from "../api/types";
import { num } from "../api/types";
import { linkHref } from "./links";

export interface SetupStep { key: string; label: string; done: boolean; why: string; how?: string; to?: string }

/** Is there any data yet? Until there is, Overview hides sections that could only show ₹0. */
export function hasData(d: Snapshot) {
  return (num(d.system.ledger, "rows") || 0) > 0 || d.overview.net_worth.investments > 0 || d.accounts.accounts.length > 0;
}

/** On a first run the API reports setup steps as attention items (docs/API.md: setup_mail, setup_sms,
 *  setup_bank_statement, setup_cas), each explaining itself. A step it no longer reports is done. */
const STEPS: { kind: string; label: string }[] = [
  { kind: "setup_mail", label: "Connect Gmail" },
  { kind: "setup_sms", label: "Turn on SMS" },
  { kind: "setup_bank_statement", label: "Get monthly bank statements by email" },
  { kind: "setup_cas", label: "Request a mutual fund statement (CAS)" },
];
export const isSetupKind = (kind: string) => kind.startsWith("setup_");

export function setupSteps(d: Snapshot, fire: FireGoal | FireGoalSetup | null): SetupStep[] {
  const reported = new Map(d.overview.attention.filter(a => isSetupKind(a.kind)).map(a => [a.kind, a]));
  if (!reported.size) return [];                 // not a first run: no checklist
  const steps: SetupStep[] = STEPS.map(s => {
    const a = reported.get(s.kind);
    // the API text starts with its own short title ("Connect Gmail: ..."); the step already shows a title
    const why = (a?.text || "").replace(/^[^:]{3,40}:\s*/, "");
    return { key: s.kind, label: s.label, done: !a, why: why ? why[0].toUpperCase() + why.slice(1) : "", to: a ? linkHref(a.link) || "/health" : undefined };
  });
  for (const [kind, a] of reported) if (!STEPS.some(s => s.kind === kind)) steps.push({ key: kind, label: a.text, done: false, why: "", to: linkHref(a.link) || "/health" });
  const goalSet = !!fire && fire.configured;
  steps.push({ key: "goal", label: "Set your financial-independence goal", done: goalSet,
    why: "See how far you are from financial independence and when you get there at your current pace.", to: "/goal" });
  return steps;
}
