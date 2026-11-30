import { describe, expect, it } from "vitest";
import type { Molecule, MoleculeResult } from "../viewmodel";
import { moleculeLabels, verifiedViewFirst } from "./technicalModel";

const result = (over: Partial<MoleculeResult>): MoleculeResult => ({
  state: "identified",
  name: null,
  description: null,
  best: null,
  confidence: 90,
  ...over,
} as MoleculeResult);

const mol = (id: string, display_name: string, r: MoleculeResult | null): Molecule =>
  ({ id, display_name, result: r }) as Molecule;

describe("moleculeLabels", () => {
  it("uses the identified name, else 'unidentified: <name>', never the segment id", () => {
    const labels = moleculeLabels(
      [
        mol("A", "Chain A", result({ name: "Spike glycoprotein" })),
        mol("A__v1", "NAG (chain E)", result({ state: "not_identified", confidence: null })),
        mol("seg_3_CL", "CL", null),
      ],
      true,
    );
    expect(labels.get("A")).toBe("Spike glycoprotein");
    expect(labels.get("A__v1")).toBe("unidentified: NAG (chain E)");
    expect(labels.get("seg_3_CL")).toBe("unidentified: CL");
  });

  it("falls back to the best entry when the record has no name", () => {
    const labels = moleculeLabels([mol("B", "Chain B", result({ best: { db: "PDB", id: "5HVX", url: "" } }))], true);
    expect(labels.get("B")).toBe("PDB 5HVX");
  });

  it("tells identical identifications apart", () => {
    const labels = moleculeLabels(
      [mol("A", "Chain A", result({ name: "Lysozyme C" })), mol("B", "Chain B", result({ name: "Lysozyme C" }))],
      true,
    );
    expect(labels.get("A")).toBe("Lysozyme C (Chain A)");
    expect(labels.get("B")).toBe("Lysozyme C (Chain B)");
  });

  it("keeps the molecule's own name while the run is still searching", () => {
    expect(moleculeLabels([mol("A", "Chain A", null)], false).get("A")).toBe("Chain A");
  });

  it("calls coarse-grained molecules unidentified", () => {
    const labels = moleculeLabels([mol("W", "W", result({ state: "coarse_grained", name: "W" }))], true);
    expect(labels.get("W")).toBe("unidentified: W");
  });
});

describe("verifiedViewFirst", () => {
  it("opens verified candidates unless the molecule failed verification", () => {
    expect(verifiedViewFirst(mol("A", "Chain A", result({ name: "X" })))).toBe(true);
    expect(verifiedViewFirst(mol("A", "Chain A", result({ state: "not_identified" })))).toBe(false);
    expect(verifiedViewFirst(mol("A", "Chain A", null))).toBe(false);
  });
});
