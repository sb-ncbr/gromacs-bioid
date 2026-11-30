/**
 * Paging for long technical tables (UI pass 2026-11-30): raw database hits
 * run to thousands of rows. Rows are numbered across pages, so "#" in the
 * table and "Rows 101–200 of 2,345" here agree.
 */
import { Button } from "@e-infra/design-system";
import { ChevronLeft, ChevronRight } from "lucide-react";

export const PAGE_SIZE = 100;

export function pageOf<T>(rows: T[], page: number, size = PAGE_SIZE): { rows: T[]; offset: number; pages: number } {
  const pages = Math.max(1, Math.ceil(rows.length / size));
  const p = Math.min(Math.max(0, page), pages - 1);
  return { rows: rows.slice(p * size, (p + 1) * size), offset: p * size, pages };
}

export function TablePager({
  total, page, onPage, size = PAGE_SIZE,
}: { total: number; page: number; onPage: (page: number) => void; size?: number }) {
  const pages = Math.max(1, Math.ceil(total / size));
  const p = Math.min(Math.max(0, page), pages - 1);
  const first = total === 0 ? 0 : p * size + 1;
  const last = Math.min(total, (p + 1) * size);
  return (
    <div className="flex flex-wrap items-center justify-between gap-2 text-sm text-(--vm-muted)">
      <span className="tabular-nums">
        Rows {first.toLocaleString()}–{last.toLocaleString()} of {total.toLocaleString()}
      </span>
      {pages > 1 && (
        <span className="flex items-center gap-1">
          <Button size="sm" variant="outline" disabled={p === 0} onClick={() => onPage(p - 1)} aria-label="Previous rows">
            <ChevronLeft size={14} aria-hidden />
          </Button>
          <span className="px-1 tabular-nums">
            Page {p + 1} of {pages}
          </span>
          <Button size="sm" variant="outline" disabled={p >= pages - 1} onClick={() => onPage(p + 1)} aria-label="Next rows">
            <ChevronRight size={14} aria-hidden />
          </Button>
        </span>
      )}
    </div>
  );
}
