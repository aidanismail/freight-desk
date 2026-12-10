import type { MarketContext as MarketData, Row } from "../../api/client";
import { fmt } from "../../lib/number-format";

export function MarketContext({ market, nominal, family, commodity }: {
  market: MarketData;
  nominal: Row;
  family: string;
  commodity: string;
}) {
  const rows = [
    ...market.voyages.map((item) => ({ ...item, kind: "Freight pasar", detail: item.cargo_mt })),
    ...market.prices.map((item) => ({ ...item, kind: `Harga ${item.basis}`, detail: undefined }))
  ];
  return (
    <div className="mt-4 space-y-2">
      <h3>Pembanding pasar</h3>
      <div className="overflow-x-auto">
        <table>
          <thead>
            <tr>
              {["Jenis", "Komoditas", "Rute / pasar", "Muatan (MT)", "USD/MT", "Sumber"].map((label) => (
                <th scope="col" key={label}>{label}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            <tr className="bg-freight-notice/70 font-semibold">
              <th scope="row">Indikasi freight</th>
              <td>{commodity}</td>
              <td>{family}</td>
              <td className="whitespace-nowrap">{fmt(nominal.cargo_mt, 0)}</td>
              <td className="whitespace-nowrap">{fmt(nominal.minimum_offer_usd_mt)}</td>
              <td>Freight Desk</td>
            </tr>
            {rows.map((item) => (
              <tr key={[item.kind, item.publisher, item.label, item.detail, item.low].join(":")}>
                <th scope="row" className="font-medium whitespace-nowrap">{item.kind}</th>
                <td>{item.product_label ?? (item.product === "dry_bulk_fertilizer" ? "Pupuk curah kering" : commodity)}</td>
                <td>
                  {item.label}
                  {item.route_scope === "destination" && (
                    <span className="block text-xs text-freight-muted">Asal berbeda</span>
                  )}
                </td>
                <td className="whitespace-nowrap">{fmt(item.detail, 0)}</td>
                <td className="whitespace-nowrap">
                  {fmt(item.low)}{Number(item.low) !== Number(item.high) && " – " + fmt(item.high)}
                </td>
                <td>
                  {item.publisher}
                  <time dateTime={item.observation_date} className="block whitespace-nowrap text-xs text-freight-muted">
                    {item.observation_date}
                  </time>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {!rows.length && <p className="text-sm text-freight-muted">Pembanding untuk rute ini belum tersedia.</p>}
    </div>
  );
}
