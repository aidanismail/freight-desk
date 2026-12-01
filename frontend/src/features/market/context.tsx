import type { Assessment, MarketContext as MarketData } from "../../api/client";
import { fmt } from "../../lib/number-format";

function MarketTable({ title, rows, freight = false }: {
  title: string;
  rows: Assessment[];
  freight?: boolean;
}) {
  return (
    <div>
      <h3>{title}</h3>
      {rows.length === 0 ? (
        <p className="text-sm text-pilog-muted">Belum ada pembanding untuk wilayah ini.</p>
      ) : (
        <>
          {freight && rows[0].route_scope === "destination" && (
            <p className="text-sm text-pilog-muted">Wilayah tujuan sama, asal berbeda.</p>
          )}
          <div className="overflow-x-auto">
            <table>
              <thead>
                <tr>
                  <th scope="col">{freight ? "Rute laporan" : "Pasar tujuan"}</th>
                  <th scope="col">{freight ? "Cargo (MT)" : "Basis"}</th>
                  <th scope="col">{freight ? "Freight (USD/MT)" : "Harga (USD/MT)"}</th>
                  <th scope="col">Sumber</th>
                </tr>
              </thead>
              <tbody>
                {rows.map((item, index) => (
                  <tr key={index}>
                    <td>{item.label}</td>
                    <td className="whitespace-nowrap">{freight ? fmt(item.cargo_mt, 0) : item.basis}</td>
                    <td className="whitespace-nowrap">
                      {fmt(item.low)}{Number(item.low) !== Number(item.high) && " – " + fmt(item.high)}
                    </td>
                    <td>
                      {item.publisher}
                      <time dateTime={item.observation_date} className="block whitespace-nowrap text-xs text-pilog-muted">
                        {item.observation_date}
                      </time>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}
    </div>
  );
}

export function MarketContext({ market }: { market: MarketData }) {
  const regionalPrice = market.prices.some((row) => row.basis !== "CFR");
  return (
    <section className="workspace-section">
      <details>
        <summary>Pembanding pasar</summary>
        {market.route_filtered ? (
          <div className="space-y-4">
            <MarketTable title="Freight pembanding" rows={market.voyages} freight />
            <MarketTable title={regionalPrice ? "Harga komoditas regional" : "Harga CFR tujuan"} rows={market.prices} />
          </div>
        ) : (
          <p className="text-sm text-pilog-muted">Hitung Freight untuk memperbarui pembanding.</p>
        )}
      </details>
    </section>
  );
}
