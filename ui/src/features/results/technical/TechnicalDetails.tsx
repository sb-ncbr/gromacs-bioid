/**
 * Technical details (UI pass 2026-11-30): what each pipeline stage made,
 * in pipeline order, as conventional tabs. Molecules are named as in the
 * main table (technicalModel.moleculeLabels), never by segment id. The
 * database candidates are one numbered table with a Verified switch: on
 * shows how verification scored each hit, off shows every raw search hit
 * (different columns; the row is a database hit either way).
 */
import { useMemo, useState } from "react";
import {
  Button,
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
  Switch,
  Tabs,
  TabsContent,
} from "@e-infra/design-system";
import { Download } from "lucide-react";
import { InfoTip } from "../../../components/InfoTip";
import { PageTabsList, PageTabsTrigger } from "../../../components/PageTabs";
import type { LoadingInfoResponse, RunStatusResponse } from "../hooks";
import type { Molecule } from "../viewmodel";
import InputFilesTab from "../InputFilesTab";
import SignaturesTab from "../SignaturesTab";
import IdentifiersTab from "../IdentifiersTab";
import VerificationTab from "../VerificationTab";
import WarningsPanel from "../WarningsPanel";
import { TECHNICAL_SECTIONS, moleculeLabels, verifiedViewFirst, type TechnicalSection } from "./technicalModel";

export interface TechnicalDetailsProps {
  molecules: Molecule[];
  finished: boolean;
  /** Selected molecule (segment id), shared with the page's ?segment=. */
  segment: string;
  onSegmentChange: (segment: string) => void;
  status: RunStatusResponse | null;
  loading: LoadingInfoResponse | null;
  files: string[];
  signatures: unknown | null;
  identifiers: unknown | null;
  verification: unknown | null;
  onDownloadJson: () => void;
}

export function TechnicalDetails({
  molecules,
  finished,
  segment,
  onSegmentChange,
  status,
  loading,
  files,
  signatures,
  identifiers,
  verification,
  onDownloadJson,
}: TechnicalDetailsProps) {
  const [section, setSection] = useState<TechnicalSection>("candidates");
  const labels = useMemo(() => moleculeLabels(molecules, finished), [molecules, finished]);
  const molecule = molecules.find((m) => m.id === segment) ?? null;
  const label = labels.get(segment) ?? segment;

  // The switch starts per molecule (verifiedViewFirst); a choice holds for
  // that molecule until another one is picked.
  const [verifiedAt, setVerifiedAt] = useState<{ segment: string; on: boolean } | null>(null);
  const verifiedOn = verifiedAt?.segment === segment ? verifiedAt.on : verifiedViewFirst(molecule);

  const perMolecule = section === "signatures" || section === "candidates";

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <p className="max-w-3xl text-sm text-(--vm-muted)">
          What each step of the analysis produced, in the order it ran. <InfoTip topic="technical" />
        </p>
        <Button variant="outline" size="sm" onClick={onDownloadJson}>
          <Download size={14} className="mr-1" aria-hidden />
          Technical details (JSON)
        </Button>
      </div>

      <Tabs value={section} onValueChange={(v) => setSection(v as TechnicalSection)}>
        <PageTabsList aria-label="Technical detail sections">
          {TECHNICAL_SECTIONS.map((s) => (
            <PageTabsTrigger key={s.key} value={s.key} className="text-sm">
              {s.label}
            </PageTabsTrigger>
          ))}
        </PageTabsList>

        {perMolecule && molecules.length > 0 && (
          <div className="mt-4 flex flex-wrap items-center gap-x-4 gap-y-2">
            <label className="text-sm font-medium text-(--vm-fg-2)" htmlFor="tech-molecule">
              Molecule
            </label>
            <Select value={segment} onValueChange={onSegmentChange}>
              <SelectTrigger id="tech-molecule" className="w-full max-w-md">
                <SelectValue>{label}</SelectValue>
              </SelectTrigger>
              <SelectContent className="max-h-80">
                {molecules.map((m) => (
                  <SelectItem key={m.id} value={m.id}>
                    {labels.get(m.id) ?? m.display_name}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
            {section === "candidates" && (
              <span className="flex items-center gap-2">
                <Switch
                  id="tech-verified"
                  checked={verifiedOn}
                  onCheckedChange={(on) => setVerifiedAt({ segment, on })}
                />
                <label htmlFor="tech-verified" className="text-sm text-(--vm-fg-2)">
                  {verifiedOn ? "Verified candidates" : "All search hits"}
                </label>
                <InfoTip topic="verified" />
              </span>
            )}
          </div>
        )}

        {TECHNICAL_SECTIONS.map((s) => (
          <TabsContent key={s.key} value={s.key} className="mt-4">
            <p className="mb-3 text-sm text-(--vm-muted)">{s.desc}</p>
            {s.key === "input" && (
              <InputFilesTab loading={loading} inputFiles={status?.pipeline?.input_files ?? null} files={files} />
            )}
            {s.key === "signatures" && (
              <SignaturesTab segment={segment} segmentLabel={label} segments={[]} signatures={signatures as never} />
            )}
            {s.key === "candidates" &&
              (verifiedOn ? (
                <VerificationTab
                  segment={segment}
                  segmentLabel={label}
                  verification={verification as never}
                  onJumpToIdentifiers={() => setVerifiedAt({ segment, on: false })}
                />
              ) : (
                <IdentifiersTab segment={segment} segmentLabel={label} segments={[]} identifiers={identifiers as never} />
              ))}
            {s.key === "messages" && (
              <WarningsPanel warnings={status?.warnings ?? []} criticalErrors={status?.critical_errors ?? []} />
            )}
          </TabsContent>
        ))}
      </Tabs>
    </div>
  );
}

export default TechnicalDetails;
