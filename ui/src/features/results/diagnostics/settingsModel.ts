/**
 * "Settings used" in Run diagnostics (UI pass 2026-11-30): the one place a
 * finished run's configuration is shown. The run's own settings come from
 * /status (`preset`, `config`, b92); they are compared with that preset on
 * today's server defaults, so the summary lists only what was changed.
 */
import { applyPreset, configDiff, fieldLabel, humanLabel, type ConfigOptions, type RunConfig } from "../../frontpage/config";

export interface SettingRow {
  label: string;
  value: string;
}

export interface SettingsSummary {
  presetTitle: string;
  /** Fields that differ from the preset as it is today: chosen at submission,
   *  or the preset changed since (the server keeps only the preset's name). */
  changed: SettingRow[];
  /** Every tunable field, by section. */
  sections: { section: string; rows: SettingRow[] }[];
}

export function showValue(v: unknown): string {
  if (typeof v === "boolean") return v ? "on" : "off";
  if (v == null || v === "") return "—";
  return String(v);
}

/** The section titles the configuration dialog uses (ConfigEditor). */
function sectionTitle(section: string): string {
  return section === "identifiers" ? "Databases" : humanLabel(section);
}

export function settingsSummary(
  config: RunConfig | null | undefined,
  preset: string | null | undefined,
  options: ConfigOptions | null | undefined,
): SettingsSummary | null {
  if (!config) return null;
  const p = options?.presets.find((x) => x.id === (preset ?? "balanced")) ?? null;
  const presetTitle = p?.title ?? (preset ? preset : "Server defaults");
  const base = options ? (p ? applyPreset(options.config, p) : options.config) : null;
  const diff = base ? configDiff(config, base) : {};
  const changed = Object.entries(diff).flatMap(([s, f]) =>
    Object.entries(f).map(([k, v]) => ({ label: `${sectionTitle(s)}: ${fieldLabel(s, k)}`, value: showValue(v) })),
  );
  const sections = Object.entries(config)
    .filter(([, f]) => f && Object.keys(f).length > 0)
    .map(([s, f]) => ({
      section: sectionTitle(s),
      rows: Object.entries(f).map(([k, v]) => ({ label: fieldLabel(s, k), value: showValue(v) })),
    }));
  return { presetTitle, changed, sections };
}
