/**
 * Run diagnostics (UI pass 2026-12-01): how the run went, in four plain
 * parts. Timings: one row per step with a bar scaled to the longest step.
 * Messages: the run's warnings and errors (moved here from Technical
 * details). Settings used: the preset, then each settings category,
 * expandable. Logs.
 */
import type { ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import { Collapsible, CollapsibleContent, CollapsibleTrigger, cn } from "@e-infra/design-system";
import { ChevronRight, FileText } from "lucide-react";
import { useState } from "react";
import { api, endpoints } from "../../../lib/api/client";
import { parseConfigOptions, type RunConfig } from "../../frontpage/config";
import type { RunStatusResponse } from "../hooks";
import type { Stage } from "../viewmodel/types";
import { STAGE_TASKS } from "../viewmodel/steps";
import { humanDuration } from "../status/stripModel";
import WarningsPanel from "../WarningsPanel";
import { settingsSummary } from "./settingsModel";

function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="space-y-2">
      <h3 className="text-lg font-semibold text-(--vm-fg)">{title}</h3>
      {children}
    </section>
  );
}

function Timings({ stages, elapsedS, partialStages }: { stages: Stage[]; elapsedS: number | null; partialStages: string[] }) {
  const shown = stages.filter((s) => s.status !== "waiting");
  const longest = Math.max(1, ...shown.map((s) => s.duration_s ?? 0));
  if (shown.length === 0) return <p className="text-sm text-(--vm-muted)">No step timings were recorded.</p>;
  return (
    <div className="space-y-2">
      {elapsedS != null && (
        <p className="text-sm text-(--vm-fg-2)">
          Took <span className="font-semibold text-(--vm-fg)">{humanDuration(elapsedS)}</span> in all.
        </p>
      )}
      <dl className="grid max-w-2xl grid-cols-[max-content_1fr_max-content] items-center gap-x-3 gap-y-1.5 text-sm">
        {shown.map((s) => {
          const timeLimit = STAGE_TASKS[s.key].some((t) => partialStages.includes(t));
          const width = s.duration_s != null ? Math.max(1, (100 * s.duration_s) / longest) : 0;
          return (
            <div key={s.key} className="contents">
              <dt className="text-(--vm-fg-2)">{s.label}</dt>
              <dd className="h-2 rounded-full bg-(--vm-surface-2)">
                <div
                  className={cn(
                    "h-2 rounded-full",
                    s.status === "failed" ? "bg-red-500" : timeLimit ? "bg-amber-500" : "bg-(--vm-accent)",
                  )}
                  style={{ width: `${width}%` }}
                />
              </dd>
              <dd className="text-right tabular-nums text-(--vm-fg)">
                {s.duration_s != null ? humanDuration(s.duration_s) : "—"}
                {s.status === "failed" && <span className="ml-1.5 text-xs text-red-700">failed</span>}
                {timeLimit && <span className="ml-1.5 text-xs text-amber-700">time limit</span>}
              </dd>
            </div>
          );
        })}
      </dl>
    </div>
  );
}

function Category({ title, rows }: { title: string; rows: { label: string; value: string }[] }) {
  const [open, setOpen] = useState(false);
  return (
    <Collapsible open={open} onOpenChange={setOpen}>
      <CollapsibleTrigger className="flex w-full items-center gap-1.5 py-1.5 text-left text-sm text-(--vm-fg) hover:text-(--vm-accent)">
        <ChevronRight size={14} aria-hidden className={cn("shrink-0 transition-transform", open && "rotate-90")} />
        <span className="font-medium">{title}</span>
        <span className="text-xs text-(--vm-muted)">{rows.length} {rows.length === 1 ? "setting" : "settings"}</span>
      </CollapsibleTrigger>
      <CollapsibleContent>
        <dl className="mb-2 ml-5 grid max-w-xl grid-cols-[1fr_auto] gap-x-6 gap-y-0.5 text-sm">
          {rows.map((r) => (
            <div key={r.label} className="contents">
              <dt className="text-(--vm-fg-2)">{r.label}</dt>
              <dd className="text-right tabular-nums text-(--vm-fg)">{r.value}</dd>
            </div>
          ))}
        </dl>
      </CollapsibleContent>
    </Collapsible>
  );
}

function SettingsUsed({ status }: { status: RunStatusResponse | null }) {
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
    <div className="space-y-1">
      <p className="text-sm text-(--vm-fg-2)">
        Preset <span className="font-semibold text-(--vm-fg)">{s.presetTitle}</span>
      </p>
      <div className="divide-y divide-(--vm-line)">
        {s.sections.map((sec) => (
          <Category key={sec.section} title={sec.section} rows={sec.rows} />
        ))}
      </div>
    </div>
  );
}

export function RunDiagnostics({
  runId,
  status,
  stages,
  elapsedS,
  partialStages,
  moleculeLabels,
}: {
  runId: string;
  status: RunStatusResponse | null;
  stages: Stage[];
  elapsedS: number | null;
  partialStages: string[];
  /** Molecule names as the Technical details picker shows them (for Messages). */
  moleculeLabels: Map<string, string>;
}) {
  return (
    <div className="space-y-8">
      <Section title="Timings">
        <Timings stages={stages} elapsedS={elapsedS} partialStages={partialStages} />
      </Section>
      <Section title="Messages">
        <WarningsPanel
          warnings={status?.warnings ?? []}
          criticalErrors={status?.critical_errors ?? []}
          moleculeLabels={moleculeLabels}
        />
      </Section>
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
