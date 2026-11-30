/**
 * Run diagnostics (UI pass 2026-11-30): how the run went, once it is over.
 * The progress strip (with its step timings and notes) moves here from the
 * top of the page when the run finishes; then the settings the run used —
 * the one configuration summary of a finished run — and the logs.
 */
import type { ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import { Collapsible, CollapsibleContent, CollapsibleTrigger, cn } from "@e-infra/design-system";
import { ChevronDown, FileText } from "lucide-react";
import { useState } from "react";
import { api, endpoints } from "../../../lib/api/client";
import { parseConfigOptions, type RunConfig } from "../../frontpage/config";
import type { RunStatusResponse } from "../hooks";
import { settingsSummary } from "./settingsModel";

function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="space-y-2">
      <h3 className="text-lg font-semibold text-(--vm-fg)">{title}</h3>
      {children}
    </section>
  );
}

function SettingsUsed({ status }: { status: RunStatusResponse | null }) {
  const [open, setOpen] = useState(false);
  const optionsQ = useQuery({
    queryKey: ["configOptions"],
    queryFn: async () => parseConfigOptions(await api.get<unknown>(endpoints.configOptions)),
    staleTime: Infinity,
  });
  const s = settingsSummary((status?.config ?? null) as RunConfig | null, status?.preset, optionsQ.data);
  if (!s) {
    return <p className="text-sm text-(--vm-muted)">This run's settings are not available.</p>;
  }
  return (
    <div className="space-y-2">
      <dl className="grid grid-cols-[max-content_1fr] gap-x-6 gap-y-1 text-sm">
        <dt className="text-(--vm-muted)">Preset</dt>
        <dd className="font-medium text-(--vm-fg)">{s.presetTitle}</dd>
        <dt className="text-(--vm-muted)">Differs from today's {s.presetTitle}</dt>
        <dd className="text-(--vm-fg)">
          {s.changed.length === 0 ? (
            "nothing"
          ) : (
            <ul className="space-y-0.5">
              {s.changed.map((r) => (
                <li key={r.label}>
                  {r.label}: <span className="font-medium">{r.value}</span>
                </li>
              ))}
            </ul>
          )}
        </dd>
      </dl>
      {s.changed.length > 0 && (
        <p className="text-xs text-(--vm-muted)">
          Either chosen at submission or the preset changed since this run: BioID's defaults are updated over time.
        </p>
      )}
      <Collapsible open={open} onOpenChange={setOpen}>
        <CollapsibleTrigger className="inline-flex items-center gap-1 text-sm text-(--vm-accent) hover:underline">
          All settings
          <ChevronDown size={14} aria-hidden className={cn("transition-transform", open && "rotate-180")} />
        </CollapsibleTrigger>
        <CollapsibleContent className="mt-2 grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
          {s.sections.map((sec) => (
            <div key={sec.section} className="rounded-md border border-(--vm-line) p-3">
              <h4 className="mb-1.5 text-sm font-semibold text-(--vm-fg)">{sec.section}</h4>
              <dl className="grid grid-cols-[1fr_auto] gap-x-3 gap-y-0.5 text-sm">
                {sec.rows.map((r) => (
                  <div key={r.label} className="contents">
                    <dt className="text-(--vm-fg-2)">{r.label}</dt>
                    <dd className="text-right tabular-nums text-(--vm-fg)">{r.value}</dd>
                  </div>
                ))}
              </dl>
            </div>
          ))}
        </CollapsibleContent>
      </Collapsible>
    </div>
  );
}

export function RunDiagnostics({
  runId,
  status,
  progress,
}: {
  runId: string;
  status: RunStatusResponse | null;
  /** The progress strip; absent while the run is live (it is at the top then). */
  progress: ReactNode | null;
}) {
  return (
    <div className="space-y-8">
      {progress && <Section title="Progress">{progress}</Section>}
      <Section title="Settings used">
        <SettingsUsed status={status} />
      </Section>
      <Section title="Logs">
        <div className="flex flex-wrap gap-4">
          {[
            { type: "normal", label: "Run log" },
            { type: "debug", label: "Detailed log (for reporting a problem)" },
          ].map(({ type, label }) => (
            <a
              key={type}
              href={`${endpoints.runLogs(runId)}?type=${type}`}
              target="_blank"
              rel="noopener noreferrer"
              className="inline-flex items-center gap-1.5 text-sm text-(--vm-accent) hover:underline"
            >
              <FileText size={14} aria-hidden />
              {label}
            </a>
          ))}
        </div>
      </Section>
    </div>
  );
}

export default RunDiagnostics;
