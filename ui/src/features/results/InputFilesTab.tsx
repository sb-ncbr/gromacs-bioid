import React from "react";
import {
  Alert,
  AlertDescription,
  AlertTitle,
  Badge,
  Card,
  CardContent,
  CardHeader,
  CardTitle,
  Skeleton,
} from "@e-infra/design-system";
import { X } from "lucide-react";
import type { LoadingInfoResponse } from "./hooks";
import { deriveInputFiles } from "./utils/input-files";

interface InputFilesTabProps {
  loading: LoadingInfoResponse | null;
  inputFiles: Record<string, string> | null;
  files: string[];
}

const InputFilesTab: React.FC<InputFilesTabProps> = ({ loading, inputFiles, files }) => {
  // Input file paths: prefer status.pipeline.input_files keys, else derive from files list
  const inputPaths: string[] = inputFiles
    ? Object.keys(inputFiles)
    : deriveInputFiles(files);

  // Attempts: only show those with a non-empty error message
  const failedAttempts = loading?.attempts?.filter((a) => a.error && a.error.trim() !== "") ?? [];

  return (
    <div className="space-y-4">
      {/* Input files: what was read, and as what. Downloads live in the Downloads tab. */}
      <Card>
        <CardHeader>
          <CardTitle>Input files</CardTitle>
        </CardHeader>
        <CardContent>
          {inputPaths.length === 0 ? (
            <p className="text-sm text-text-muted">No input files recorded.</p>
          ) : (
            <ul className="space-y-1.5">
              {inputPaths.map((path) => (
                <li key={path} className="flex flex-wrap items-center gap-2 text-sm">
                  <span className="font-mono text-xs [overflow-wrap:anywhere]">{path}</span>
                  {inputFiles?.[path] && <Badge variant="outline">{inputFiles[path]}</Badge>}
                </li>
              ))}
            </ul>
          )}
          <p className="mt-2 text-xs text-text-muted">Download the files from the Downloads tab.</p>
        </CardContent>
      </Card>

      {/* Loading strategy card + attempts */}
      <Card>
        <CardHeader>
          <CardTitle>Loading strategy</CardTitle>
        </CardHeader>
        <CardContent className="space-y-3">
          {loading ? (
            <>
              {loading.success ? (
                <p className="text-base font-semibold text-green-700">
                  Loaded successfully with {loading.final_strategy ?? loading.selected_strategy ?? "unknown strategy"}
                </p>
              ) : (
                <div className="flex flex-wrap items-center gap-2 text-sm">
                  <span className="font-medium text-text-heading">
                    Strategy: {loading.final_strategy ?? loading.selected_strategy ?? "—"}
                  </span>
                  <Badge className="border-transparent bg-red-100 text-red-800">Load failed</Badge>
                </div>
              )}
              {loading.input_kind && (
                <Badge variant="outline">{loading.input_kind}</Badge>
              )}
              {loading.topology_files && loading.topology_files.length > 0 && (
                <p className="text-xs text-text-muted">
                  Topology files: {loading.topology_files.join(", ")}
                </p>
              )}
              {failedAttempts.length > 0 && (
                <div>
                  <h4 className="mb-1 text-xs font-semibold uppercase tracking-wide text-text-muted">
                    Attempts
                  </h4>
                  <ul className="space-y-1">
                    {failedAttempts.map((a, i) => (
                      <li key={i} className="flex items-start gap-2 text-sm text-text-muted">
                        <X size={15} className="mt-0.5 shrink-0 text-red-600" aria-label="Failed" />
                        <span>
                          Tried <span className="font-mono text-xs">{a.strategy}</span>: {a.error}
                        </span>
                      </li>
                    ))}
                  </ul>
                </div>
              )}
              {Array.isArray(loading.warnings) && loading.warnings.length > 0 && (
                <Alert variant="warning">
                  <AlertTitle>Loading warnings</AlertTitle>
                  <AlertDescription>
                    <ul className="list-disc pl-4">
                      {loading.warnings.map((w, i) => (
                        <li key={i}>{w}</li>
                      ))}
                    </ul>
                  </AlertDescription>
                </Alert>
              )}
            </>
          ) : (
            <Skeleton className="h-16 w-full" />
          )}
        </CardContent>
      </Card>
    </div>
  );
};

export default InputFilesTab;
