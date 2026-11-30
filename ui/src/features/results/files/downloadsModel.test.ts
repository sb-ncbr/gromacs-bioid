import { describe, expect, it } from "vitest";
import { LARGE_BYTES, downloadItems, formatOf, formatSize, groupTotal } from "./downloadsModel";

const fileUrl = (run: string, p: string) => `/files/${run}/${p}`;
const API = { csv: "/api/csv", json: "/api/json" };

describe("downloadItems", () => {
  const files = [
    "attempts/1/results.json",
    "config.ini",
    "heartbeat",
    "input/topol.tpr",
    "input/traj.xtc",
    "results.debug.log",
    "results.json",
    "results.log",
    "seg_0_Protein_chain_A.mmcif",
    "system.mmcif",
  ];
  const sizes = { "input/topol.tpr": 2_000_000, "results.json": 1_500_000, "system.mmcif": 900 };
  const items = downloadItems("abcdef123456", files, sizes, fileUrl, API, new Map([["seg_0_Protein_chain_A", "Lysozyme C"]]));
  const by = (p: string) => items.find((i) => i.path === p)!;

  it("groups results first, then structures, inputs and diagnostics", () => {
    expect(items.map((i) => i.group)).toEqual([
      "results", "results", "structures", "structures", "inputs", "inputs",
      "diagnostics", "diagnostics", "diagnostics", "diagnostics",
    ]);
    expect(items[0].path).toBe("results.csv");
  });

  it("never offers internal bookkeeping", () => {
    expect(items.some((i) => i.path === "heartbeat")).toBe(false);
  });

  it("downloads the results document through the API with a meaningful name", () => {
    expect(by("results.json")).toMatchObject({ url: "/api/json", filename: "bioid-abcdef12-results.json", size: 1_500_000 });
    expect(by("attempts/1/results.json")).toMatchObject({ url: "/files/abcdef123456/attempts/1/results.json", group: "diagnostics" });
  });

  it("names molecule exports by the molecule", () => {
    expect(by("seg_0_Protein_chain_A.mmcif").description).toBe("Molecule: Lysozyme C");
    expect(by("system.mmcif")).toMatchObject({ format: "MMCIF", size: 900 });
  });

  it("asks before an input trajectory of unknown size, not before a small known file", () => {
    expect(by("input/traj.xtc").confirm).toBe(true);
    expect(by("input/topol.tpr").confirm).toBe(false);
  });

  it("asks before anything of 1 GB or more", () => {
    const big = downloadItems("r", ["results.log"], { "results.log": LARGE_BYTES }, fileUrl, API);
    expect(big.find((i) => i.path === "results.log")!.confirm).toBe(true);
  });

  it("leaves the CSV out when the server has none", () => {
    expect(downloadItems("r", [], {}, fileUrl, { csv: null, json: "/j" })).toEqual([]);
  });
});

describe("formatting", () => {
  it("formats sizes and keeps unknown sizes unknown", () => {
    expect(formatSize(null)).toBe("size unknown");
    expect(formatSize(512)).toBe("512 B");
    expect(formatSize(1536)).toBe("1.5 KB");
    expect(formatSize(3.2 * 1024 ** 3)).toBe("3.2 GB");
    expect(formatSize(250 * 1024 ** 2)).toBe("250 MB");
  });

  it("reads the format from the extension", () => {
    expect(formatOf("input/traj.xtc")).toBe("XTC");
    expect(formatOf("heartbeat")).toBe("—");
  });

  it("totals known sizes and counts the unknown", () => {
    expect(groupTotal([{ size: 10 }, { size: null }, { size: 5 }] as never)).toEqual({ bytes: 15, unknown: 1 });
  });
});

describe("pictures", () => {
  it("files rendered pictures with the structures and hides the internal pre-restyle copy", () => {
    const items = downloadItems(
      "r",
      ["render/system.png", "render/system.pre-restyle.png", "render/segments/seg_0_Title.png"],
      {},
      fileUrl,
      { csv: null, json: "/j" },
      new Map([["seg_0_Title", "Envelope small membrane protein"]]),
    );
    expect(items.map((i) => [i.path, i.group, i.description])).toEqual([
      ["render/segments/seg_0_Title.png", "structures", "Picture: Envelope small membrane protein"],
      ["render/system.png", "structures", "Picture of the whole system"],
    ]);
  });
});
