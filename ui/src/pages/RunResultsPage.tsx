/**
 * /runs/:id — the run-results page. Layout (UI pass 2026-11-30): run header
 * (Download menu) → notices and errors → progress while the run is live →
 * molecules: list | stage → tabs Downloads · Technical details · Run
 * diagnostics (the progress moves there once the run has finished) →
 * citation.
 * Selection lives in the `?segment=` URL param so links/deep-selects work
 * and polling never resets it.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link, useParams, useSearchParams } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Alert, AlertDescription, AlertTitle, Button, Skeleton, Tabs, TabsContent } from "@e-infra/design-system";
import { Download } from "lucide-react";
import { toast } from "sonner";
import { ApiError, api, apiErrorMessage, endpoints, retryUnless404 } from "../lib/api/client";
import { ownerHeaders, rememberOwnerToken } from "../lib/ownerTokens";
import { DEFAULT_TAB, parseRunQuery, type TabKey } from "../lib/nav";
import {
  useRunStatus,
  useRunSummary,
  useRunMolecules,
  useRunQueue,
  useRunVerification,
  useRunIdentifiers,
  useRunLoading,
  useRunFiles,
  useRunRender,
  useCapabilities,
  typicalDuration,
  pipelineStatus,
  isLive,
  isPending,
  stageActive,
  payloadRefetchInterval,
  type SignaturesResponse,
  type VerificationResponse,
} from "../features/results/hooks";
import { adapt, elapsed, type ApiBundle, type ViewModel } from "../features/results/viewmodel";
import { MoleculeList, defaultSelection, type GroupBy } from "../features/results/list";
import type { Bucket } from "../features/results/list/moleculeList";
import { Stage } from "../features/results/stage";
import { SystemStage, SYSTEM_SELECTION } from "../features/results/stage/SystemStage";
import { RetentionLine } from "../features/results/header/RetentionLine";
import { RunNotices } from "../features/results/header/RunNotices";
import { StageCanvas } from "../features/results/viewer";
import { StatusStrip } from "../features/results/status";
import { RunHeader } from "../features/results/header/RunHeader";
import { ErrorBanner } from "../features/results/header/ErrorBanner";
import { bugReport, pageName, pageTitle } from "../features/results/header/headerModel";
import { TechnicalDetails } from "../features/results/technical/TechnicalDetails";
import { moleculeLabels } from "../features/results/technical/technicalModel";
import { DownloadsPanel, startDownload } from "../features/results/files/DownloadsPanel";
import { downloadItems } from "../features/results/files/downloadsModel";
import { RunDiagnostics } from "../features/results/diagnostics/RunDiagnostics";
import { PageTabsList, PageTabsTrigger } from "../components/PageTabs";
import { InfoTip } from "../components/InfoTip";


/** Placeholder until the paper is out (SPEC §3.7). */
const CITATION = "MD BioID (manuscript in preparation)";

/** Whole-run verification: the endpoint aggregates every segment with a
 *  per-hit `segment` attribution (v3.143, D-17) → group back into the
 *  per-segment views the adapter expects. */
function groupVerification(data: VerificationResponse | undefined): ApiBundle["verification"] {
  if (!data?.hits) return null;
  const bySeg = new Map<string, NonNullable<VerificationResponse["hits"]>[number][]>();
  for (const h of data.hits) {
    const key = (h as { segment?: string | null }).segment ?? "";
    if (!bySeg.has(key)) bySeg.set(key, []);
    bySeg.get(key)!.push(h);
  }
  return [...bySeg.entries()].map(([segment, hits]) => ({ segment, hits }));
}

export default function RunResultsPage() {
  const { runId = "" } = useParams<{ runId: string }>();
  const [searchParams, setSearchParams] = useSearchParams();
  const queryClient = useQueryClient();
  const { segment, tab: bottomTab } = parseRunQuery(searchParams.toString());

  const patchQuery = useCallback(
    (patch: Partial<{ segment: string | null; tab: TabKey }>) => {
      setSearchParams(
        (prev) => {
          const next = new URLSearchParams(prev);
          if (patch.segment !== undefined) {
            if (patch.segment == null) next.delete("segment");
            else next.set("segment", patch.segment);
          }
          if (patch.tab !== undefined) {
            if (patch.tab === DEFAULT_TAB) next.delete("tab");
            else next.set("tab", patch.tab);
          }
          return next;
        },
        { replace: true },
      );
    },
    [setSearchParams],
  );

  /* ---------- Data hooks (adaptive polling: 10–15 s while live, §2) --- */
  const statusQ = useRunStatus(runId);
  const pStatus = pipelineStatus(statusQ.data);
  const live = isLive(pStatus);
  const pending = isPending(pStatus);
  const summaryQ = useRunSummary(runId, live);

  // The elapsed time is derived from "now"; the view model only recomputes
  // when data changes, so without a tick it froze between polls ("0 s
  // elapsed" 40 s into a run). Only the elapsed value ticks, not the model.
  const [now, setNow] = useState(() => Date.now());
  // Molecule list: grouping and confidence filter (2026-12-01: both were
  // wired to no-op handlers, so the menu and the bar did nothing)
  const [groupBy, setGroupBy] = useState<GroupBy>("identification");
  const [listFilter, setListFilter] = useState<Bucket | null>(null);
  useEffect(() => {
    if (!live) return;
    const t = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(t);
  }, [live]);

  // Payload queries poll while live and stop at the terminal status; their
  // last poll predates the final writes (verification, exports, render).
  // Fetch everything once more when the run ends while the page is open.
  const wasLive = useRef(false);
  useEffect(() => {
    if (live) wasLive.current = true;
    else if (wasLive.current && pStatus) {
      wasLive.current = false;
      void queryClient.invalidateQueries({
        predicate: (q) => Array.isArray(q.queryKey) && q.queryKey.includes(runId) && q.queryKey[0] !== "runStatus",
      });
    }
  }, [live, pStatus, runId, queryClient]);

  const queueQ = useRunQueue(runId, pending);
  const moleculesQ = useRunMolecules(runId, live);
  const filesQ = useRunFiles(runId, live);
  const loadingQ = useRunLoading(runId, live);
  const renderQ = useRunRender(runId, live);
  const capsQ = useCapabilities();
  const csvAvailable = capsQ.data?.additions?.includes("results_csv") ?? false;
  const typical = typicalDuration(capsQ.data);

  // Whole-run signatures + verification drive the view model.
  const signaturesAllQ = useQuery({
    queryKey: ["runSignaturesAll", runId],
    queryFn: () => api.get<SignaturesResponse>(endpoints.runSignatures(runId!)),
    enabled: !!runId,
    retry: retryUnless404,
    refetchInterval: () => payloadRefetchInterval(live),
  });
  const verificationAllQ = useQuery({
    queryKey: ["runVerificationAll", runId],
    queryFn: () => api.get<VerificationResponse>(endpoints.runVerification(runId!)),
    enabled: !!runId && !pending,
    retry: retryUnless404,
    refetchInterval: () => payloadRefetchInterval(live),
  });

  /* ---------- View model (single derivation for the whole page) ------- */
  const vm: ViewModel | null = useMemo(() => {
    if (!statusQ.data && !summaryQ.data && !moleculesQ.data) return null;
    const bundle: ApiBundle = {
      runId,
      summary: summaryQ.data ?? null,
      status: statusQ.data ?? null,
      molecules: (moleculesQ.data ?? null) as ApiBundle["molecules"],
      signatures: signaturesAllQ.data ?? null,
      verification: groupVerification(verificationAllQ.data),
      queue: queueQ.data ?? null,
      files: filesQ.data ?? null,
    };
    return adapt(bundle, { csvAvailable, typical });
  }, [runId, statusQ.data, summaryQ.data, moleculesQ.data, signaturesAllQ.data, verificationAllQ.data, queueQ.data, filesQ.data, csvAvailable, typical]);

  const molecules = vm?.molecules ?? [];
  // "Whole system" is its own selection and the first view of a run (no
  // ?segment); per-segment views (technical fold, verification/identifier
  // queries) keep the first molecule.
  const systemView = (!segment || segment === SYSTEM_SELECTION) && molecules.length > 0;
  const selectedId = molecules.find((m) => m.id === segment)?.id ?? defaultSelection(molecules);
  const selected = systemView ? null : molecules.find((m) => m.id === selectedId) ?? null;
  const onSelect = useCallback((id: string) => patchQuery({ segment: id }), [patchQuery]);

  // Per-segment developer views inside the technical fold.
  const verificationQ = useRunVerification(runId, selectedId ?? "", stageActive(statusQ.data, "verify_results"), live);
  const identifiersQ = useRunIdentifiers(runId, selectedId ?? "", stageActive(statusQ.data, "identify_molecules"), live);

  // Browser tab title per run state (SPEC §2).
  useEffect(() => {
    if (!vm) return;
    const name = pageName(vm.run);
    document.title = pageTitle(name, vm.run.status, vm.run.cancelled);
    return () => {
      document.title = "MD BioID";
    };
  }, [vm]);

  /* ---------- Header actions ------------------------------------------ */
  const copy = useCallback((text: string, ok: string) => {
    void navigator.clipboard?.writeText(text).then(
      () => toast.success(ok),
      () => toast.error("Copy failed"),
    );
  }, []);
  const copyLink = useCallback(() => copy(window.location.href, "Link copied"), [copy]);

  const onCancel = useCallback(() => {
    void api
      .postJson(endpoints.runCancel(runId), {}, ownerHeaders(runId))
      .then(() => {
        toast.success("Run cancelled");
        void queryClient.invalidateQueries({ queryKey: ["runStatus", runId] });
      })
      .catch((err) => toast.error(apiErrorMessage(err, "Could not cancel the run")));
  }, [runId, queryClient]);

  const onRerun = useCallback(() => {
    void api
      .postJson<{ run_id: string; owner_token?: string | null }>(endpoints.runRerun(runId), {}, ownerHeaders(runId))
      .then((res) => {
        rememberOwnerToken(res.run_id, res.owner_token);
        toast.success("Run queued");
        if (res?.run_id) window.location.assign(`/runs/${res.run_id}`);
      })
      .catch((err) => toast.error(apiErrorMessage(err, "Could not rerun")));
  }, [runId]);

  const onCite = useCallback(() => {
    copy(`Using these results? Please cite: ${CITATION}\n${window.location.href}`, "Citation copied");
  }, [copy]);

  const onReport = useCallback(() => {
    if (!vm?.error) {
      copy(`MD BioID problem report\nRun: ${runId}\n\nDescribe the problem here:`, "Details copied");
      return;
    }
    copy(bugReport(vm.run, vm.error), "Details copied");
  }, [vm, runId, copy]);

  const onDownload = useCallback(
    (key: "csv" | "json") => {
      // the API downloads: attachment names, and results.json without the submitter's data
      if (key === "csv") startDownload(endpoints.runResultsCsv(runId), `bioid-${runId.slice(0, 8)}-results.csv`);
      else startDownload(endpoints.runResultsJson(runId), `bioid-${runId.slice(0, 8)}-results.json`);
    },
    [runId],
  );

  const setBottomTab = useCallback((tab: TabKey) => patchQuery({ tab }), [patchQuery]);
  const bottomRef = useRef<HTMLDivElement>(null);
  const openBottom = useCallback((tab: TabKey) => {
    setBottomTab(tab);
    setTimeout(() => bottomRef.current?.scrollIntoView({ behavior: "smooth", block: "start" }), 50);
  }, [setBottomTab]);
  const onOpenTechnical = useCallback(() => openBottom("technical"), [openBottom]);

  const finished = vm?.run.status === "finished";
  const labels = useMemo(() => moleculeLabels(vm?.molecules ?? [], finished), [vm?.molecules, finished]);
  const files = filesQ.data?.files;
  const sizes = (filesQ.data as { sizes?: Record<string, number> } | undefined)?.sizes;
  const downloads = useMemo(
    () =>
      downloadItems(
        runId,
        files ?? [],
        sizes,
        endpoints.runFileUrl,
        { csv: finished && csvAvailable ? endpoints.runResultsCsv(runId) : null, json: endpoints.runResultsJson(runId) },
        labels,
      ),
    [runId, files, sizes, finished, csvAvailable, labels],
  );

  /* ---------- Early states -------------------------------------------- */
  if (statusQ.isPending) {
    return (
      <div className="mx-auto max-w-[1400px] space-y-4 p-4 sm:p-6" aria-busy>
        <Skeleton className="h-9 w-72" />
        <Skeleton className="h-14 w-full rounded-lg" />
        <div className="grid grid-cols-1 gap-5 lg:grid-cols-[minmax(340px,380px)_1fr]">
          <Skeleton className="h-[520px] w-full rounded-lg" />
          <Skeleton className="h-[520px] w-full rounded-lg" />
        </div>
      </div>
    );
  }

  // A failed refetch keeps the data TanStack already has (isError is set
  // with data present); only a run that never loaded is "not found". Live
  // 2026-11-09: a finishing 3PTB run flipped to "Run not found" for good.
  // 2026-12-01: a results document too large for the browser (413) is not
  // "not found": say so and offer the download (streamed by the API)
  const tooLarge = statusQ.error instanceof ApiError && statusQ.error.status === 413;
  if (tooLarge && !statusQ.data) {
    return (
      <div className="mx-auto max-w-4xl p-6">
        <Alert variant="warning">
          <AlertTitle>
            <h1>These results are too large to show here</h1>
          </AlertTitle>
          <AlertDescription>
            <p>
              The results document of run <code className="font-mono text-sm">{runId.slice(0, 8)}</code> is too
              large for the results page.{" "}
              <a className="font-medium underline" href={endpoints.runResultsJson(runId)}>Download results.json</a>{" "}
              to read it.
            </p>
          </AlertDescription>
        </Alert>
      </div>
    );
  }
  if ((statusQ.isError && !statusQ.data) || !vm) {
    return (
      <div className="mx-auto max-w-4xl p-6">
        <Alert variant="error">
          <AlertTitle>
            <h1>Run not found</h1>
          </AlertTitle>
          <AlertDescription>
            <p>
              Could not load results for run <code className="font-mono text-sm">{runId.slice(0, 8)}</code>. The run
              may have been deleted or the ID is incorrect.
            </p>
          </AlertDescription>
        </Alert>
        <Link to="/" className="mt-4 inline-block font-medium text-(--vm-accent) underline-offset-2 hover:underline">
          Go to the BioID start page
        </Link>
      </div>
    );
  }

  const progressStrip = (
    <StatusStrip
      runStatus={vm.run.status}
      progress={vm.progress}
      elapsedS={live ? elapsed(vm.run.status, vm.run.started_at, vm.run.finished_at, now) : vm.run.elapsed_s}
      notes={vm.notes}
      hiddenNoteCount={vm.hidden_note_count}
      molecules={molecules}
      onSelect={onSelect}
      onCopyLink={copyLink}
      onOpenTechnical={onOpenTechnical}
    />
  );

  return (
    <div className="mx-auto max-w-[1400px] px-4 py-6 sm:px-6">
      <RunHeader
        run={vm.run}
        runStatus={vm.run.status}
        downloads={vm.downloads}
        onCopyLink={copyLink}
        onCancel={onCancel}
        canCancel={ownerHeaders(runId) !== undefined}
        onRerun={onRerun}
        onCite={onCite}
        onDownload={onDownload}
        onReport={onReport}
      />
      <RetentionLine runId={runId} retention={statusQ.data?.retention} />
      <RunNotices status={statusQ.data} nowMs={now} onRerun={onRerun} />

      {vm.run.status === "failed" && vm.error && <ErrorBanner run={vm.run} error={vm.error} />}

      {/* While the run is live (or failed) its progress is the news; once it
          has finished it moves to Run diagnostics. */}
      {!finished && progressStrip}
      {finished && vm.notes.length > 0 && (
        <p className="mt-3 text-sm text-(--vm-attention)">
          {vm.notes.length === 1 ? "1 note" : `${vm.notes.length} notes`} about how this run went.{" "}
          <button type="button" className="font-medium underline underline-offset-2" onClick={() => openBottom("diagnostics")}>
            Read them in Run diagnostics
          </button>
        </p>
      )}

      <section className="mt-6" aria-labelledby="molecules-heading">
        <div className="mb-3 flex flex-wrap items-center justify-between gap-3">
          <h2 id="molecules-heading" className="flex items-center gap-1 text-xl font-semibold text-(--vm-fg)">
            What is in this simulation <InfoTip topic="molecules" />
          </h2>
          {finished && csvAvailable && (
            <Button variant="outline" size="sm" onClick={() => onDownload("csv")}>
              <Download size={14} className="mr-1" aria-hidden />
              Results (CSV)
            </Button>
          )}
        </div>
      {/* List | stage */}
      <div className="grid grid-cols-1 items-start gap-5 lg:grid-cols-[minmax(340px,380px)_1fr]">
        <MoleculeList
          molecules={molecules}
          runStatus={vm.run.status}
          selectedId={systemView ? SYSTEM_SELECTION : selectedId}
          onSelect={onSelect}
          groupBy={groupBy}
          onGroupByChange={setGroupBy}
          filter={listFilter}
          onFilterChange={setListFilter}
          storageKey={runId}
        />
        {selected ? (
          <Stage
            molecule={selected}
            molecules={molecules}
            notes={vm.notes}
            runStatus={vm.run.status}
            onSelect={onSelect}
            onOpenCandidates={onOpenTechnical}
            canvas={
              <StageCanvas
                runId={runId}
                runStatus={vm.run.status}
                molecules={molecules}
                selectedId={selectedId}
                onSelect={onSelect}
                renderPaths={renderQ.data ?? null}
                fallbackSegment={selectedId ?? undefined}
              />
            }
          />
        ) : systemView ? (
          <SystemStage
            molecules={molecules}
            runStatus={vm.run.status}
            canvas={
              <StageCanvas
                runId={runId}
                runStatus={vm.run.status}
                molecules={molecules}
                selectedId={null}
                onSelect={onSelect}
                renderPaths={renderQ.data ?? null}
                fallbackSegment="SYSTEM"
                defaultMode="confidence"
              />
            }
          />
        ) : (
          <section className="rounded-lg border border-(--vm-line) bg-(--vm-surface) p-6 text-sm text-(--vm-muted)">
            Molecules appear once your files are read.
          </section>
        )}
      </div>
      </section>

      <div ref={bottomRef} className="mt-8 scroll-mt-4">
        {/* at least a screen tall: a shorter tab must not shrink the page under
            the reader and make it jump (2026-12-01) */}
        <Tabs value={bottomTab} onValueChange={(v) => setBottomTab(v as TabKey)} className="min-h-screen">
          <PageTabsList aria-label="More about this run">
            <PageTabsTrigger value="downloads">Downloads</PageTabsTrigger>
            <PageTabsTrigger value="technical">Technical details</PageTabsTrigger>
            <PageTabsTrigger value="diagnostics">Run diagnostics</PageTabsTrigger>
          </PageTabsList>
          <TabsContent value="downloads" className="mt-4">
            <DownloadsPanel items={downloads} loading={filesQ.isPending} />
          </TabsContent>
          <TabsContent value="technical" className="mt-4">
            <TechnicalDetails
              molecules={molecules}
              finished={finished}
              segment={selectedId ?? ""}
              onSegmentChange={onSelect}
              status={statusQ.data ?? null}
              loading={loadingQ.data ?? null}
              files={filesQ.data?.files ?? []}
              signatures={signaturesAllQ.data ?? null}
              identifiers={identifiersQ.data ?? null}
              verification={verificationQ.data ?? null}
              onDownloadJson={() => onDownload("json")}
            />
          </TabsContent>
          <TabsContent value="diagnostics" className="mt-4">
            <RunDiagnostics
              runId={runId}
              status={statusQ.data ?? null}
              stages={vm.progress.stages}
              elapsedS={vm.run.elapsed_s}
              partialStages={vm.run.partial_stages}
              moleculeLabels={labels}
            />
          </TabsContent>
        </Tabs>
      </div>

      {/* Citation + retention (SPEC §3.7) */}
      <footer className="mt-4 space-y-1 text-sm text-(--vm-muted)">
        <p>
          Using these results? Please cite: {CITATION}. The Cite button at the top copies it with a link to this run.
        </p>
        <p>Anyone with this link can see these results.</p>
      </footer>
    </div>
  );
}
