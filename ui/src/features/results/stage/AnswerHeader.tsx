/**
 * Answer header — the top of the stage card (SPEC.md §3.5a).
 * Eyebrow · identified-name title · best-match/same-as line · confidence badge.
 */
import { Badge, cn } from "@e-infra/design-system";
import { ExternalLink } from "lucide-react";
import type { Molecule, RunStatus } from "../viewmodel";
import { CONFIDENCE_ICONS, CONFIDENCE_COLOR } from "../list";
import { badgeOf, bestLine, eyebrow, headline, sameAs, type Badge as BadgeModel } from "./stageModel";
import { ReportDialog } from "./ReportDialog";
import { InfoTip } from "../../../components/InfoTip";

export interface AnswerHeaderProps {
  molecule: Molecule;
  molecules: Molecule[];
  runStatus: RunStatus;
  onSelect: (id: string) => void;
}

const BADGE_CLASSES: Record<string, string> = {
  high: "border-(--vm-high) text-(--vm-high)",
  medium: "border-(--vm-medium) text-(--vm-medium)",
  low: "border-(--vm-low) text-(--vm-low)",
  exact: "border-(--vm-high) text-(--vm-high)",
  none: "border-(--vm-none) text-(--vm-none)",
  status: "border-(--vm-info) text-(--vm-info)",
  stopped: "border-(--vm-line) text-(--vm-muted)",
};

/** Badge text while the run is live, by molecule status (follows the list rows). */
const LIVE_BADGE_TEXT: Partial<Record<Molecule["status"], string>> = {
  waiting: "Waiting",
  searching: "Searching databases…",
  searched: "Checking matches…",
};

function ConfBadge({ badge }: { badge: BadgeModel }) {
  const Icon = CONFIDENCE_ICONS[badge.kind === "status" ? "searching" : badge.kind === "stopped" ? "not_searched" : badge.kind];
  const colorClass =
    badge.kind === "status"
      ? "text-(--vm-info)"
      : badge.kind === "stopped"
        ? "text-(--vm-muted)"
        : CONFIDENCE_COLOR[badge.kind as keyof typeof CONFIDENCE_COLOR];
  return (
    <Badge variant="outline" className={cn("gap-1.5 px-3 py-1.5 text-base font-semibold whitespace-nowrap", BADGE_CLASSES[badge.kind])}>
      <Icon size={16} className={cn(colorClass, badge.kind === "status" && "motion-safe:animate-spin")} aria-hidden />
      {badge.text}
    </Badge>
  );
}

const BAR_FILL: Record<string, string> = {
  high: "bg-(--vm-high)",
  medium: "bg-(--vm-medium)",
  low: "bg-(--vm-low)",
};

/** Compact 0–100 bar under the badge; the 50 and 80 ticks are the band edges. */
function ConfidenceBar({ value, kind }: { value: number; kind: string }) {
  const pct = Math.max(0, Math.min(100, value));
  return (
    <div
      className="relative h-1.5 w-40 rounded-full bg-(--vm-progress-track)"
      role="meter"
      aria-valuemin={0}
      aria-valuemax={100}
      aria-valuenow={Math.round(pct)}
      aria-label="Confidence"
    >
      <div className={cn("h-full rounded-full", BAR_FILL[kind] ?? "bg-(--vm-low)")} style={{ width: `${pct}%` }} />
      <span className="absolute top-0 h-full w-px bg-(--vm-surface)" style={{ left: "50%" }} aria-hidden />
      <span className="absolute top-0 h-full w-px bg-(--vm-surface)" style={{ left: "80%" }} aria-hidden />
    </div>
  );
}

export function AnswerHeader({ molecule, molecules, runStatus, onSelect }: AnswerHeaderProps) {
  // A failed or cancelled run still shows the results it got; molecules it
  // never reached read "Not searched".
  const stopped = runStatus === "failed";
  const resolved = runStatus === "finished" || (stopped && molecule.result != null);
  const title = headline(molecule, resolved);
  const best = bestLine(molecule, resolved);
  const siblings = resolved ? sameAs(molecules, molecule.id) : [];
  const badge = badgeOf(molecule, resolved, LIVE_BADGE_TEXT[molecule.status], stopped);
  const shown = siblings.slice(0, 5);
  const extra = siblings.length - shown.length;

  return (
    <div className="flex flex-col gap-3 px-5 pt-5 pb-4 sm:flex-row sm:items-start sm:justify-between sm:gap-4">
      <div className="min-w-0">
        <p className="text-xs uppercase tracking-wide text-(--vm-muted)">{eyebrow(molecule)}</p>
        {/* PubChem IUPAC names can exceed 100 characters with long unbroken
            runs: wrap anywhere, clamp to three lines, full name on hover. */}
        <h2
          className="mt-1 line-clamp-3 text-2xl font-bold leading-snug sm:text-[1.75rem] text-(--vm-fg) [overflow-wrap:anywhere]"
          title={title.sub ? `${title.title} — ${title.sub}` : title.title}
        >
          {title.title}
          {title.sub && <span className="ml-2 font-normal italic text-(--vm-fg-2) text-base">{title.sub}</span>}
        </h2>
        <div className="mt-1.5 flex flex-wrap items-center gap-x-2 gap-y-1 text-base">
          {best &&
            (best.url ? (
              <a
                href={best.url}
                target="_blank"
                rel="noreferrer"
                className="inline-flex items-center gap-1 text-(--vm-accent) underline-offset-2 hover:underline"
              >
                Best match {best.db} {best.id}
                <ExternalLink size={13} aria-hidden />
                <span className="sr-only">(opens in a new tab)</span>
              </a>
            ) : (
              <span className="text-(--vm-fg-2)">
                Best match {best.db} {best.id}
              </span>
            ))}
          {siblings.length > 0 && (
            <span className="text-(--vm-muted)">
              · Same as{" "}
              {shown.map((s, i) => (
                <span key={s.id}>
                  {i > 0 && ", "}
                  <button
                    type="button"
                    onClick={() => onSelect(s.id)}
                    className="text-(--vm-accent) underline-offset-2 hover:underline"
                  >
                    {s.label}
                  </button>
                </span>
              ))}
              {extra > 0 && ` and ${extra} more`}
            </span>
          )}
          {resolved && molecule.result != null && molecule.result.state !== "not_identified" &&
            molecule.result.state !== "coarse_grained" && (
            <ReportDialog
              segment={molecule.id}
              moleculeName={molecule.display_name}
              identified
              trigger={
                <button type="button" className="text-(--vm-muted) underline-offset-2 hover:text-(--vm-fg) hover:underline">
                  · This looks wrong?
                </button>
              }
            />
          )}
        </div>
      </div>
      <div className="flex flex-col items-start gap-1.5 self-start sm:shrink-0 sm:items-end">
        <span className="flex items-center gap-1 text-xs font-medium uppercase tracking-wide text-(--vm-muted)">
          Confidence {resolved && <InfoTip topic="confidence" side="left" />}
        </span>
        <ConfBadge badge={badge} />
        {resolved && badge.kind in BAR_FILL && molecule.result?.confidence != null && (
          <ConfidenceBar value={molecule.result.confidence} kind={badge.kind} />
        )}
      </div>
    </div>
  );
}
