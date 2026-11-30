import { describe, expect, it } from "vitest";
import type { ConfigOptions } from "../../frontpage/config";
import { settingsSummary, showValue } from "./settingsModel";

const options: ConfigOptions = {
  config: { verification: { min_confidence: 50 }, identifiers: { blast_uniprot: true } },
  presets: [
    { id: "balanced", title: "Balanced", description: "", icon: "scale", overrides: {} },
    { id: "fast", title: "Fast", description: "", icon: "zap", overrides: { identifiers: { blast_uniprot: false } } },
  ],
};

describe("settingsSummary", () => {
  it("names the preset and lists only what differs from it", () => {
    const s = settingsSummary(
      { verification: { min_confidence: 60 }, identifiers: { blast_uniprot: false } },
      "fast",
      options,
    )!;
    expect(s.presetTitle).toBe("Fast");
    expect(s.changed).toHaveLength(1);
    expect(s.changed[0].value).toBe("60");
    expect(s.sections.map((x) => x.section)).toEqual(["Verification", "Identifiers"]);
  });

  it("treats a run without a preset as Balanced", () => {
    const s = settingsSummary({ verification: { min_confidence: 50 }, identifiers: { blast_uniprot: true } }, null, options)!;
    expect(s.presetTitle).toBe("Balanced");
    expect(s.changed).toEqual([]);
  });

  it("shows nothing for a run without settings", () => {
    expect(settingsSummary(null, "fast", options)).toBeNull();
  });

  it("still lists the settings when the options did not load", () => {
    const s = settingsSummary({ verification: { min_confidence: 50 } }, "fast", null)!;
    expect(s.presetTitle).toBe("fast");
    expect(s.changed).toEqual([]);
    expect(s.sections[0].rows[0].value).toBe("50");
  });
});

describe("showValue", () => {
  it("reads booleans as on/off", () => {
    expect(showValue(true)).toBe("on");
    expect(showValue(false)).toBe("off");
    expect(showValue(null)).toBe("—");
  });
});
