import React, { useMemo, useState } from "react";
import {
  Card,
  CardContent,
  Collapsible,
  CollapsibleContent,
  CollapsibleTrigger,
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
import { ChevronDown, Info } from "lucide-react";
import { cn } from "@e-infra/design-system";
import type { components } from "../../lib/api/types";
import { resolveHitUrl } from "./utils";
import { HeadLabel } from "../../components/InfoTip";
import { TablePager, pageOf } from "../../components/TablePager";
import { SortableHead, useSort, type SortColumn } from "../../components/SortableHead";
import type { HelpKey } from "../../lib/help";

type IdentifierHit = components["schemas"]["IdentifierHit"];
type IdentifiersResponse = components["schemas"]["IdentifiersResponse"];
type ResolverErrorItem = components["schemas"]["ResolverErrorItem"];

interface IdentifiersTabProps {
  segment: string;
  /** Readable molecule name (identified name, or "unidentified: <name>"). */
  segmentLabel?: string;
  /** Omit to hide the picker (the Technical details tab has its own). */
  onSegmentChange?: (segment: string) => void;
  segments: string[];
  identifiers: IdentifiersResponse | null;
}

/** Sortable columns: scores best-first high, the e-value best-first low. */
const SORT_COLUMNS: Record<string, SortColumn<IdentifierHit>> = {
  identifier: { value: (h) => h.identifier, firstDir: "asc" },
  type: { value: (h) => h.ident_type, firstDir: "asc" },
  hitType: { value: (h) => h.hit_type, firstDir: "asc" },
  resolver: { value: (h) => h.resolver_name, firstDir: "asc" },
  score: { value: (h) => h.score },
  evalue: { value: (h) => h.evalue, firstDir: "asc" },
  bit_score: { value: (h) => h.bit_score },
  identity_percent: { value: (h) => h.identity_percent },
  coverage_percent: { value: (h) => h.coverage_percent },
};

const METRIC_KEYS: { key: keyof IdentifierHit; label: string; help: HelpKey }[] = [
  { key: "score", label: "Score", help: "score" },
  { key: "evalue", label: "E-value", help: "evalue" },
  { key: "bit_score", label: "Bit Score", help: "bitScore" },
  { key: "identity_percent", label: "Identity %", help: "identityPct" },
  { key: "coverage_percent", label: "Coverage %", help: "coveragePct" },
];

function formatMetric(value: number | null | undefined): string {
  if (value == null) return "—";
  if (value < 0.01 && value > 0) return value.toExponential(2);
  return value.toFixed(value < 10 ? 2 : 1);
}

const IdentifiersTab: React.FC<IdentifiersTabProps> = ({
  segment,
  onSegmentChange,
  segments,
  identifiers,
}) => {
  const options = segments.length > 0 ? segments : [segment];
  const hits: IdentifierHit[] = useMemo(
    () => identifiers?.hits ?? [],
    [identifiers],
  );
  // the page belongs to its molecule: another molecule starts at page 1
  const [pageAt, setPageAt] = useState({ segment, page: 0 });
  const [resolversOpen, setResolversOpen] = useState(false);
  const page = pageAt.segment === segment ? pageAt.page : 0;
  const setPage = (p: number) => setPageAt({ segment, page: p });
  const { sorted, sort, toggle } = useSort(hits, SORT_COLUMNS, segment);
  const onSort = (key: string) => { toggle(key); setPage(0); };
  const paged = pageOf(sorted, page);
  const attemptedResolvers: string[] = useMemo(
    () => identifiers?.attempted_resolvers ?? [],
    [identifiers],
  );
  const failedResolvers: ResolverErrorItem[] = useMemo(
    () => identifiers?.failed_resolvers ?? [],
    [identifiers],
  );

  // Determine which metric columns have at least one non-null value
  const visibleMetrics = useMemo(() => {
    return METRIC_KEYS.filter((m) => hits.some((h) => h[m.key] != null));
  }, [hits]);

  // Build map of failed resolver messages for tooltips
  const failedMap = useMemo(() => {
    const map = new Map<string, string[]>();
    for (const f of failedResolvers) {
      const existing = map.get(f.resolver_name) ?? [];
      existing.push(f.message);
      map.set(f.resolver_name, existing);
    }
    return map;
  }, [failedResolvers]);

  const allResolverNames = useMemo(() => {
    const set = new Set<string>(attemptedResolvers);
    for (const f of failedResolvers) set.add(f.resolver_name);
    return Array.from(set);
  }, [attemptedResolvers, failedResolvers]);

  return (
    <TooltipProvider delayDuration={150}>
      <Card>
        <CardContent className="space-y-4">
          {/* Segment select */}
          {onSegmentChange && (
          <div className="flex flex-wrap gap-1.5" role="listbox" aria-label="Identifier segment">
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

          {/* Databases searched (folded; failed ones counted in the summary) */}
          {allResolverNames.length > 0 && (
            <Collapsible open={resolversOpen} onOpenChange={setResolversOpen}>
              <CollapsibleTrigger className="inline-flex items-center gap-1 text-sm text-text-muted hover:text-text">
                <ChevronDown size={14} aria-hidden className={cn("transition-transform", resolversOpen && "rotate-180")} />
                {allResolverNames.length} searches
                {failedMap.size > 0 && <span className="text-red-700">{`, ${failedMap.size} failed`}</span>}
              </CollapsibleTrigger>
              <CollapsibleContent className="mt-2 flex flex-wrap gap-1.5">
                {allResolverNames.map((name) => {
                  const failures = failedMap.get(name);
                  const isFailed = failures !== undefined && failures.length > 0;
                  const chip = (
                    <span
                      className={cn(
                        "inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-xs",
                        isFailed
                          ? "bg-red-100 text-red-800"
                          : "bg-gray-100 text-gray-600",
                      )}
                    >
                      {name}
                      {isFailed && <Info size={11} aria-hidden />}
                    </span>
                  );
                  return isFailed ? (
                    <Tooltip key={name}>
                      <TooltipTrigger asChild>
                        <span className="cursor-help">{chip}</span>
                      </TooltipTrigger>
                      <TooltipContent>
                        <div className="space-y-1 max-w-xs">
                          <p className="font-semibold text-xs">Failure details:</p>
                          {failures!.map((msg, i) => (
                            <p key={i} className="text-xs text-background/85">{msg}</p>
                          ))}
                        </div>
                      </TooltipContent>
                    </Tooltip>
                  ) : (
                    <span key={name}>{chip}</span>
                  );
                })}
              </CollapsibleContent>
            </Collapsible>
          )}

          {/* Hits table */}
          {identifiers === null ? (
            <Skeleton className="h-32 w-full" />
          ) : hits.length === 0 ? (
            <p className="text-sm text-text-muted">No search hits for this molecule.</p>
          ) : (
            <div className="space-y-2">
            <div className="max-h-[36rem] overflow-auto rounded-md border border-(--vm-line)">
              <Table>
                <TableHeader className="sticky top-0 z-10 bg-(--vm-surface-2)">
                  <TableRow>
                    <TableHead className="w-12 text-right">#</TableHead>
                    <SortableHead column="identifier" sort={sort} onSort={onSort}><HeadLabel topic="entry">Identifier</HeadLabel></SortableHead>
                    <SortableHead column="type" sort={sort} onSort={onSort}><HeadLabel topic="identifierType">Type</HeadLabel></SortableHead>
                    <SortableHead column="hitType" sort={sort} onSort={onSort}><HeadLabel topic="hitType">Hit Type</HeadLabel></SortableHead>
                    <SortableHead column="resolver" sort={sort} onSort={onSort}><HeadLabel topic="resolver">Resolver</HeadLabel></SortableHead>
                    {visibleMetrics.map((m) => (
                      <SortableHead key={m.key as string} column={m.key as string} sort={sort} onSort={onSort}>
                        <HeadLabel topic={m.help}>{m.label}</HeadLabel>
                      </SortableHead>
                    ))}
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {paged.rows.map(({ row: hit, rank }) => {
                    const url = resolveHitUrl(hit);
                    return (
                      <TableRow key={`${hit.identifier}-${rank}`}>
                        <TableCell className="text-right tabular-nums text-(--vm-muted)">{rank}</TableCell>
                        <TableCell>
                          {url ? (
                            <a
                              href={url}
                              target="_blank"
                              rel="noopener noreferrer"
                              className="text-[#2E7D32] hover:underline"
                            >
                              {hit.identifier}
                            </a>
                          ) : (
                            <span>{hit.identifier}</span>
                          )}
                        </TableCell>
                        <TableCell>
                          <span className="text-xs text-gray-500">{hit.ident_type}</span>
                        </TableCell>
                        <TableCell>
                          <span className="text-xs">{hit.hit_type}</span>
                        </TableCell>
                        <TableCell>
                          <Tooltip>
                            <TooltipTrigger asChild>
                              <span className="inline-flex items-center gap-1 cursor-help">
                                {hit.resolver_name}
                                <Info size={12} className="text-gray-400" aria-hidden />
                              </span>
                            </TooltipTrigger>
                            <TooltipContent>
                              <div className="space-y-0.5 text-xs">
                                <p><strong>Resolver:</strong> {hit.resolver_name}</p>
                                <p><strong>Hit type:</strong> {hit.hit_type}</p>
                                <p><strong>Segment:</strong> {hit.segment ?? segment}</p>
                                {hit.database_url && (
                                  <p>
                                    <a href={hit.database_url} target="_blank" rel="noopener noreferrer" className="text-[#2E7D32] underline">
                                      Database link
                                    </a>
                                  </p>
                                )}
                              </div>
                            </TooltipContent>
                          </Tooltip>
                        </TableCell>
                        {visibleMetrics.map((m) => (
                          <TableCell key={m.key as string} className="tabular-nums">
                            {formatMetric(hit[m.key] as number | null | undefined)}
                          </TableCell>
                        ))}
                      </TableRow>
                    );
                  })}
                </TableBody>
              </Table>
            </div>
            <TablePager total={hits.length} page={page} onPage={setPage} />
            </div>
          )}
        </CardContent>
      </Card>
    </TooltipProvider>
  );
};

export default IdentifiersTab;
