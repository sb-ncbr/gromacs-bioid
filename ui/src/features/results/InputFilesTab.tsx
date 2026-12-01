/**
 * Input & parsing (UI pass 2026-12-01): one view of what was uploaded and
 * how it was read: the engine and outcome in one line, then each uploaded
 * file with the part it played (technical/loadingModel.ts), then the
 * strategies tried before the one that worked and any loading warnings.
 */
import React from "react";
import { Alert, AlertDescription, Skeleton, cn } from "@e-infra/design-system";
import { CircleCheck, CircleX, X } from "lucide-react";
import type { LoadingInfoResponse } from "./hooks";
import { deriveInputFiles } from "./utils/input-files";
import { ROLE_TEXT, loadingPicture } from "./technical/loadingModel";

interface InputFilesTabProps {
  loading: LoadingInfoResponse | null;
  inputFiles: Record<string, string> | null;
  files: string[];
}

const InputFilesTab: React.FC<InputFilesTabProps> = ({ loading, inputFiles, files }) => {
  const inputPaths: string[] = inputFiles ? Object.keys(inputFiles) : deriveInputFiles(files);
  const pic = loadingPicture(loading, inputPaths);
  const failedAttempts = loading?.attempts?.filter((a) => a.error && a.error.trim() !== "") ?? [];
  const warnings = Array.isArray(loading?.warnings) ? loading!.warnings : [];

  if (!loading && inputPaths.length === 0) return <Skeleton className="h-24 w-full" />;

  return (
    <div className="space-y-4">
      {loading && (
        <p className="flex items-center gap-2 text-base">
          {pic.ok ? (
            <CircleCheck size={18} className="shrink-0 text-green-700" aria-label="Loaded" />
          ) : (
            <CircleX size={18} className="shrink-0 text-red-600" aria-label="Not loaded" />
          )}
          <span className="text-(--vm-fg)">
            {pic.ok ? "Read as " : "Could not be read"}
            {pic.ok && <span className="font-semibold">{pic.engine ?? "a simulation"}</span>}
            {pic.strategy && (
              <span className="ml-2 font-mono text-xs text-(--vm-muted)">{pic.strategy}</span>
            )}
          </span>
        </p>
      )}

      {inputPaths.length === 0 ? (
        <p className="text-sm text-(--vm-muted)">No input files recorded.</p>
      ) : (
        <table className="w-full table-fixed text-sm">
          <thead>
            <tr className="border-b border-(--vm-line) text-left text-xs text-(--vm-muted)">
              <th className="py-1.5 pr-3 font-medium">Uploaded file</th>
              <th className="w-56 py-1.5 font-medium">Used as</th>
            </tr>
          </thead>
          <tbody>
            {pic.rows.map((r) => (
              <tr key={r.path} className="border-b border-(--vm-line) last:border-0">
                <td className="truncate py-1.5 pr-3 font-mono text-xs" title={r.path}>
                  {r.name}
                </td>
                <td className={cn("py-1.5", r.role === "not needed" ? "text-(--vm-muted)" : "text-(--vm-fg)")}>
                  {ROLE_TEXT[r.role]}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}

      {failedAttempts.length > 0 && (
        <ul className="space-y-1">
          {failedAttempts.map((a, i) => (
            <li key={i} className="flex items-start gap-2 text-sm text-(--vm-muted)">
              <X size={15} className="mt-0.5 shrink-0 text-red-600" aria-label="Failed" />
              <span>
                {pic.ok ? "Tried first" : "Tried"} <span className="font-mono text-xs">{a.strategy}</span>: {a.error}
              </span>
            </li>
          ))}
        </ul>
      )}

      {warnings.length > 0 && (
        <Alert variant="warning">
          <AlertDescription>
            <ul className="list-disc pl-4">
              {warnings.map((w, i) => (
                <li key={i}>{w}</li>
              ))}
            </ul>
          </AlertDescription>
        </Alert>
      )}

      <p className="text-xs text-(--vm-muted)">The files themselves are in the Downloads tab.</p>
    </div>
  );
};

export default InputFilesTab;
