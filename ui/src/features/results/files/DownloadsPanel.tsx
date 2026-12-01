/**
 * Downloads tab (UI pass 2026-11-30): one table per group with filename,
 * description, format, size and an individual download. Anything of 1 GB
 * or more, or an input trajectory/archive whose size is unknown, asks
 * first. No "download all" (deferred: inputs can be many GB).
 */
import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
  Button,
  Skeleton,
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@e-infra/design-system";
import { Download } from "lucide-react";
import { GROUPS, formatSize, groupTotal, type DownloadItem } from "./downloadsModel";

/** A plain link click keeps the browser's own download handling (no blob in memory). */
export function startDownload(url: string, filename: string) {
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  a.rel = "noopener";
  document.body.appendChild(a);
  a.click();
  a.remove();
}

function ConfirmDownload({ item, onClose }: { item: DownloadItem | null; onClose: () => void }) {
  return (
    <AlertDialog open={item != null} onOpenChange={(open) => !open && onClose()}>
      <AlertDialogContent>
        <AlertDialogHeader>
          <AlertDialogTitle>Download {item?.filename}?</AlertDialogTitle>
          <AlertDialogDescription>
            {item?.size != null
              ? `This file is ${formatSize(item.size)}. Downloading it can take a long time and fill your disk.`
              : "BioID does not know this file's size. Trajectories and archives can be several gigabytes."}
          </AlertDialogDescription>
        </AlertDialogHeader>
        <AlertDialogFooter>
          <AlertDialogCancel>Cancel</AlertDialogCancel>
          <AlertDialogAction
            onClick={() => {
              if (item) startDownload(item.url, item.filename);
              onClose();
            }}
          >
            Download
          </AlertDialogAction>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  );
}

export function DownloadsPanel({ items: listed, loading }: { items: DownloadItem[]; loading: boolean }) {
  const [asking, setAsking] = useState<DownloadItem | null>(null);
  // The CSV is made by the API on request, so the file list has no size for
  // it; it is one row per molecule (a few kB), so fetch it once and measure.
  const csv = listed.find((i) => i.path === "results.csv" && i.size == null);
  const csvSize = useQuery({
    queryKey: ["csvSize", csv?.url],
    queryFn: async () => (await (await fetch(csv!.url)).blob()).size,
    enabled: !!csv,
    staleTime: 5 * 60_000,
    retry: 0,
  });
  const items = csv && csvSize.data != null
    ? listed.map((i) => (i === csv ? { ...i, size: csvSize.data } : i))
    : listed;
  if (loading && items.length === 0) return <Skeleton className="h-40 w-full" />;

  const get = (it: DownloadItem) => (it.confirm ? setAsking(it) : startDownload(it.url, it.filename));

  return (
    <div className="space-y-6">
      {GROUPS.map((g) => {
        const rows = items.filter((i) => i.group === g.key);
        if (rows.length === 0) return null;
        const total = groupTotal(rows);
        return (
          <section key={g.key} aria-labelledby={`dl-${g.key}`}>
            <div className="mb-2 flex flex-wrap items-baseline justify-between gap-x-4">
              <h3 id={`dl-${g.key}`} className="text-lg font-semibold text-(--vm-fg)">
                {g.title}
              </h3>
              <span className="text-sm text-(--vm-muted) tabular-nums">
                {rows.length} {rows.length === 1 ? "file" : "files"}
                {total.bytes > 0 && ` · ${formatSize(total.bytes)}`}
                {total.unknown > 0 && total.bytes > 0 && " + size unknown"}
              </span>
            </div>
            {/* phones: one stacked entry per file; the table needs ~44rem */}
            <ul className="divide-y divide-(--vm-line) rounded-md border border-(--vm-line) sm:hidden">
              {rows.map((it) => (
                <li key={it.path} className="flex items-start justify-between gap-3 p-3">
                  <div className="min-w-0">
                    <p className="font-mono text-sm [overflow-wrap:anywhere]">{it.filename}</p>
                    <p className="text-sm text-(--vm-fg-2)">{it.description}</p>
                    <p className="text-xs text-(--vm-muted)">
                      {it.format} · {formatSize(it.size)}
                    </p>
                  </div>
                  <Button size="sm" variant="outline" onClick={() => get(it)} aria-label={`Download ${it.filename}`}>
                    <Download size={14} aria-hidden />
                  </Button>
                </li>
              ))}
            </ul>
            <div className="hidden max-h-[28rem] overflow-auto rounded-md border border-(--vm-line) sm:block">
              {/* fixed columns: every group's table lines up with the others */}
              <Table className="min-w-[44rem] table-fixed">
                <TableHeader className="sticky top-0 z-10 bg-(--vm-surface-2)">
                  <TableRow>
                    <TableHead className="w-[32%]">File</TableHead>
                    <TableHead>Description</TableHead>
                    <TableHead className="w-24">Format</TableHead>
                    <TableHead className="w-28 text-right">Size</TableHead>
                    <TableHead className="w-36 text-right">
                      <span className="sr-only">Download</span>
                    </TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {rows.map((it) => (
                    <TableRow key={it.path}>
                      <TableCell className="truncate font-mono text-sm" title={it.filename}>{it.filename}</TableCell>
                      <TableCell className="truncate text-sm text-(--vm-fg-2)" title={it.description}>{it.description}</TableCell>
                      <TableCell className="truncate text-sm text-(--vm-muted)" title={it.format}>{it.format}</TableCell>
                      <TableCell className="text-right text-sm tabular-nums text-(--vm-muted)">
                        {it.size != null ? formatSize(it.size) : "—"}
                      </TableCell>
                      <TableCell className="text-right">
                        <Button size="sm" variant="outline" onClick={() => get(it)} aria-label={`Download ${it.filename}`}>
                          <Download size={14} className="mr-1" aria-hidden />
                          Download
                        </Button>
                      </TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            </div>
          </section>
        );
      })}
      {items.length === 0 && <p className="text-sm text-(--vm-muted)">No files yet.</p>}
      <ConfirmDownload item={asking} onClose={() => setAsking(null)} />
    </div>
  );
}

export default DownloadsPanel;
