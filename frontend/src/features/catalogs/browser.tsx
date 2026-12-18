import { useEffect, useState } from "react";
import { ApiError, request } from "../../api/client";
import { Button } from "../../components/ui/button";
import { Input } from "../../components/ui/input";

const datasets = {
  ports: "Pelabuhan",
  commodities: "Komoditas",
  vessels: "Kapal",
} as const;
type Dataset = keyof typeof datasets;

const kinds: Record<string, string> = {
  dry_bulk: "Curah kering",
  liquid_bulk: "Curah cair",
  breakbulk: "Breakbulk",
  Barge: "Tongkang",
};

type Provenance = { provider: string; reference: string; observed_on?: string; edition?: string };
type DraftLimit = { id: string; name: string; max_draft_m?: string; source: Provenance };
type Item = {
  id: string;
  code: string;
  name: string;
  kind?: string;
  country?: string;
  locode?: string;
  djpl_code?: string;
  longitude?: string;
  latitude?: string;
  channel_draft_m?: string;
  routing_enabled?: boolean;
  routing_source?: string;
  imsbc_group?: string;
  sf_min_m3_mt?: string;
  sf_max_m3_mt?: string;
  density_mt_m3?: string;
  density_basis?: string;
  cargo_form?: string;
  packaging?: string;
  piece_weight_mt?: string;
  imo?: string;
  mmsi?: string;
  registration_number?: string;
  flag?: string;
  dwt_mt?: string;
  owner?: string;
  operator?: string;
  terminals?: { id: string; name: string; berths: DraftLimit[] }[];
  source: Provenance;
};
type Page = { items: Item[]; next_offset: number | null };

function fields(item: Item) {
  const factor = item.sf_min_m3_mt === item.sf_max_m3_mt
    ? item.sf_min_m3_mt : `${item.sf_min_m3_mt}–${item.sf_max_m3_mt}`;
  return [
    item.country, item.locode, item.djpl_code && `DJPL ${item.djpl_code}`,
    item.latitude && item.longitude && `${item.latitude}, ${item.longitude}`,
    item.channel_draft_m && `Draft alur ${item.channel_draft_m} m`,
    item.routing_enabled === false && "Rute belum tersedia",
    item.kind && (kinds[item.kind] ?? item.kind),
    item.imsbc_group && `IMSBC ${item.imsbc_group}`,
    item.sf_min_m3_mt && `${factor} m³/MT`,
    item.density_mt_m3 && `${item.density_mt_m3} MT/m³ (${item.density_basis})`,
    item.cargo_form, item.packaging, item.piece_weight_mt && `${item.piece_weight_mt} MT/unit`,
    item.imo && `IMO ${item.imo}`, item.mmsi && `MMSI ${item.mmsi}`, item.registration_number, item.flag,
    item.dwt_mt && `${item.dwt_mt} MT DWT`, item.owner, item.operator !== item.owner && item.operator,
  ].filter(Boolean).join(" · ");
}

function sourceText(source: Provenance) {
  return [source.provider, source.reference, source.observed_on, source.edition].filter(Boolean).join(" · ");
}

export function CatalogBrowser({ onLocked }: { onLocked: () => void }) {
  const [dataset, setDataset] = useState<Dataset>("ports");
  const [query, setQuery] = useState("");
  const [offset, setOffset] = useState(0);
  const [page, setPage] = useState<Page>();
  const [error, setError] = useState("");

  useEffect(() => {
    let current = true;
    const timer = window.setTimeout(() => {
      const args = new URLSearchParams({ q: query, offset: String(offset), limit: "15" });
      void request<Page>(`/catalog/${dataset}?${args}`).then((result) => {
        if (current) setPage(result);
      }).catch((failure: unknown) => {
        if (!current) return;
        if (failure instanceof ApiError && failure.status === 401) onLocked();
        else setError(failure instanceof Error ? failure.message : "Katalog tidak dapat dimuat.");
      });
    }, query ? 250 : 0);
    return () => {
      current = false;
      window.clearTimeout(timer);
    };
  }, [dataset, query, offset, onLocked]);

  function clearPage() {
    setPage(undefined);
    setError("");
  }

  return (
    <section id="internal-catalogs" aria-labelledby="catalog-heading"
      className="mb-5 min-w-0 rounded-lg border border-freight-line bg-white p-4 sm:p-5">
      <h1 id="catalog-heading" className="mb-3 font-bold">Katalog internal</h1>
      <div className="mb-4 flex flex-wrap gap-2" aria-label="Jenis katalog">
        {(Object.keys(datasets) as Dataset[]).map((key) => (
          <Button key={key} type="button" size="sm" variant={dataset === key ? "default" : "outline"}
            aria-pressed={dataset === key} onClick={() => {
              if (dataset === key) return;
              clearPage();
              setDataset(key);
              setQuery("");
              setOffset(0);
            }}>{datasets[key]}</Button>
        ))}
      </div>
      <Input aria-label="Cari katalog" placeholder="Cari nama atau kode" maxLength={120} value={query}
        onChange={(event) => {
          clearPage();
          setQuery(event.target.value);
          setOffset(0);
        }} />
      {error ? (
        <p role="alert" className="mt-3 text-freight-danger">{error}</p>
      ) : !page ? (
        <p role="status" className="mt-3 text-freight-muted">Memuat katalog…</p>
      ) : page.items.length === 0 ? (
        <p role="status" className="mt-3 text-freight-muted">Tidak ada data yang cocok.</p>
      ) : (
        <ul className="mt-3 divide-y divide-freight-line">
          {page.items.map((item) => (
            <li key={item.id} className="py-3">
              <div className="font-medium">{item.name}</div>
              <div className="text-sm text-freight-muted">{fields(item) || item.code}</div>
              {item.terminals?.length ? (
                <details className="mt-1 text-sm">
                  <summary className="cursor-pointer">Terminal dan dermaga</summary>
                  <ul className="ml-4 mt-1 list-disc">
                    {item.terminals.map((terminal) => <li key={terminal.id}>
                      {terminal.name}
                      {terminal.berths.length > 0 && <ul className="ml-4 list-disc">
                        {terminal.berths.map((berth) => <li key={berth.id}>
                          {berth.name}{berth.max_draft_m ? ` · Draft maksimum ${berth.max_draft_m} m` : ""}
                          <span className="ml-1 break-words text-freight-muted">{sourceText(berth.source)}</span>
                        </li>)}
                      </ul>}
                    </li>)}
                  </ul>
                </details>
              ) : null}
              <div className="mt-1 break-words text-xs text-freight-muted">
                {sourceText(item.source)}
                {item.routing_source && item.routing_source !== item.source.reference && ` · Koordinat: ${item.routing_source}`}
              </div>
            </li>
          ))}
        </ul>
      )}
      {page && (offset > 0 || page.next_offset !== null) && (
        <div className="mt-3 flex gap-2">
          <Button type="button" variant="outline" size="sm" disabled={offset === 0} onClick={() => {
            clearPage();
            setOffset(offset - 15);
          }}>Sebelumnya</Button>
          <Button type="button" variant="outline" size="sm" disabled={page.next_offset === null} onClick={() => {
            if (page.next_offset === null) return;
            clearPage();
            setOffset(page.next_offset);
          }}>Berikutnya</Button>
        </div>
      )}
    </section>
  );
}
