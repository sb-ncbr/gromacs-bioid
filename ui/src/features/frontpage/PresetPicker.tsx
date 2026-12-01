import { Pencil, Scale, SlidersHorizontal, Target, Telescope, Zap, type LucideIcon } from "lucide-react";
import { cn } from "@e-infra/design-system";
import type { RunPreset } from "./config";
import { InfoTip } from "../../components/InfoTip";

const ICONS: Record<string, LucideIcon> = {
  scale: Scale,
  zap: Zap,
  target: Target,
  telescope: Telescope,
};

/**
 * Preset tiles on the main page. `active` is the preset the current config
 * equals; null means it was fine-tuned ("Custom", the last tile, which opens
 * the advanced configuration).
 */
export default function PresetPicker({
  presets,
  active,
  onPick,
  onCustom,
}: {
  presets: RunPreset[];
  active: string | null;
  onPick: (preset: RunPreset) => void;
  onCustom: () => void;
}) {
  const current = presets.find((p) => p.id === active);
  return (
    <div className="flex flex-col gap-2">
      <p className="flex items-center gap-1 text-sm font-semibold text-text-heading">
        Presets <InfoTip topic="presets" />
      </p>
      <div role="radiogroup" aria-label="Presets" className="grid grid-cols-2 gap-3 sm:grid-cols-5">
        {[
          ...presets.map((p) => ({
            id: p.id, title: p.title, description: p.description, details: p.details,
            Icon: ICONS[p.icon] ?? SlidersHorizontal, selected: p.id === active, pick: () => onPick(p),
          })),
          {
            id: "custom", title: "Custom",
            description: current ? "Your own settings: every option, and how long results are kept." : "Your own settings.",
            details: undefined, Icon: SlidersHorizontal, selected: !current, pick: onCustom,
          },
        ].map(({ id, title, description, details, Icon, selected, pick }) => (
          <button
            key={id}
            type="button"
            role="radio"
            aria-checked={selected}
            title={details}
            onClick={pick}
            className={cn(
              "flex min-h-40 min-w-0 flex-col items-start gap-2 rounded-xl border-2 p-3 text-left transition-colors",
              "focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary",
              selected
                ? "border-primary bg-primary/10"
                : "border-base-200 bg-surface-raised/40 hover:border-primary-300",
            )}
          >
            <span
              className={cn(
                "flex h-10 w-10 items-center justify-center rounded-lg",
                selected ? "bg-primary text-white" : "bg-base-100 text-primary",
              )}
            >
              <Icon className="h-5 w-5" aria-hidden />
            </span>
            <span className="text-sm font-semibold text-text-heading">{title}</span>
            <span className="text-xs leading-snug text-text-muted">{description}</span>
            {/* the whole tile opens the settings; once chosen, it says so */}
            {id === "custom" && selected && (
              <span className="mt-auto inline-flex items-center gap-1 rounded-md border border-primary/40 px-2 py-0.5 text-xs font-medium text-primary">
                <Pencil className="h-3 w-3" aria-hidden /> Edit
              </span>
            )}
          </button>
        ))}
      </div>
      <p className="text-xs text-text-muted" aria-live="polite">
        {current
          ? current.details ?? current.description
          : "Custom: your own settings (Edit to change them). Pick a preset to start over from it."}
      </p>
    </div>
  );
}
