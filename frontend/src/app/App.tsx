import { useEffect, useRef, useState } from "react";
import { Calculator, Download, FolderOpen, Plus } from "lucide-react";
import { Button } from "../components/ui/button";
import {
  download,
  request,
  type Case,
  type CasePackage,
  type Catalog,
  type Evaluation,
  type Fields,
  type MarketContext as MarketData,
  type Port,
  type VesselClass,
  type VesselScreen
} from "../api/client";
import { casePort, Voyage } from "../features/voyage/inputs";
import { Hire } from "../features/market/hire";
import { Results } from "../features/commercial-brief/results";
import { SpreadMatrix } from "../features/spread-matrix/matrix";
import { CaseHistory } from "../features/case-history/sidebar";
import {
  caseFilename,
  historyPrefix,
  readDraft,
  readHistory,
  removeCalculation,
  storeCalculation,
  storeDraft,
  type HistoryEntry
} from "../features/case-history/storage";
import logo from "../assets/pilog.png";

const capacityFields = [
  "dwt_mt",
  "grain_m3",
  "summer_draft_m",
  "tpc_mt_cm",
  "bunkers_allowance_mt",
  "constants_allowance_mt",
  "tank_m3",
  "ammonia_cargo_limit_mt"
];

type CaseResponse = { case: Case; market_fallback: boolean };

function needsOneWayRecalculation(data?: Case) {
  return data?.commodity === "ammonia" &&
    (data.gas as { voyage_scope?: string } | undefined)?.voyage_scope !== "laden_only";
}

function needsAmmoniaDefaults(data: Case, edits: Fields) {
  if (data.commodity !== "ammonia" || data.formula_version !== "FD.5") return false;
  const missing = (path: string, value: unknown) =>
    !(path in edits) && value == null && data.sources[path]?.status !== "manual_override";
  return Object.entries(data.ports).some(([side, port]) =>
    missing(`ports.${side}.port_da_usd`, port.port_da_usd) ||
    ((!port.transfer_method || port.transfer_method === "mt_day") &&
      missing(`ports.${side}.transfer_value`, port.transfer_value))
  ) || Object.entries(data.profiles).some(([family, profile]) =>
    ["speed_knots", "hire_usd_day"].some(key =>
      missing(`profiles.${family}.${key}`, profile[key])
    )
  );
}

export function App() {
  const [catalog, setCatalog] = useState<Catalog>();
  const [caseData, setCase] = useState<Case>();
  const [edits, setEdits] = useState<Fields>({});
  const [result, setResult] = useState<Evaluation>();
  const [busy, setBusy] = useState("Memuat Freight Desk…");
  const [error, setError] = useState("");
  const [marketChanged, setMarketChanged] = useState(false);
  const [history, setHistory] = useState(readHistory);
  const [activeEntry, setActiveEntry] = useState<string>();
  const [vesselChoice, setVesselChoice] = useState<VesselClass>();
  const [historyError, setHistoryError] = useState("");
  const [vesselPreview, setVesselPreview] = useState<{
    input: string;
    screen?: VesselScreen;
  }>();
  const input = useRef<HTMLInputElement>(null);
  const currentEntry = history.find((entry) => entry.id === activeEntry);

  function reset(next: Case | undefined, changes: Fields = {}, selected?: VesselClass) {
    setCase(next);
    setEdits(changes);
    setVesselChoice(selected && next?.profiles[selected] ? selected : undefined);
    setResult(undefined);
    setMarketChanged(false);
    setHistoryError("");
  }
  function navigate(id: string | undefined, replace = false) {
    const path = id ? "/" + id : "/";
    if (window.location.pathname !== path) {
      if (replace) window.history.replaceState(null, "", path);
      else window.history.pushState(null, "", path);
    }
    setActiveEntry(id);
  }
  async function run(label: string, action: () => Promise<void>) {
    setBusy(label);
    setError("");
    try {
      await action();
      return true;
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Terjadi kesalahan.");
      return false;
    } finally {
      setBusy("");
    }
  }
  async function newCase(replace = false) {
    const response = await request<CaseResponse>("/cases/default");
    reset(response.case);
    navigate(response.case.case_id, replace);
  }
  async function restoreCase() {
    const id = window.location.pathname.slice(1);
    if (!id) {
      await newCase(true);
      return;
    }
    const draft = readDraft(id);
    const saved = readHistory().find((entry) => entry.id === id)?.evaluation;
    const data = draft?.case ?? saved?.case;
    if (!data) {
      throw new Error("Kasus ini tidak tersimpan di browser ini. Buat kasus baru atau buka paket kasus.");
    }
    const previousResult = draft?.resultVisible !== false && !needsOneWayRecalculation(saved?.case) ? saved : undefined;
    const savedChoice = saved?.result.vessel_selection === "requested" ? saved.result.vessel_class : undefined;
    reset(data, draft?.edits, draft ? draft.vesselChoice : (savedChoice ?? data.vessel_choice));
    navigate(id);
    setResult(previousResult);
    setMarketChanged(Boolean(draft?.marketChanged));
    const changes = draft?.edits ?? {};
    const fillDefaults = !saved && needsAmmoniaDefaults(data, changes);
    const family = previousResult?.result.vessel_class;
    const refresh = await request<CaseResponse & { prices_changed: boolean; market: MarketData; forward: Record<string, Evaluation["forward"]> }>(
      "/cases/refresh-market", fillDefaults
        ? { case: data, edits: changes, fill_ammonia_defaults: true }
        : { case: data, brief_vessel_class: data.commodity === "ammonia" ? undefined : family }
    );
    setCase(refresh.case);
    if (fillDefaults) setEdits({});
    if (refresh.prices_changed && previousResult) {
      setResult(undefined);
      setMarketChanged(true);
    } else if (previousResult && refresh.market) {
      setResult({ ...previousResult, market: refresh.market,
        forward: (family ? refresh.forward?.[family] : undefined) ?? previousResult.forward });
    }
  }
  useEffect(() => {
    void run("Memuat Freight Desk…", async () => {
      await Promise.all([
        request<Catalog>("/catalog").then(setCatalog),
        restoreCase()
      ]);
    });
    function followHistory() {
      window.location.reload();
    }
    window.addEventListener("popstate", followHistory);
    return () => window.removeEventListener("popstate", followHistory);
  }, []);
  useEffect(() => {
    if (!activeEntry || !caseData) return;
    try {
      storeDraft(activeEntry, {
        case: caseData, edits, resultVisible: Boolean(result), marketChanged, vesselChoice
      });
    } catch {
      setHistoryError("Perubahan gagal disimpan di browser. Gunakan Download kasus untuk menyimpan paket ini.");
    }
  }, [activeEntry, caseData, edits, result, marketChanged, vesselChoice]);
  const cargo = get("cargo_mt");
  const isGas = caseData?.commodity === "ammonia";
  const currentGas = isGas && caseData?.formula_version === "FD.5";
  const cargoVolumeInput = Number(get(currentGas ? "gas.density_mt_m3" : "stowage_factor_m3_mt"));
  const cargoReady = Number.isFinite(Number(cargo)) && (currentGas ? Number(cargo) > 0 : Number(cargo) >= 1);
  const cargoVolumeReady = (isGas && !currentGas) ||
    (Number.isFinite(cargoVolumeInput) && cargoVolumeInput > 0);
  const capacityInput =
    caseData && cargoReady && cargoVolumeReady
      ? (currentGas || caseData.capacity_policy === "CAP.2" || caseData.ffa_market || "laycan_on" in edits) ? JSON.stringify({
          vessel_class: vesselChoice ?? "auto",
          use_full_tolerance: true,
          case: caseData,
          edits
        }) : JSON.stringify({
          vessel_class: vesselChoice ?? "auto",
          use_full_tolerance: true,
          case: {
            sources: {},
            cargo_mt: cargo,
            tolerance_percent: get("tolerance_percent"),
            formula_version: caseData.formula_version,
            commodity: caseData.commodity,
            ...(!isGas && { stowage_factor_m3_mt: get("stowage_factor_m3_mt") }),
            ports: Object.fromEntries(
              ["load", "discharge"].map((side) => [
                side,
                { draft_limit_m: get(`ports.${side}.draft_limit_m`) }
              ])
            ),
            profiles: Object.fromEntries(
              Object.keys(caseData.profiles).map((family) => [
                family,
                Object.fromEntries(
                  capacityFields.map((field) => [
                    field,
                    get(`profiles.${family}.${field}`)
                  ])
                )
              ])
            )
          }
        })
      : undefined;
  const screen = vesselPreview?.input === capacityInput ? vesselPreview?.screen : undefined;
  const screening = capacityInput != null && vesselPreview?.input !== capacityInput;
  const cannotFit = screen?.selection_basis != null ? screen.selection_basis !== "full_tolerance"
    : screen?.status === "CAPACITY_FAIL" || screen?.status === "COMPATIBILITY_FAIL";
  useEffect(() => {
    if (!capacityInput) return;
    let current = true;
    const timer = window.setTimeout(() => {
      void request<VesselScreen | null>(
        "/cases/vessel-screen",
        JSON.parse(capacityInput)
      )
        .then((screen) => {
          if (current)
            setVesselPreview({
              input: capacityInput,
              screen: screen ?? undefined
            });
        })
        .catch(() => {
          if (current) setVesselPreview({ input: capacityInput });
        });
    }, 200);
    return () => {
      current = false;
      window.clearTimeout(timer);
    };
  }, [capacityInput]);
  useEffect(() => {
    function syncHistory(event: StorageEvent) {
      if (event.key === null || event.key.startsWith(historyPrefix))
        setHistory(readHistory());
    }
    window.addEventListener("storage", syncHistory);
    return () => window.removeEventListener("storage", syncHistory);
  }, []);

  function edit(path: string, value: unknown) {
    const draftSide = path.match(/^ports\.(load|discharge)\.draft_cargo_limit_mt$/)?.[1];
    const draftVessel = vesselChoice ?? vesselPreview?.screen?.vessel_class ?? caseData?.vessel_choice;
    setEdits((prev) => ({
      ...prev, [path]: value,
      ...(caseData?.capacity_policy === "CAP.2" && draftSide && {
        [`ports.${draftSide}.draft_capacity_vessel`]: value == null ? null : draftVessel
      })
    }));
    if (path === "cargo_mt" || path === "tolerance_percent" || path === "stowage_factor_m3_mt" || path === "gas.density_mt_m3" ||
        path.endsWith(".draft_limit_m") ||
        (path.startsWith("profiles.") && capacityFields.some(field => path.endsWith(`.${field}`))))
      setVesselChoice(undefined);
    setResult(undefined);
    setMarketChanged(false);
  }
  function get(path: string): unknown {
    if (path in edits) return edits[path];
    return path
      .split(".")
      .reduce<unknown>(
        (value, key) => (value != null ? (value as Fields)[key] : undefined),
        caseData
      );
  }
  async function changeCommodity(commodity: string) {
    if (!caseData || commodity === caseData.commodity) return;
    await run("Memperbarui komoditas…", async () => {
      const next = await request<{ case: Case }>("/cases/commodity", {
        case: caseData, edits: { ...edits, commodity }
      });
      reset(next.case);
      setVesselPreview(undefined);
    });
  }
  async function changePort(side: "load" | "discharge", port: Port) {
    if (!caseData) return;
    await run("Memperbarui rute…", async () => {
      const next = await request<{ case: Case }>("/cases/route", {
        case: caseData,
        edits,
        load: side === "load" ? port : casePort(caseData, "load"),
        discharge: side === "discharge" ? port : casePort(caseData, "discharge")
      });
      reset(next.case);
    });
  }
  function applyResult(response: Evaluation) {
    if (!activeEntry) return;
    const id = response.forked ? response.case.case_id : activeEntry;
    if (response.forked) navigate(id);
    setCase(response.case);
    setEdits({});
    setVesselChoice(response.result.vessel_selection === "requested" ? response.result.vessel_class : undefined);
    setResult(response);
    setMarketChanged(false);
    setHistoryError("");
    try {
      storeCalculation(response, id, response.forked ? undefined : currentEntry);
      setHistory(readHistory());
    } catch {
      setHistoryError(
        "Riwayat gagal disimpan di browser. Gunakan Download kasus untuk menyimpan paket ini."
      );
    }
  }
  async function evaluate(vesselClass?: VesselClass) {
    if (!caseData) return;
    await run("Menghitung freight…", async () => {
      const response = await request<Evaluation>("/evaluate", {
        case: caseData,
        edits,
        vessel_class: vesselClass ?? vesselChoice ?? "auto",
        use_full_tolerance: true,
        use_current_profiles: vesselClass !== undefined
      });
      applyResult(response);
      if (!vesselClass) scrollToResult();
    });
  }
  async function upgradeAmmonia() {
    if (!caseData) return;
    await run("Menyalin kasus amonia…", async () => {
      const response = await request<{ case: Case }>("/cases/upgrade-ammonia", { case: caseData, edits });
      reset(response.case);
      navigate(response.case.case_id);
    });
  }
  async function saveCaseName(value: string) {
    if (!caseData || !activeEntry) return false;
    const name = value.trim();
    if (name === (caseData.case_name ?? "")) return true;
    const next = { ...caseData };
    if (name) next.case_name = name;
    else delete next.case_name;
    const saved = result ?? currentEntry?.evaluation;
    if (!saved) {
      setCase(next);
      return true;
    }
    return run("Menyimpan nama kasus…", async () => {
      const packet = await request<CasePackage>("/cases/export", {
        case: saved.case,
        edits: { case_name: name }
      });
      const renamed = {
        ...saved,
        case: packet.case,
        result: { ...saved.result, input_sha256: packet.sha256 }
      };
      storeCalculation(renamed, activeEntry, currentEntry);
      setHistory(readHistory());
      setCase(next);
      if (result) setResult(renamed);
    });
  }
  function scrollToResult() {
    requestAnimationFrame(() =>
      document.getElementById("hasil")?.scrollIntoView({ block: "start" })
    );
  }
  function openHistory(entry: HistoryEntry) {
    const draft = readDraft(entry.id);
    const saved = entry.evaluation.result;
    const savedChoice = saved.vessel_selection === "requested" ? saved.vessel_class : undefined;
    const data = draft?.case ?? entry.evaluation.case;
    reset(data, draft?.edits, draft ? draft.vesselChoice : (savedChoice ?? data.vessel_choice));
    navigate(entry.id);
    setError("");
    setMarketChanged(Boolean(draft?.marketChanged));
    if (draft?.resultVisible !== false && entry.evaluation.result.vessel_class &&
        !needsOneWayRecalculation(entry.evaluation.case)) {
      setResult(entry.evaluation);
      scrollToResult();
    }
  }
  function removeHistory(entry: HistoryEntry) {
    if (!window.confirm("Hapus kasus ini dari riwayat browser?")) return;
    try {
      removeCalculation(entry.id);
      setHistory(readHistory());
      if (activeEntry === entry.id) {
        reset(undefined);
        navigate(undefined, true);
      }
    } catch {
      setHistoryError("Kasus gagal dihapus dari riwayat browser.");
    }
  }
  function downloadHistory({ evaluation, savedAt }: HistoryEntry) {
    const suffix = savedAt.replace(/[:.]/g, "-");
    download(
      JSON.stringify(
        {
          format: evaluation.package_format,
          sha256: evaluation.result.input_sha256,
          case: evaluation.case
        },
        null,
        2
      ),
      `${caseFilename(evaluation.case)}-${suffix}.json`,
      "application/json"
    );
  }
  async function save(data: Case, changes: Fields) {
    await run("Menyiapkan paket…", async () => {
      const payload = await request<CasePackage>("/cases/export", {
        case: data,
        edits: { ...changes, vessel_choice: vesselChoice ?? null }
      });
      download(
        JSON.stringify(payload, null, 2),
        `${caseFilename(payload.case)}.json`,
        "application/json"
      );
    });
  }
  return (
    <>
      <header className="border-b border-pilog-line bg-white">
        <div className="mx-auto flex max-w-[1480px] flex-wrap items-center gap-x-5 gap-y-3 px-4 py-4 sm:px-7">
          <img
            className="h-9 w-auto shrink-0 object-contain sm:h-11"
            src={logo}
            alt="Pupuk Indonesia Logistik"
          />
          <div className="min-w-0 flex-1">
            <h1 className="font-bold">PILOG Freight Desk</h1>
          </div>
          <div className="flex w-full flex-wrap items-center gap-1.5 sm:w-auto">
            <Button
              variant="outline"
              disabled={Boolean(busy)}
              onClick={() => void run("Memuat kasus baru…", () => newCase())}
            >
              <Plus aria-hidden /> Kasus baru
            </Button>
            <Button
              variant="ghost"
              disabled={Boolean(busy)}
              onClick={() => input.current?.click()}
            >
              <FolderOpen aria-hidden /> Buka kasus
            </Button>
            <input
              ref={input}
              aria-label="File paket kasus"
              type="file"
              accept=".json,application/json"
              hidden
              onChange={(event) => {
                const file = event.target.files?.[0];
                if (file)
                  void run("Membuka paket…", async () => {
                    const response = await request<{ case: Case }>(
                      "/cases/import", undefined, file
                    );
                    reset(response.case, {}, response.case.vessel_choice);
                    navigate("fd_" + crypto.randomUUID().replaceAll("-", ""));
                  });
                event.target.value = "";
              }}
            />
            <Button
              variant="ghost"
              disabled={!caseData || Boolean(busy)}
              onClick={() => {
                if (caseData) void save(caseData, edits);
              }}
            >
              <Download aria-hidden /> Download kasus
            </Button>
          </div>
        </div>
      </header>
      <div className="mx-auto grid max-w-[1480px] items-start gap-4 px-4 pt-4 pb-14 sm:px-7 sm:pt-6 lg:grid-cols-[13rem_minmax(0,1fr)] lg:gap-5 xl:grid-cols-[15rem_minmax(0,1fr)]">
        <CaseHistory
          entries={history}
          active={activeEntry}
          activeCase={caseData && { ...caseData, cargo_mt: cargo }}
          activeIsDraft={!result}
          commodities={catalog?.commodities}
          disabled={Boolean(busy)}
          onOpen={openHistory}
          onRename={saveCaseName}
          onDownload={downloadHistory}
          onRemove={removeHistory}
        />
        <main className="min-w-0">
          {busy && (
            <p
              className="mt-2 mb-3.5 rounded-md bg-pilog-notice px-3.5 py-2.5"
              role="status"
            >
              {busy}
            </p>
          )}
          {error && (
            <p
              className="mt-2 mb-3.5 rounded-md bg-pilog-error px-3.5 py-2.5 text-pilog-danger"
              role="alert"
            >
              {error}
            </p>
          )}
          {historyError && (
            <p
              className="mb-3.5 rounded-md bg-pilog-error px-3.5 py-2.5 text-pilog-danger"
              role="alert"
            >
              {historyError}
            </p>
          )}
          {marketChanged && (
            <p className="mt-2 mb-3.5 rounded-md bg-pilog-notice px-3.5 py-2.5">
              Tarif pasar berubah. Hitung ulang freight untuk memperbarui brief.
            </p>
          )}
          {catalog && caseData && (
            <>
              {needsOneWayRecalculation(caseData) && (
                <p className="mb-3 text-sm text-pilog-muted">Hitung Freight untuk memperbarui kasus ini ke basis satu arah.</p>
              )}
              {needsAmmoniaDefaults(caseData, edits) && (
                <div className="mb-3 flex flex-wrap items-center gap-3">
                  <p className="text-sm text-pilog-muted">Ada input amonia yang masih kosong.</p>
                  <Button variant="outline" disabled={Boolean(busy)} onClick={() => void upgradeAmmonia()}>
                    Salin dengan default amonia
                  </Button>
                </div>
              )}
              <fieldset className="min-w-0" disabled={Boolean(busy)}>
                <Voyage
                  caseData={caseData}
                  catalog={catalog}
                  get={get}
                  edit={edit}
                  changeCommodity={(value) => void changeCommodity(value)}
                  changePort={(side, port) => void changePort(side, port)}
                />
                <Hire
                  caseData={caseData}
                  get={get}
                  edit={edit}
                  edits={edits}
                  family={
                    vesselChoice ?? screen?.vessel_class
                    ?? Object.keys(caseData.profiles)[0] as VesselClass
                  }
                  screen={screen}
                />
                <div className="mt-0.5 mb-[18px] flex justify-end">
                  <Button
                    size="lg"
                    className="w-full sm:w-auto"
                    disabled={!cargoReady || !cargoVolumeReady || screening || cannotFit ||
                      screen?.forward?.status === "missing" || screen?.forward?.status === "outside_horizon"}
                    onClick={() => void evaluate()}
                  >
                    Hitung Freight
                  </Button>
                </div>
              </fieldset>
            </>
          )}
          {result && (
            <>
              <Results
                evaluation={result}
                latestFearnpulse={caseData?.market_snapshot?.fetched_at}
                catalog={catalog}
                busy={Boolean(busy)}
                changeVessel={(family) => void evaluate(family)}
              />
              {catalog && (
                <SpreadMatrix
                  key={`${activeEntry ?? result.case.case_id}.${result.result.vessel_class}`}
                  caseData={result.case}
                  catalog={catalog}
                  family={result.result.vessel_class ?? "Handysize"}
                />
              )}
            </>
          )}
        </main>
      </div>
    </>
  );
}
