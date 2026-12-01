/**
 * RunHeader (SPEC.md §2 actions table, §3.1): status chip, H1, meta line
 * with short id + [Copy link], state-dependent actions. Cancel asks for
 * confirmation in-page. All run-level; downloads never per molecule.
 */
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
  AlertDialogTrigger,
  Badge,
  Button,
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
  cn,
} from "@e-infra/design-system";
import { Ban, Check, ChevronDown, CircleAlert, CircleX, Clock, Download, FileText, Link2, Loader2, SquarePen, RefreshCw } from "lucide-react";
import type { RunStatus, ViewModel } from "../viewmodel";
import { CANCEL_CONFIRM, finishedChip, headerActions, metaLine, pageName } from "./headerModel";

const CHIP: Record<RunStatus, { label: string; icon: typeof Clock; cls: string }> = {
  queued: { label: "Queued", icon: Clock, cls: "border-(--vm-line) text-(--vm-muted)" },
  running: { label: "Running", icon: Loader2, cls: "border-(--vm-info) text-(--vm-info)" },
  finished: { label: "Finished", icon: Check, cls: "border-(--vm-high) text-(--vm-high)" },
  failed: { label: "Failed", icon: CircleX, cls: "border-(--vm-none) text-(--vm-none)" },
};
const CANCELLED_CHIP = { label: "Cancelled", icon: Ban, cls: "border-(--vm-line) text-(--vm-muted)" };
const NOT_COMPLETE_CLS = "border-(--vm-attention-line) bg-(--vm-attention-bg) text-(--vm-attention)";

export interface RunHeaderProps {
  run: ViewModel["run"];
  runStatus: RunStatus;
  downloads: ViewModel["downloads"];
  onCopyLink: () => void;
  onCancel: () => void;
  /** Cancelling needs the run's owner token, which only the submitting browser has. */
  canCancel?: boolean;
  onRerun: () => void;
  onCite: () => void;
  onDownload: (key: "csv" | "json") => void;
  onReport: () => void;
}

function copyLinkFallback() {
  void navigator.clipboard?.writeText(window.location.href);
}

export function RunHeader({ run, runStatus, downloads, onCopyLink, onCancel, canCancel = true, onRerun, onCite, onDownload, onReport }: RunHeaderProps) {
  const partial = run.cancelled ? null : finishedChip({ ...run, status: runStatus });
  const chip = run.cancelled
    ? CANCELLED_CHIP
    : partial
      ? { label: partial.label, icon: CircleAlert, cls: NOT_COMPLETE_CLS }
      : CHIP[runStatus];
  const ChipIcon = chip.icon;
  const actions = headerActions(runStatus, downloads).filter((a) => a.kind !== "cancel" || canCancel);
  // One labelled Download menu for the run-level files (UI pass 2026-11-30);
  // every other file is on the Downloads tab.
  const downloadActions = actions.filter((a) => a.kind === "download");
  const firstDownload = actions.findIndex((a) => a.kind === "download");

  return (
    <header className="mb-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex min-w-0 items-center gap-3">
          <h1 className="truncate text-2xl font-bold text-(--vm-fg) sm:text-3xl">{pageName(run)}</h1>
          <Badge variant="outline" className={cn("gap-1.5 px-2.5 py-1 text-[13px]", chip.cls)} title={partial?.hint}>
            <ChipIcon size={14} aria-hidden className={runStatus === "running" ? "motion-safe:animate-spin" : undefined} />
            {chip.label}
          </Badge>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {actions.map((a, i) => {
            if (a.kind === "cancel") {
              return (
                <AlertDialog key="cancel">
                  <AlertDialogTrigger asChild>
                    <Button variant="outline" size="sm">
                      {a.label}
                    </Button>
                  </AlertDialogTrigger>
                  <AlertDialogContent>
                    <AlertDialogHeader>
                      <AlertDialogTitle>{CANCEL_CONFIRM.title}</AlertDialogTitle>
                      <AlertDialogDescription>{CANCEL_CONFIRM.body}</AlertDialogDescription>
                    </AlertDialogHeader>
                    <AlertDialogFooter>
                      <AlertDialogCancel>{CANCEL_CONFIRM.dismiss}</AlertDialogCancel>
                      <AlertDialogAction
                        className="bg-(--vm-none) text-(--vm-none-fg,#fff) hover:bg-(--vm-none)/90"
                        onClick={onCancel}
                      >
                        {CANCEL_CONFIRM.confirm}
                      </AlertDialogAction>
                    </AlertDialogFooter>
                  </AlertDialogContent>
                </AlertDialog>
              );
            }
            if (a.kind === "download") {
              if (i !== firstDownload) return null;
              return (
                <DropdownMenu key="download">
                  <DropdownMenuTrigger asChild>
                    <Button size="sm">
                      <Download size={14} className="mr-1" aria-hidden />
                      Download
                      <ChevronDown size={14} className="ml-1" aria-hidden />
                    </Button>
                  </DropdownMenuTrigger>
                  <DropdownMenuContent align="end">
                    {downloadActions.map((d) =>
                      d.kind === "download" ? (
                        <DropdownMenuItem key={d.key} onSelect={() => onDownload(d.key)}>
                          {d.label}
                        </DropdownMenuItem>
                      ) : null,
                    )}
                  </DropdownMenuContent>
                </DropdownMenu>
              );
            }
            if (a.kind === "cite") {
              return (
                <Button key="cite" variant="outline" size="sm" onClick={onCite}>
                  <FileText size={14} className="mr-1" aria-hidden />
                  {a.label}
                </Button>
              );
            }
            if (a.kind === "report") {
              return (
                <Button key="report" variant="outline" size="sm" onClick={onReport}>
                  <SquarePen size={14} className="mr-1" aria-hidden />
                  {a.label}
                </Button>
              );
            }
            return (
              <Button key="rerun" variant={a.primary ? "default" : "outline"} size="sm" onClick={onRerun}>
                <RefreshCw size={14} className="mr-1" aria-hidden />
                {a.label}
              </Button>
            );
          })}
        </div>
      </div>
      {run.description && <p className="mt-1 text-base text-(--vm-fg-2)">{run.description}</p>}
      <p className="mt-1.5 flex flex-wrap items-center gap-x-2 gap-y-1 text-sm text-(--vm-muted)">
        <span>{metaLine(run)}</span>
        <button
          type="button"
          onClick={() => (onCopyLink ?? copyLinkFallback)()}
          className="inline-flex items-center gap-1 text-(--vm-accent) underline-offset-2 hover:underline"
        >
          <Link2 size={13} aria-hidden /> Copy link
        </button>
      </p>
    </header>
  );
}

export default RunHeader;
