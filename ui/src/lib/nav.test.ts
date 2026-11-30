import { describe, expect, it } from "vitest";
import { buildRunUrl, parseRunQuery } from "./nav";

describe("run query deep-linking", () => {
  it("parses defaults when params absent", () => {
    expect(parseRunQuery("")).toEqual({ segment: "SYSTEM", tab: "technical" });
  });

  it("parses explicit segment and tab", () => {
    expect(parseRunQuery("?segment=A&tab=downloads")).toEqual({
      segment: "A",
      tab: "downloads",
    });
  });

  it("rejects unknown tab, keeps segment", () => {
    expect(parseRunQuery("?segment=B&tab=bogus")).toEqual({ segment: "B", tab: "technical" });
  });

  it("round-trips build<->parse", () => {
    const url = buildRunUrl("abc-123", { segment: "C", tab: "diagnostics" });
    expect(url).toBe("/runs/abc-123?segment=C&tab=diagnostics");
    const parsed = parseRunQuery(url.slice("/runs/abc-123".length));
    expect(parsed).toEqual({ segment: "C", tab: "diagnostics" });
  });

  it("omits default values from built url", () => {
    expect(buildRunUrl("r1", { segment: "SYSTEM", tab: "technical" })).toBe("/runs/r1");
  });
});
