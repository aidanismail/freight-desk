import type { Case, Evaluation, Fields, VesselClass } from "../../api/client";

export type HistoryEntry = {
  id: string;
  savedAt: string;
  evaluation: Evaluation;
};

const historyPrefix = "freight-desk.history.v1.";
const draftPrefix = "freight-desk.draft.v1.";
const legacyHistoryPrefix = "pilog.freight-history.v1.";
const legacyDraftPrefix = "pilog.freight-draft.v1.";

export function isHistoryStorageKey(key: string): boolean {
  return key.startsWith(historyPrefix) || key.startsWith(legacyHistoryPrefix);
}

type CaseDraft = {
  case: Case;
  edits: Fields;
  resultVisible: boolean;
  marketChanged?: boolean;
  vesselChoice?: VesselClass;
};

export function readDraft(id: string): CaseDraft | undefined {
  try {
    const draft = JSON.parse(window.localStorage.getItem(draftPrefix + id)
      ?? window.localStorage.getItem(legacyDraftPrefix + id) ?? "null");
    return draft?.case?.ports && draft?.edits ? draft : undefined;
  } catch {
    return undefined;
  }
}

export function storeDraft(id: string, draft: CaseDraft): void {
  window.localStorage.setItem(draftPrefix + id, JSON.stringify(draft));
  window.localStorage.removeItem(legacyDraftPrefix + id);
}

export function caseFilename(data: Case) {
  const name = data.case_name?.trim() || `${data.ports.load.name}-${data.ports.discharge.name}`;
  return name.replace(/[<>:"/\\|?*\u0000-\u001f]+/g, "-").replace(/[. ]+$/, "") || "freight-case";
}

export function readHistory(): HistoryEntry[] {
  const entries: HistoryEntry[] = [];
  try {
    const ids = new Set(Object.keys(window.localStorage).filter(isHistoryStorageKey).map(key =>
      key.slice(key.startsWith(historyPrefix) ? historyPrefix.length : legacyHistoryPrefix.length)));
    for (const id of ids) {
      try {
        const entry: HistoryEntry = JSON.parse(window.localStorage.getItem(historyPrefix + id)
          ?? window.localStorage.getItem(legacyHistoryPrefix + id) ?? "null");
        if (entry?.id === id &&
            Number.isFinite(Date.parse(entry.savedAt)) &&
            entry.evaluation?.case?.ports?.load?.name &&
            entry.evaluation.case.ports.discharge?.name &&
            entry.evaluation.result?.classes &&
            entry.evaluation.result.recommendation &&
            typeof entry.evaluation.result.input_sha256 === "string" &&
            typeof entry.evaluation.package_format === "string" &&
            entry.evaluation.market &&
            typeof entry.evaluation.brief === "string") {
          entry.evaluation.brief = entry.evaluation.brief.replace(
            "Pendapatan jasa freight PILOG menggunakan komisi 0%.",
            "Pendapatan jasa freight menggunakan komisi 0%."
          );
          if ("risk_assessment" in entry.evaluation.result) {
            entry.evaluation.brief = "";
            delete entry.evaluation.result.risk_assessment;
          }
          entries.push(entry);
        }
      } catch {
        // A damaged entry should not hide the rest of the history.
      }
    }
  } catch {
    // The application still works when the browser blocks storage.
  }
  return entries.sort((a, b) => b.savedAt.localeCompare(a.savedAt));
}

export function storeCalculation({ case: caseData, result, brief, market, forward, package_format }: Evaluation,
  id: string, previous?: Pick<HistoryEntry, "savedAt">): void {
  const { vessel_class, vessel_selection, eligible_vessels, classes, recommendation, input_sha256 } = result;
  const entry: HistoryEntry = {
    id,
    savedAt: previous?.savedAt ?? new Date().toISOString(),
    evaluation: { case: caseData, result: { vessel_class, vessel_selection, eligible_vessels, classes, recommendation, input_sha256 }, brief, market, forward, package_format }
  };
  window.localStorage.setItem(historyPrefix + id, JSON.stringify(entry));
  window.localStorage.removeItem(legacyHistoryPrefix + id);
}

export function removeCalculation(id: string): void {
  window.localStorage.removeItem(historyPrefix + id);
  window.localStorage.removeItem(draftPrefix + id);
  window.localStorage.removeItem(legacyHistoryPrefix + id);
  window.localStorage.removeItem(legacyDraftPrefix + id);
}
