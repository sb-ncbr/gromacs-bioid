/**
 * Messages (UI pass 2026-12-01): compact lines instead of alert boxes, in two
 * parts: what affects the whole run, and what concerns one molecule (a
 * message whose details name a segment), under the molecule's name as the
 * picker shows it. The same message repeated for one molecule and the same
 * database is one line with a count; its texts are in the details.
 */
import React, { useMemo } from "react";
import { cn } from "@e-infra/design-system";
import { CircleAlert, Info, TriangleAlert } from "lucide-react";
import type { components } from "../../lib/api/types";
import { buildIssueCopy } from "./utils/issue-copy";

type WarningItem = components["schemas"]["WarningItem"];
type ErrorItem = components["schemas"]["ErrorItem"];

interface Issue {
  code: string;
  message: string;
  details?: Record<string, unknown> | null;
  critical: boolean;
}

interface Line {
  key: string;
  issue: Issue;
  count: number;
  messages: string[];
  severity: "critical" | "warning" | "info";
}

const ICON = {
  critical: { Icon: CircleAlert, cls: "text-red-600" },
  warning: { Icon: TriangleAlert, cls: "text-amber-600" },
  info: { Icon: Info, cls: "text-(--vm-muted)" },
} as const;

const RANK = { critical: 0, warning: 1, info: 2 } as const;

function lines(issues: Issue[]): Line[] {
  const byKey = new Map<string, Line>();
  for (const it of issues) {
    // one line per message and database (a failed search names its service)
    const service = typeof it.details?.service === "string" ? it.details.service.replace(/@sim$/, "") : "";
    const key = `${it.critical ? "!" : ""}${it.code}|${service}`;
    const line = byKey.get(key);
    if (line) {
      line.count += 1;
      if (it.message && !line.messages.includes(it.message)) line.messages.push(it.message);
      continue;
    }
    const sev = buildIssueCopy(it.code, it.message, it.details, it.critical).severity;
    const severity: Line["severity"] = sev === "critical" || sev === "info" ? sev : "warning";
    byKey.set(key, { key, issue: it, count: 1, messages: it.message ? [it.message] : [], severity });
  }
  return [...byKey.values()].sort((a, b) => RANK[a.severity] - RANK[b.severity]);
}

function MessageLine({ line }: { line: Line }) {
  const { issue } = line;
  const copy = buildIssueCopy(issue.code, issue.message, issue.details, issue.critical);
  const { Icon, cls } = ICON[line.severity];
  const more = [copy.action, copy.detailsLine].filter(Boolean) as string[];
  const technical = line.count > 1 ? line.messages.join("\n") : copy.technical;
  return (
    <li className="flex items-start gap-2 py-1.5">
      <Icon size={15} className={cn("mt-0.5 shrink-0", cls)} aria-label={line.severity} />
      <div className="min-w-0 flex-1 text-sm">
        <p className="text-(--vm-fg)">
          <span className="font-medium">{copy.title}</span>
          {line.count > 1 && <span className="ml-1.5 text-xs text-(--vm-muted) tabular-nums">×{line.count}</span>}
          {copy.what && <span className="text-(--vm-fg-2)"> · {copy.what}</span>}
        </p>
        {(more.length > 0 || technical || issue.code) && (
          <details className="text-xs text-(--vm-muted)">
            <summary className="cursor-pointer select-none hover:text-(--vm-fg)">details</summary>
            <div className="mt-1 space-y-1 border-l border-(--vm-line) pl-2">
              {more.map((m) => <p key={m}>{m}</p>)}
              {technical && <pre className="whitespace-pre-wrap font-mono">{technical}</pre>}
              <p className="font-mono">{issue.code || "unknown"}</p>
            </div>
          </details>
        )}
      </div>
    </li>
  );
}

function Section({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <section className="space-y-1">
      <h4 className="text-xs font-semibold uppercase tracking-wide text-(--vm-muted)">{title}</h4>
      {children}
    </section>
  );
}

const WarningsPanel: React.FC<{
  warnings?: WarningItem[] | null;
  criticalErrors?: ErrorItem[] | null;
  /** Molecule names as the picker shows them, by segment id. */
  moleculeLabels?: Map<string, string>;
}> = ({ warnings, criticalErrors, moleculeLabels }) => {
  const { run, perMolecule } = useMemo(() => {
    const all: Issue[] = [
      ...(Array.isArray(warnings) ? warnings : []).map((w) => ({
        code: w.code, message: w.message, details: w.details as Record<string, unknown> | null, critical: false,
      })),
      ...(Array.isArray(criticalErrors) ? criticalErrors : []).map((e) => ({
        code: e.code, message: e.message, details: e.details as Record<string, unknown> | null, critical: true,
      })),
    ];
    const bySegment = new Map<string, Issue[]>();
    const whole: Issue[] = [];
    for (const it of all) {
      const seg = it.details?.segment;
      if (typeof seg === "string" && seg) {
        bySegment.set(seg, [...(bySegment.get(seg) ?? []), it]);
      } else {
        whole.push(it);
      }
    }
    return {
      run: lines(whole),
      perMolecule: [...bySegment.entries()]
        .map(([seg, items]) => ({ seg, label: moleculeLabels?.get(seg) ?? seg, lines: lines(items) }))
        .sort((a, b) => a.label.localeCompare(b.label)),
    };
  }, [warnings, criticalErrors, moleculeLabels]);

  if (run.length === 0 && perMolecule.length === 0) {
    return <p className="text-sm text-(--vm-muted)">No warnings or errors were recorded for this run.</p>;
  }

  return (
    <div className="space-y-5">
      {run.length > 0 && (
        <Section title="Affects the whole run">
          <ul className="divide-y divide-(--vm-line)">
            {run.map((l) => <MessageLine key={l.key} line={l} />)}
          </ul>
        </Section>
      )}
      {perMolecule.length > 0 && (
        <Section title="Per molecule">
          <div className="space-y-3">
            {perMolecule.map((m) => (
              <div key={m.seg}>
                <p className="text-sm font-medium text-(--vm-fg)">{m.label}</p>
                <ul className="ml-1 divide-y divide-(--vm-line)">
                  {m.lines.map((l) => <MessageLine key={l.key} line={l} />)}
                </ul>
              </div>
            ))}
          </div>
        </Section>
      )}
    </div>
  );
};

export default WarningsPanel;
