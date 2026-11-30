/**
 * The Downloads tab (UI pass 2026-11-30): every file of a run with a plain
 * description, its format and size, grouped as primary results, structure
 * exports, input files and diagnostics. Sizes come from the API (GET
 * /runs/{id}/files `sizes`); a missing size shows as unknown, never a guess.
 */

export type DownloadGroup = "results" | "structures" | "inputs" | "diagnostics";

export const GROUPS: { key: DownloadGroup; title: string; desc: string }[] = [
  { key: "results", title: "Results", desc: "The identifications, as a table or as the complete results document" },
  { key: "structures", title: "Structure exports", desc: "The system and each molecule as mmCIF, as BioID read them, and their pictures" },
  { key: "inputs", title: "Input files", desc: "The files you submitted (for sharing the run with another group)" },
  { key: "diagnostics", title: "Diagnostics", desc: "Logs, the settings file and earlier attempts" },
];

export interface DownloadItem {
  /** Run-relative path, or the API download for the two result documents. */
  path: string;
  url: string;
  filename: string;
  description: string;
  format: string;
  size: number | null;
  group: DownloadGroup;
  /** Ask before downloading: big, or an input trajectory/archive of unknown size. */
  confirm: boolean;
}

/** 1 GiB: above this a click asks first. */
export const LARGE_BYTES = 1024 ** 3;

const TRAJECTORY_OR_ARCHIVE = /\.(xtc|trr|dcd|nc|ncdf|netcdf|mdcrd|crd|h5|lammpstrj|zip|tar|tgz|gz|bz2|xz|7z)$/i;

const KNOWN: Record<string, { description: string; group: DownloadGroup }> = {
  "results.json": { description: "Complete results document: every molecule, search and candidate", group: "results" },
  "system.mmcif": { description: "The whole system as BioID read it", group: "structures" },
  "results.log": { description: "Run log", group: "diagnostics" },
  "results.debug.log": { description: "Detailed run log, for reporting a problem", group: "diagnostics" },
  "config.ini": { description: "The settings this run used", group: "diagnostics" },
};

/** Never offered: internal bookkeeping. */
const HIDDEN = new Set(["heartbeat"]);
const HIDDEN_PATTERN = /\.pre-restyle\./;

export function formatOf(path: string): string {
  const name = path.split("/").pop() ?? path;
  const dot = name.lastIndexOf(".");
  return dot > 0 ? name.slice(dot + 1).toUpperCase() : "—";
}

export function formatSize(bytes: number | null | undefined): string {
  if (bytes == null) return "size unknown";
  if (bytes < 1024) return `${bytes} B`;
  const units = ["KB", "MB", "GB", "TB"];
  let v = bytes / 1024;
  let i = 0;
  while (v >= 1024 && i < units.length - 1) {
    v /= 1024;
    i += 1;
  }
  return `${v >= 100 ? Math.round(v) : v.toFixed(1)} ${units[i]}`;
}

function describe(path: string, labels: Map<string, string>): { description: string; group: DownloadGroup } {
  const name = path.split("/").pop() ?? path;
  if (path.startsWith("input/")) return { description: "Submitted file", group: "inputs" };
  if (path.startsWith("attempts/")) {
    const n = path.split("/")[1];
    return { description: `From automatic attempt ${n}`, group: "diagnostics" };
  }
  if (!path.includes("/") && KNOWN[name]) return KNOWN[name];
  const seg = /^seg_\d+_(.+)\.mmcif$/.exec(name);
  if (seg) {
    const label = labels.get(name.replace(/\.mmcif$/, "")) ?? labels.get(seg[1]);
    return { description: label ? `Molecule: ${label}` : "One molecule as BioID read it", group: "structures" };
  }
  if (/\.(mmcif|cif|pdb)$/i.test(name)) return { description: "Structure export", group: "structures" };
  if (path.startsWith("render/") && /\.png$/i.test(name)) {
    if (name === "system.png") return { description: "Picture of the whole system", group: "structures" };
    const stem = name.replace(/\.png$/i, "");
    const label = labels.get(stem) ?? labels.get(stem.replace(/^seg_\d+_/, ""));
    return { description: label ? `Picture: ${label}` : "Picture of one molecule", group: "structures" };
  }
  return { description: "Run file", group: "diagnostics" };
}

/**
 * `labels`: readable molecule names by segment id; a seg_<n>_<name>.mmcif
 * export is matched by its stem, else by its <name> part.
 */
export function downloadItems(
  runId: string,
  files: string[],
  sizes: Record<string, number> | undefined,
  fileUrl: (runId: string, path: string) => string,
  api: { csv: string | null; json: string },
  labels: Map<string, string> = new Map(),
): DownloadItem[] {
  const short = runId.slice(0, 8);
  const out: DownloadItem[] = [];
  if (api.csv) {
    out.push({
      path: "results.csv",
      url: api.csv,
      filename: `bioid-${short}-results.csv`,
      description: "One row per molecule: identification, confidence, best entry and alternatives",
      format: "CSV",
      size: null,
      group: "results",
      confirm: false,
    });
  }
  for (const path of files) {
    const name = path.split("/").pop() ?? path;
    if (HIDDEN.has(name) || HIDDEN_PATTERN.test(name)) continue;
    const { description, group } = describe(path, labels);
    const size = sizes?.[path] ?? null;
    const top = path === "results.json";
    out.push({
      path,
      // the top-level results.json downloads through the API (attachment name, no submitter data)
      url: top ? api.json : fileUrl(runId, path),
      filename: top ? `bioid-${short}-results.json` : name,
      description,
      format: formatOf(path),
      size,
      group,
      confirm: size != null ? size >= LARGE_BYTES : group === "inputs" && TRAJECTORY_OR_ARCHIVE.test(name),
    });
  }
  const order: Record<DownloadGroup, number> = { results: 0, structures: 1, inputs: 2, diagnostics: 3 };
  return out.sort((a, b) => order[a.group] - order[b.group] || (a.group === "results" ? 0 : a.path.localeCompare(b.path)));
}

export function groupTotal(items: DownloadItem[]): { bytes: number; unknown: number } {
  let bytes = 0;
  let unknown = 0;
  for (const it of items) {
    if (it.size == null) unknown += 1;
    else bytes += it.size;
  }
  return { bytes, unknown };
}
