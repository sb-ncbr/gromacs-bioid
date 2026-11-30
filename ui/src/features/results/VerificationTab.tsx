import React, { useState } from "react";
import {
  Button,
  Card,
  CardContent,
  CardHeader,
  CardTitle,
  Skeleton,
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
  Tooltip,
  TooltipContent,
  TooltipProvider,
  TooltipTrigger,
} from "@e-infra/design-system";
import { Check, Info, X } from "lucide-react";
import { cn } from "@e-infra/design-system";
import {
  buildDownloadBlob,
  confidenceBreakdown,
  downloadBlob,
  exportFilename,
  hitsToJson,
  hitsToTsv,
  presentHits,
  resolveHitUrl,
  truncateName,
  type VerifiedHit,
} from "./utils";
import type { VerificationResponse } from "./hooks";
import { HeadLabel } from "../../components/InfoTip";
import { TablePager, pageOf } from "../../components/TablePager";

interface VerificationTabProps {
  segment: string;
  /** Readable molecule name (identified name, or "unidentified: <name>"). */
  segmentLabel?: string;
  verification: VerificationResponse | null;
  onJumpToIdentifiers: () => void;
  segments?: string[];
  onSegmentChange?: (segment: string) => void;
}

function pct(v: number | null | undefined): string {
  if (v == null || Number.isNaN(v)) return "\u2014";
  return `${(Math.round(v * 10) / 10).toFixed(1)}%`;
}

const VerificationTab: React.FC<VerificationTabProps> = ({
  segment,
  segmentLabel,
  verification,
  onJumpToIdentifiers,
  segments,
  onSegmentChange,
}) => {
  // Fidelity-first: presentHits preserves the server's stored order (no re-sort).
  const hits: VerifiedHit[] = presentHits(verification?.hits);
  // the page belongs to its molecule: another molecule starts at page 1
  const [pageAt, setPageAt] = useState({ segment, page: 0 });
  const page = pageAt.segment === segment ? pageAt.page : 0;
  const setPage = (p: number) => setPageAt({ segment, page: p });
  const paged = pageOf(hits, page);
  // Same molecule picker as Signatures/Identifiers tabs (segment query param).
  const options = (segments && segments.length > 0) ? segments : [segment];

  const doExport = (fmt: "tsv" | "json") => {
    const content = fmt === "tsv" ? hitsToTsv(hits) : hitsToJson(hits);
    const mime = fmt === "tsv" ? "text/tab-separated-values" : "application/json";
    downloadBlob(buildDownloadBlob(content, mime), exportFilename(segment, fmt));
  };

  return (
    <TooltipProvider delayDuration={150}>
      <Card>
        <CardHeader>
          <div className="flex flex-wrap items-center justify-between gap-2">
            <CardTitle>Verification</CardTitle>
            <span className="text-xs text-text-muted">{segmentLabel ?? `segment ${segment}`}</span>
          </div>
        </CardHeader>
        <CardContent className="space-y-4">
          {onSegmentChange && (
            <div className="flex flex-wrap gap-1.5" role="listbox" aria-label="Verification segment">
              {options.map((s) => (
                <button
                  key={s}
                  type="button"
                  onClick={() => onSegmentChange(s)}
                  className={cn(
                    "rounded-md border px-2.5 py-1 text-xs transition-colors",
                    s === segment
                      ? "border-[#2E7D32] bg-[#2E7D32]/10 font-medium text-[#1b5e20]"
                      : "border-gray-200 bg-white text-gray-600 hover:bg-gray-50",
                  )}
                >
                  {s}
                </button>
              ))}
            </div>
          )}
          {verification === null ? (
            <Skeleton className="h-40 w-full" />
          ) : hits.length === 0 ? (
            <p className="text-sm text-text-muted">
              No verification results recorded for {segmentLabel ?? `segment ${segment}`}.
            </p>
          ) : (
            <div className="space-y-2">
            <div className="max-h-[36rem] overflow-auto rounded-md border border-(--vm-line)">
              <Table>
                <TableHeader className="sticky top-0 z-10 bg-(--vm-surface-2)">
                  <TableRow>
                    <TableHead className="w-12 text-right">#</TableHead>
                    <TableHead className="w-28"><HeadLabel topic="verified">Verified</HeadLabel></TableHead>
                    <TableHead><HeadLabel topic="whatItIs">Name</HeadLabel></TableHead>
                    <TableHead><HeadLabel topic="entry">Identifier</HeadLabel></TableHead>
                    <TableHead><HeadLabel topic="identifierType">Type</HeadLabel></TableHead>
                    <TableHead><HeadLabel topic="similarity">Similarity</HeadLabel></TableHead>
                    <TableHead className="w-40"><HeadLabel topic="confidence">Confidence</HeadLabel></TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {paged.rows.map((h, j) => {
                    const i = paged.offset + j;
                    const url = resolveHitUrl(h);
                    const name = h.name ?? h.identifier;
                    return (
                      <TableRow key={`${h.identifier}-${i}`}>
                        <TableCell className="text-right tabular-nums text-(--vm-muted)">{i + 1}</TableCell>
                        <TableCell>
                          <span className="inline-flex items-center gap-1">
                            {h.is_verified ? (
                              <span className="inline-flex items-center gap-1 text-green-700">
                                <Check size={15} aria-label="Verified" /> Verified
                              </span>
                            ) : (
                              <span className="inline-flex items-center gap-1 text-red-700">
                                <X size={15} aria-label="Rejected" /> Rejected
                                {h.rejection_reason && (
                                  <Tooltip>
                                    <TooltipTrigger asChild>
                                      <Info size={13} className="cursor-help text-gray-400" />
                                    </TooltipTrigger>
                                    <TooltipContent>Rejected: {h.rejection_reason}</TooltipContent>
                                  </Tooltip>
                                )}
                              </span>
                            )}
                          </span>
                        </TableCell>
                        <TableCell>
                          <Tooltip>
                            <TooltipTrigger asChild>
                              <span className="inline-block max-w-[14rem] truncate align-middle">
                                {truncateName(name)}
                              </span>
                            </TooltipTrigger>
                            <TooltipContent>{name}</TooltipContent>
                          </Tooltip>
                        </TableCell>
                        <TableCell>
                          {url ? (
                            <a
                              href={url}
                              target="_blank"
                              rel="noopener noreferrer"
                              className="text-[#2E7D32] hover:underline"
                            >
                              {h.identifier}
                            </a>
                          ) : (
                            <span>{h.identifier}</span>
                          )}
                        </TableCell>
                        <TableCell>
                          <span className="text-xs text-gray-500">{h.ident_type}</span>
                        </TableCell>
                        <TableCell className="tabular-nums">{pct(h.similarity_score)}</TableCell>
                        <TableCell className="tabular-nums">
                          <span className="inline-flex items-center gap-2">
                            <Tooltip>
                              <TooltipTrigger asChild>
                                <span className="text-sm tabular-nums">{pct(h.final_confidence)}</span>
                              </TooltipTrigger>
                              <TooltipContent>
                                <span className="font-mono text-xs">
                                  {confidenceBreakdown(h) || "legacy row (pre-v3.142)"}
                                </span>
                              </TooltipContent>
                            </Tooltip>
                          </span>
                        </TableCell>
                      </TableRow>
                    );
                  })}
                </TableBody>
              </Table>
            </div>
            <TablePager total={hits.length} page={page} onPage={setPage} />
            </div>
          )}

          {hits.length > 0 && (
            <div className="flex gap-2">
              <Button size="sm" variant="outline" onClick={() => doExport("tsv")}>
                Export TSV
              </Button>
              <Button size="sm" variant="outline" onClick={() => doExport("json")}>
                Export JSON
              </Button>
              <Button size="sm" variant="ghost" onClick={onJumpToIdentifiers}>
                View all identifiers
              </Button>
            </div>
          )}
        </CardContent>
      </Card>
    </TooltipProvider>
  );
};

export default VerificationTab;
