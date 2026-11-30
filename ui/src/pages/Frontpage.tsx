import UploadForm from "../features/frontpage/UploadForm";
import Recents, { useMyRuns } from "../features/frontpage/Recents";
import Examples from "../features/frontpage/Examples";

/**
 * Frontpage: upload flow + IP-bound recent annotations.
 * Two columns on xl (form 7 / recents 5), stacked on smaller viewports.
 * With no runs from this address the recents column is left out and the
 * form stands alone (UI pass 2026-11-30: no empty panel).
 * Below: landing "Example analyses" cards (v3.137, /runs/examples).
 */
export default function Frontpage() {
  const mine = useMyRuns();
  const noRuns = mine.isSuccess && (mine.data?.runs ?? []).length === 0;
  return (
    <div className="flex flex-col gap-8">
      {noRuns ? (
        <div className="mx-auto w-full max-w-4xl">
          <UploadForm />
        </div>
      ) : (
        <div className="grid grid-cols-1 gap-6 xl:grid-cols-12">
          <div className="xl:col-span-7">
            <UploadForm />
          </div>
          <div className="xl:col-span-5">
            <Recents />
          </div>
        </div>
      )}
      <Examples />
    </div>
  );
}
