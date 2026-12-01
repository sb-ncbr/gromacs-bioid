import { describe, expect, it } from "vitest";
import { loadingPicture } from "./loadingModel";
import type { LoadingInfoResponse } from "../hooks";

const info = (strategy: string, topology: string[], success = true) =>
  ({ final_strategy: strategy, selected_strategy: strategy, topology_files: topology, success, attempts: [] }) as unknown as LoadingInfoResponse;

const roles = (p: ReturnType<typeof loadingPicture>) => Object.fromEntries(p.rows.map((r) => [r.name, r.role]));

describe("loadingPicture", () => {
  it("a single PDB is the whole structure", () => {
    const p = loadingPicture(info("pdb", ["/app/runs/x/input/3PTB.pdb"]), ["input/3PTB.pdb"]);
    expect(p.engine).toBe("PDB");
    expect(roles(p)).toEqual({ "3PTB.pdb": "structure" });
  });

  it("AMBER topology + PDB coordinates; an extra trajectory is not needed", () => {
    const p = loadingPicture(info("amber_prmtop_pdb", ["/app/runs/x/input/topology.prmtop"]),
      ["input/topology.prmtop", "input/frame.pdb", "input/traj.nc"]);
    expect(p.engine).toBe("AMBER");
    expect(roles(p)).toEqual({ "topology.prmtop": "topology", "frame.pdb": "coordinates", "traj.nc": "not needed" });
  });

  it("GROMACS .top with includes and .gro coordinates", () => {
    const p = loadingPicture(info("gromacs_top_gro", ["/app/runs/x/input/topol.top"]),
      ["input/topol.top", "input/protein.itp", "input/conf.gro", "input/run.zip"]);
    expect(roles(p)).toEqual({
      "topol.top": "topology", "protein.itp": "topology include", "conf.gro": "coordinates", "run.zip": "archive",
    });
  });

  it("a .tpr alone carries both", () => {
    const p = loadingPicture(info("gromacs_tpr", ["/app/runs/x/input/topology.tpr"]), ["input/topology.tpr"]);
    expect(roles(p)).toEqual({ "topology.tpr": "structure" });
  });

  it("failed loading and no info", () => {
    expect(loadingPicture(info("charmm_psf_pdb", [], false), ["input/a.psf"]).ok).toBe(false);
    const none = loadingPicture(null, ["input/a.pdb"]);
    expect(none.ok).toBeNull();
    expect(roles(none)).toEqual({ "a.pdb": "not needed" });
  });
});
