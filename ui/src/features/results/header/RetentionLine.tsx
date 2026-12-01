/**
 * When the run will be deleted (2026-11-17). Its owner changes that here,
 * and only here (2026-12-01: not at submission), when the admin allows it:
 * the line then reads "... Click to change" and opens a dialog with the
 * choices that extend the expiry. Hidden until the run has finished.
 */
import {
  Button,
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  cn,
} from "@e-infra/design-system";
import { useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { toast } from "sonner";
import { api, apiErrorMessage, endpoints } from "../../../lib/api/client";
import { ownerHeaders } from "../../../lib/ownerTokens";
import { formatDate, retentionView, type RetentionInfo } from "./retentionModel";

const DAY_MS = 86_400_000;

function choiceLabel(days: number): string {
  return days === 365 ? "1 year" : `${days} days`;
}

export function RetentionLine({ runId, retention }: { runId: string; retention: RetentionInfo | null | undefined }) {
  const queryClient = useQueryClient();
  const [open, setOpen] = useState(false);
  const [picked, setPicked] = useState<number | null>(null);
  // the new expiry, worked out when a choice is clicked (not during render)
  const [until, setUntil] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const view = retentionView(retention);
  if (!view) return null;
  const owner = ownerHeaders(runId);
  const changeable = !!owner && view.choices.length > 0;

  const save = () => {
    if (picked == null) return;
    setBusy(true);
    void api
      .postJson<RetentionInfo>(endpoints.runRetention(runId), { days: picked }, owner)
      .then((r) => {
        toast.success(r.expires_at ? `Kept until ${formatDate(r.expires_at)}` : "Kept");
        void queryClient.invalidateQueries({ queryKey: ["runStatus", runId] });
        setOpen(false);
      })
      .catch((err) => toast.error(apiErrorMessage(err, "Could not change how long the run is kept")))
      .finally(() => setBusy(false));
  };

  const tone = view.soon ? "text-(--vm-attention)" : "text-(--vm-muted)";
  return (
    <div className={cn("mb-3 text-sm", tone)}>
      {changeable ? (
        <button
          type="button"
          onClick={() => {
            setPicked(null);
            setUntil(null);
            setOpen(true);
          }}
          className={cn("text-left underline-offset-2 hover:underline", view.soon && "font-medium")}
        >
          {view.text} <span className="text-(--vm-accent)">Click to change</span>
        </button>
      ) : (
        <span className={view.soon ? "font-medium" : undefined}>
          {view.text}
          {retention?.expires_at ? " Download results.json to keep a copy." : ""}
        </span>
      )}

      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent className="sm:max-w-md">
          <DialogHeader>
            <DialogTitle>Keep the results longer</DialogTitle>
            <DialogDescription>{view.text} Keep them from today for:</DialogDescription>
          </DialogHeader>
          <div role="radiogroup" aria-label="Keep for" className="flex flex-wrap gap-2">
            {view.choices.map((d) => (
              <button
                key={d}
                type="button"
                role="radio"
                aria-checked={picked === d}
                onClick={() => {
                  setPicked(d);
                  setUntil(formatDate(new Date(Date.now() + d * DAY_MS).toISOString()));
                }}
                className={cn(
                  "rounded-md border px-3 py-1.5 text-sm transition-colors",
                  picked === d
                    ? "border-(--vm-accent) bg-(--vm-accent-bg) font-medium text-(--vm-fg)"
                    : "border-(--vm-line) text-(--vm-fg-2) hover:border-(--vm-accent)",
                )}
              >
                {choiceLabel(d)}
              </button>
            ))}
          </div>
          {until && <p className="text-sm text-(--vm-muted)">Kept until {until}, then deleted.</p>}
          <DialogFooter>
            <Button variant="outline" onClick={() => setOpen(false)}>Cancel</Button>
            <Button disabled={picked == null || busy} onClick={save}>Save</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}
