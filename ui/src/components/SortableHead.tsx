/**
 * Sortable table columns (UI pass 2026-12-01, the candidate tables). A click
 * on a column head cycles best first -> worst first -> BioID's own order.
 * "Best" is high for scores and percentages, low for e-values (`firstDir`).
 * Rows keep their original rank (`rank`, 1-based) so the "#" column still
 * shows where BioID put them; missing values always sort last.
 */
import { useMemo, useState, type ReactNode } from "react";
import { ArrowDown, ArrowUp, ArrowUpDown } from "lucide-react";
import { TableHead, cn } from "@e-infra/design-system";

export type SortDir = "asc" | "desc";

export interface SortColumn<T> {
  value: (row: T) => number | string | null | undefined;
  /** The direction of the first click: "desc" for scores (default), "asc" for e-values and names. */
  firstDir?: SortDir;
}

export interface SortState {
  key: string;
  dir: SortDir;
}

export function sortRows<T>(rows: T[], columns: Record<string, SortColumn<T>>, sort: SortState | null): { row: T; rank: number }[] {
  const ranked = rows.map((row, i) => ({ row, rank: i + 1 }));
  const col = sort ? columns[sort.key] : undefined;
  if (!sort || !col) return ranked;
  const sign = sort.dir === "asc" ? 1 : -1;
  return [...ranked].sort((a, b) => {
    const x = col.value(a.row);
    const y = col.value(b.row);
    const xm = x == null || (typeof x === "number" && Number.isNaN(x));
    const ym = y == null || (typeof y === "number" && Number.isNaN(y));
    if (xm || ym) return xm === ym ? a.rank - b.rank : xm ? 1 : -1;
    const c = typeof x === "number" && typeof y === "number" ? x - y : String(x).localeCompare(String(y));
    return c !== 0 ? sign * c : a.rank - b.rank;
  });
}

/** Sort state that starts over (BioID's order) when `resetKey` changes, e.g. another molecule. */
export function useSort<T>(rows: T[], columns: Record<string, SortColumn<T>>, resetKey: string) {
  const [at, setAt] = useState<{ resetKey: string; sort: SortState | null }>({ resetKey, sort: null });
  const sort = at.resetKey === resetKey ? at.sort : null;
  const sorted = useMemo(() => sortRows(rows, columns, sort), [rows, columns, sort]);
  const toggle = (key: string) => {
    const first = columns[key]?.firstDir ?? "desc";
    const next: SortState | null =
      sort?.key !== key ? { key, dir: first } : sort.dir === first ? { key, dir: first === "desc" ? "asc" : "desc" } : null;
    setAt({ resetKey, sort: next });
  };
  return { sorted, sort, toggle };
}

export function SortableHead({
  column, sort, onSort, className, children,
}: {
  column: string;
  sort: SortState | null;
  onSort: (column: string) => void;
  className?: string;
  children: ReactNode;
}) {
  const active = sort?.key === column;
  const Icon = !active ? ArrowUpDown : sort!.dir === "asc" ? ArrowUp : ArrowDown;
  return (
    <TableHead
      className={className}
      aria-sort={active ? (sort!.dir === "asc" ? "ascending" : "descending") : "none"}
    >
      <span className="inline-flex items-center gap-1">
        {children}
        <button
          type="button"
          onClick={() => onSort(column)}
          className={cn("rounded p-0.5 hover:bg-(--vm-surface-2)", active ? "text-(--vm-fg)" : "text-(--vm-muted)")}
          aria-label={`Sort by ${column}`}
        >
          <Icon size={13} aria-hidden />
        </button>
      </span>
    </TableHead>
  );
}
