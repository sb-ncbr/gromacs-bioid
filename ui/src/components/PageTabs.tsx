/**
 * Conventional underlined tabs attached to their content (UI pass
 * 2026-11-30): the design system's Tabs (Radix: arrow keys, tabpanel
 * wiring) restyled from its segmented pill into a tab bar.
 */
import type { ComponentProps } from "react";
import { TabsList, TabsTrigger, cn } from "@e-infra/design-system";

export function PageTabsList({ className, ...props }: ComponentProps<typeof TabsList>) {
  return (
    <TabsList
      className={cn(
        "h-auto w-full justify-start gap-0 overflow-x-auto overflow-y-hidden rounded-none border-b border-(--vm-line) bg-transparent p-0",
        // scrolls on a narrow screen, without a visible scrollbar
        "[scrollbar-width:none] [&::-webkit-scrollbar]:hidden",
        className,
      )}
      {...props}
    />
  );
}

export function PageTabsTrigger({ className, ...props }: ComponentProps<typeof TabsTrigger>) {
  return (
    <TabsTrigger
      className={cn(
        "-mb-px h-auto flex-none rounded-none border-0 border-b-2 border-transparent bg-transparent px-4 py-2.5",
        "text-base font-medium text-(--vm-muted) shadow-none hover:text-(--vm-fg)",
        "data-[state=active]:border-(--vm-accent) data-[state=active]:bg-transparent",
        "data-[state=active]:text-(--vm-fg) data-[state=active]:shadow-none",
        "focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-(--vm-accent)",
        className,
      )}
      {...props}
    />
  );
}
