/**
 * Technical details (UI pass 2026-11-30): sections in pipeline order, the
 * molecule names the sections use, and which candidate view opens first.
 */
import type { Molecule } from "../viewmodel";

export type TechnicalSection = "input" | "signatures" | "candidates" | "messages";

export const TECHNICAL_SECTIONS: { key: TechnicalSection; label: string; desc: string }[] = [
  { key: "input", label: "Input & parsing", desc: "The files BioID read and how it read them" },
  { key: "signatures", label: "Molecule descriptions", desc: "Sequences, formulas and structures used for the searches" },
  { key: "candidates", label: "Database candidates", desc: "Every database hit, and how verification scored it" },
  { key: "messages", label: "Messages", desc: "Warnings and errors with their codes" },
];

function identified(m: Molecule): boolean {
  const r = m.result;
  return r != null && r.state !== "not_identified" && r.state !== "coarse_grained";
}

/** The name the main table shows, or "unidentified: <name>"; never a bare
 *  segment id ("A", "A__v1"). While the run is still searching a molecule
 *  has no verdict yet and keeps its own name. Identical identified names
 *  (two copies of one protein on different chains) get the molecule's name
 *  in brackets so the picker entries differ. */
export function moleculeLabels(molecules: Molecule[], finished: boolean): Map<string, string> {
  const base = new Map<string, string>();
  for (const m of molecules) {
    const r = m.result;
    if (identified(m)) {
      base.set(m.id, r!.name ?? (r!.best ? `${r!.best.db} ${r!.best.id}` : m.display_name));
    } else if (finished || r != null) {
      base.set(m.id, `unidentified: ${m.display_name}`);
    } else {
      base.set(m.id, m.display_name);
    }
  }
  const counts = new Map<string, number>();
  for (const v of base.values()) counts.set(v, (counts.get(v) ?? 0) + 1);
  const out = new Map<string, string>();
  for (const m of molecules) {
    const v = base.get(m.id)!;
    out.set(m.id, (counts.get(v) ?? 0) > 1 && identified(m) ? `${v} (${m.display_name})` : v);
  }
  return out;
}

/** Verified candidates open first; a molecule that failed verification
 *  (nothing verified) opens on all candidates instead. */
export function verifiedViewFirst(m: Molecule | null | undefined): boolean {
  return m != null && identified(m);
}
