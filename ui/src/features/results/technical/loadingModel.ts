/**
 * Input & parsing (UI pass 2026-12-01): one picture of what was uploaded and
 * how BioID read it. The loading strategy name carries the engine, the
 * topology format and the coordinates format (amber_prmtop_pdb,
 * gromacs_top_gro); single-file strategies (pdb, gromacs_tpr, desmond_cms)
 * read topology and coordinates from one file.
 */
import type { LoadingInfoResponse } from "../hooks";

const ENGINES: Record<string, string> = {
  gromacs: "GROMACS",
  amber: "AMBER",
  charmm: "CHARMM / NAMD",
  desmond: "Desmond",
  lammps: "LAMMPS",
  pdb: "PDB",
  mmcif: "mmCIF",
};

/** File extensions of each format named in a strategy. */
const FORMATS: Record<string, string[]> = {
  tpr: [".tpr"],
  top: [".top"],
  itp: [".itp"],
  gro: [".gro"],
  pdb: [".pdb", ".ent"],
  prmtop: [".prmtop", ".parm7", ".top"],
  rst7: [".rst7", ".inpcrd", ".rst", ".restrt", ".ncrst"],
  nc: [".nc", ".ncrst"],
  mdcrd: [".mdcrd", ".crd"],
  dcd: [".dcd"],
  xtc: [".xtc"],
  trr: [".trr"],
  psf: [".psf"],
  crd: [".crd", ".cor"],
  coor: [".coor"],
  cms: [".cms"],
  data: [".data", ".lmp"],
  cif: [".cif", ".mmcif"],
};

/** Strategies that read topology and coordinates from one file. */
const SINGLE_FILE: Record<string, string> = {
  pdb: "pdb",
  mmcif_gemmi: "cif",
  gromacs_gro: "gro",
  gromacs_tpr: "tpr",
  gromacs_tpr_gmx: "tpr",
  desmond_cms: "cms",
  lammps_data: "data",
};

const ARCHIVE = /\.(zip|tar|tgz|tar\.gz|tar\.bz2|tar\.xz|gz|bz2|xz)$/i;

export type FileRole = "structure" | "topology" | "topology include" | "coordinates" | "archive" | "not needed";

export interface LoadingPicture {
  ok: boolean | null;
  /** "GROMACS", null when unknown */
  engine: string | null;
  strategy: string | null;
  rows: { path: string; name: string; role: FileRole }[];
}

function baseName(path: string): string {
  return path.split("/").pop() ?? path;
}

function hasExt(name: string, fmt: string | undefined): boolean {
  const exts = fmt ? FORMATS[fmt] : undefined;
  return !!exts && exts.some((e) => name.toLowerCase().endsWith(e));
}

export function loadingPicture(loading: LoadingInfoResponse | null, inputPaths: string[]): LoadingPicture {
  const strategy = loading?.final_strategy ?? loading?.selected_strategy ?? null;
  const parts = strategy ? strategy.split("_") : [];
  const engine = parts.length ? ENGINES[parts[0]] ?? null : null;
  const single = strategy ? SINGLE_FILE[strategy] : undefined;
  const [, topoFmt, coordFmt] = single ? [] : parts;
  const topology = new Set((loading?.topology_files ?? []).map(baseName));

  let coordsTaken = false;
  const rows = inputPaths.map((path) => {
    const name = baseName(path);
    let role: FileRole = "not needed";
    if (ARCHIVE.test(name)) role = "archive";
    else if (single && (topology.has(name) || hasExt(name, single))) role = "structure";
    else if (topology.has(name) || (topoFmt && hasExt(name, topoFmt) && topology.size === 0)) role = "topology";
    else if (topoFmt === "top" && hasExt(name, "itp")) role = "topology include";
    else if (topoFmt === "itp" && hasExt(name, "itp")) role = "topology";
    else if (!coordsTaken && coordFmt && hasExt(name, coordFmt)) {
      role = "coordinates";
      coordsTaken = true;
    }
    return { path, name, role };
  });
  return { ok: loading ? !!loading.success : null, engine, strategy, rows };
}

export const ROLE_TEXT: Record<FileRole, string> = {
  structure: "topology and coordinates",
  topology: "topology",
  "topology include": "topology (included file)",
  coordinates: "coordinates",
  archive: "archive, unpacked",
  "not needed": "not needed",
};
