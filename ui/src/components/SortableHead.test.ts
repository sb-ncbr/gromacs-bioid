import { describe, expect, it } from "vitest";
import { sortRows, type SortColumn } from "./SortableHead";

type R = { id: string; sim: number | null; evalue: number | null };
const rows: R[] = [
  { id: "a", sim: 50, evalue: 1e-5 },
  { id: "b", sim: null, evalue: 1e-50 },
  { id: "c", sim: 90, evalue: null },
  { id: "d", sim: 90, evalue: 1e-10 },
];
const cols: Record<string, SortColumn<R>> = {
  sim: { value: (r) => r.sim },
  evalue: { value: (r) => r.evalue, firstDir: "asc" },
};
const ids = (x: { row: R }[]) => x.map((r) => r.row.id).join("");

describe("sortRows", () => {
  it("keeps BioID's order and ranks without a sort", () => {
    const out = sortRows(rows, cols, null);
    expect(ids(out)).toBe("abcd");
    expect(out.map((r) => r.rank)).toEqual([1, 2, 3, 4]);
  });
  it("sorts high first, ties in BioID's order, missing values last", () => {
    expect(ids(sortRows(rows, cols, { key: "sim", dir: "desc" }))).toBe("cdab");
    expect(ids(sortRows(rows, cols, { key: "sim", dir: "asc" }))).toBe("acdb");
  });
  it("keeps each row's original rank", () => {
    expect(sortRows(rows, cols, { key: "evalue", dir: "asc" }).map((r) => r.rank)).toEqual([2, 4, 1, 3]);
  });
});
