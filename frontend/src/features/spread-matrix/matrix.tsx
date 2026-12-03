import { useEffect, useState } from 'react';
import { Download } from 'lucide-react';
import { download, request, type Case, type Catalog, type Fields, type Port, type Row, type VesselClass } from '../../api/client';
import { Input, PortPicker, Select } from '../../components/fields';
import { Button } from '../../components/ui/button';
import { fmt } from '../../lib/number-format';
import { casePort, portKey, portOptions } from '../voyage/inputs';
import { PortOperationFields } from '../voyage/port-operation-fields';

type Cell = { origin: Port; destination: Port; rate?: string; delta?: string; indication_delta?: string; error?: string; scenario?: Row; comparable?: boolean };

export function SpreadMatrix({ caseData, catalog, family }: { caseData: Case; catalog: Catalog; family: VesselClass }) {
  const [origins, setOrigins] = useState([portKey(casePort(caseData, 'load'))]);
  const [destinations, setDestinations] = useState([portKey(casePort(caseData, 'discharge'))]);
  const [basis, setBasis] = useState('nominal');
  const [display, setDisplay] = useState('rate');
  const [opened, setOpened] = useState(false);
  const [cells, setCells] = useState<Cell[]>([]);
  const [message, setMessage] = useState('');
  const [overrides, setOverrides] = useState<Record<string, Fields>>({});
  const [legOverrides, setLegOverrides] = useState<Record<string, Fields>>({});
  const gas = caseData.formula_version === "FD.5";
  const gasData = caseData.gas as Fields | undefined;
  const positioning = gas && ["positioning_laden", "positioning_and_return"].includes(String(gasData?.voyage_scope));
  const returning = gas && ["round_trip", "positioning_and_return"].includes(String(gasData?.voyage_scope))
    && (gasData?.return as Fields | undefined)?.distance_basis === "independent";
  const routePairs = origins.flatMap(origin => destinations.map(destination => [origin, destination] as const))
    .filter(([origin, destination]) => origin !== portKey(casePort(caseData, 'load')) ||
      destination !== portKey(casePort(caseData, 'discharge')));
  const changed = (side: 'load' | 'discharge', keys: string[]) => keys.filter(key => key !== portKey(casePort(caseData, side)))
    .map(key => [side, ...(JSON.parse(key) as Port)] as const);
  const alternatives = [...changed('load', origins), ...changed('discharge', destinations)];
  useEffect(() => {
    let current = true;
    if (!opened) return;
    setCells([]);
    if (!origins.length || !destinations.length || origins.length * destinations.length > 25) {
      setMessage('Pilih minimal satu pelabuhan muat dan satu pelabuhan bongkar, hingga 25 kombinasi rute.');
      return;
    }
    setMessage('Menghitung rute…');
    const portOverrides = [...changed('load', origins), ...changed('discharge', destinations)].map(key => [...key, overrides[JSON.stringify(key)] ?? {}]);
    const legs = gas ? routePairs.map(pair => [JSON.parse(pair[0]), JSON.parse(pair[1]), legOverrides[JSON.stringify(pair)] ?? {}]) : [];
    const timer = window.setTimeout(() => void request<Cell[]>('/matrix', { case: caseData, origins: origins.map(v => JSON.parse(v)), destinations: destinations.map(v => JSON.parse(v)), family, quantity_basis: basis, port_overrides: portOverrides, leg_overrides: legs })
      .then(value => { if (current) { setCells(value); setMessage(''); } })
      .catch(error => { if (current) setMessage(error.message); }), 300);
    return () => { current = false; window.clearTimeout(timer); };
  }, [opened, caseData, origins, destinations, family, basis, overrides, legOverrides]);
  const options = portOptions([...catalog.ports, casePort(caseData, 'load'), casePort(caseData, 'discharge')]);
  return <section className="workspace-section"><details onToggle={event => setOpened(event.currentTarget.open)}><summary>Spread Matrix</summary>
    <p className="mb-4 text-sm text-pilog-muted">{gas
      ? "Isi transfer dan DA untuk tiap terminal tambahan. Selisih hanya tersedia untuk sel dengan pemeriksaan lengkap."
      : "Pelabuhan tambahan memakai kapasitas harian, biaya, dan laytime terms dari kasus ini. Isi batas draft tiap pelabuhan jika tersedia."}</p>
    <div className="mb-3 grid grid-cols-1 gap-3.5 min-[681px]:grid-cols-2">
      <PortPicker label="Pelabuhan muat" options={options} values={origins} update={setOrigins} />
      <PortPicker label="Pelabuhan bongkar" options={options} values={destinations} update={setDestinations} />
    </div>
    <div className="form-grid mb-3 grid grid-cols-1 gap-3.5 min-[681px]:grid-cols-2 [&>*]:min-w-0">
      <Select label="Skenario muatan" options={{ minimum: 'Minimum', nominal: 'Nominal', maximum: 'Maksimum' }} value={basis} change={setBasis} />
      <Select label="Angka yang ditampilkan" options={{ rate: 'Indikasi freight (USD/MT)', delta: 'Selisih dari rute dasar (USD/MT)' }} value={display} change={setDisplay} />
    </div>
    {alternatives.length > 0 && <details><summary>Atur pelabuhan tambahan</summary>
      {alternatives.map(port => {
        const [side, name, country] = port;
        const key = JSON.stringify(port);
        const values = overrides[key] ?? {};
        const update = (name: string, value: unknown) => setOverrides(old => ({ ...old, [key]: { ...old[key], [name]: value } }));
        if (gas) return <div key={key} className="mb-3">
          <h3>{side === 'load' ? 'Muat' : 'Bongkar'} · {name}, {country}</h3>
          <PortOperationFields side={side} gas catalog={catalog} get={name => values[name]} edit={update} />
        </div>;
        return <div key={key}><h3>{side === 'load' ? 'Muat' : 'Bongkar'} · {name}, {country}</h3><div className="form-grid mb-3 grid grid-cols-1 gap-3.5 min-[681px]:grid-cols-[repeat(auto-fit,minmax(190px,1fr))] [&>*]:min-w-0">
          {([['rate_mt_day', side === 'load' ? 'Kapasitas muat harian (MT/hari)' : 'Kapasitas bongkar harian (MT/hari)'],
            ['port_da_usd', 'Biaya pelabuhan (USD)'], ['draft_limit_m', 'Batas draft (m)'],
            ['time_margin_percent', 'Margin waktu (%)']] as const).map(([name, label]) => <Input key={name} label={label} type="number"
              value={name in values ? values[name] : name === 'draft_limit_m' ? null : caseData.ports[side][name]}
              change={value => update(name, value || null)} />)}
          <Select label="Laytime terms" options={Object.fromEntries(Object.entries(catalog.terms).map(([key, item]) => [key, item.label ?? key]))}
            value={String(overrides[key]?.terms ?? caseData.ports[side].terms)} change={value => update('terms', value)} />
        </div></div>;
      })}
    </details>}
    {(positioning || returning) && routePairs.length > 0 && <details>
      <summary>Atur jarak ballast rute tambahan</summary>
      {routePairs.map(pair => {
        const key = JSON.stringify(pair);
        const field = (leg: string, label: string) => <Input label={label} type="number"
          value={legOverrides[key]?.[leg]} change={value =>
            setLegOverrides(old => ({ ...old, [key]: { ...old[key], [leg]: value || null } }))} />;
        return <div key={key} className="mb-3">
          <h3>{(JSON.parse(pair[0]) as Port)[0]} → {(JSON.parse(pair[1]) as Port)[0]}</h3>
          <div className="form-grid grid gap-3 min-[681px]:grid-cols-2">
            {positioning && field("positioning", "Jarak ballast menuju muat (NM)")}
            {returning && field("return", "Jarak ballast kembali (NM)")}
          </div>
        </div>;
      })}
    </details>}
    {message && <p role="status">{message}</p>}
    {cells.length > 0 && <><div className="overflow-x-auto"><table><thead><tr><th>Pelabuhan bongkar</th>
      {origins.map(key => <th key={key}>{(JSON.parse(key) as Port)[0]}</th>)}</tr></thead>
      <tbody>{destinations.map(dest => <tr key={dest}><th>{(JSON.parse(dest) as Port)[0]}</th>{origins.map(origin => {
        const cell = cells.find(c => portKey(c.origin) === origin && portKey(c.destination) === dest);
        const amount = display === 'rate' ? cell?.scenario?.minimum_offer_usd_mt : cell?.indication_delta;
        const failure = cell?.scenario?.status === 'CAPACITY_FAIL' ? 'Tidak muat' :
          cell?.scenario?.status === 'COMPATIBILITY_FAIL' ? 'Terminal atau kapal tidak sesuai' : cell?.error ? 'Periksa input' : null;
        const provisional = cell?.scenario?.status === 'PROVISIONAL';
        return <td key={origin} title={cell?.error}>{failure ?? fmt(amount)}
          {!failure && provisional && <small className="block text-pilog-muted">Estimasi awal</small>}
        </td>;
      })}</tr>)}</tbody></table></div>
      <Button variant="outline" size="sm" onClick={() => download(JSON.stringify(cells, null, 2), 'spread-matrix.json', 'application/json')}>
        <Download aria-hidden /> Download matrix
      </Button></>}
  </details></section>;
}
