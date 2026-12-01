"""Presentation only: every amount and action comes from engine/rules."""
from pilog_cfr_dss.reporting.formatting import input_message, number_text as n, price_time
from pilog_cfr_dss.models.freight_desk import COMMODITIES, terms_code
from pilog_cfr_dss.reporting.risk import action_lines, exposure_lines, stress_lines
from pilog_cfr_dss.sources.fis import REPORT_URL
from pilog_cfr_dss.sources.shipandbunker import MARKETS, market_url

def clean(value):
    return str(value).replace("|", "/").replace("\r", " ").replace("\n", " ")

STATUS = {"PASS": "Lolos", "FAIL": "Tidak lolos", "NOT_MODELLED": "Belum dimodelkan",
          "ESTIMATED_PASS": "Lolos pendekatan TPC", "PARTIAL_ESTIMATE": "Batas satu port saja"}
CHECK = {"WEIGHT": "Berat", "VOLUME": "Ruang palka", "DRAFT": "Draft"}


def commercial_brief(result):
    case, rec = result["case"], result["recommendation"]
    risk = result.get("risk_assessment")
    load, discharge = case["ports"]["load"], case["ports"]["discharge"]
    route = " → ".join(", ".join(clean(port[key]) for key in ("name", "country") if port[key])
                       for port in (load, discharge))
    candidates = [result["classes"][name]["nominal"] for name in rec["selected"]]
    lines = ["# Commercial Brief", "",
        f"**{route}** · {COMMODITIES[case['commodity']]} · {n(case['cargo_mt'])} MT",
        "", f"Dihitung {price_time(result['calculated_at'])}", "",
        "## Rekomendasi", "", f"**{rec['action']}**", ""]
    if risk and (primary := risk["primary"]):
        lines += [f"**Tindakan utama risiko · {primary['vessel_class']} · {primary['team']}**", "",
                  primary["action"], primary["reason"], ""]
    lines += [
        "| Kapal | Indikasi freight (USD/MT) | Total biaya (USD) | Durasi (hari) |",
        "|---|---:|---:|---:|"]
    for name, scenarios in result["classes"].items():
        row = scenarios["nominal"]
        if row["feasible"]:
            lines.append(f"| {name} | {n(row['minimum_offer_usd_mt'])} | {n(row['total_usd'])} | {n(row['days'])} |")
        else:
            status = "Input perlu diperiksa" if row.get("error") else "Kapasitas tidak cukup"
            lines.append(f"| {name} | {status} | — | — |")
    lines += ["", "## Dampak tarif jual", ""]
    commercial = [(name, rows["nominal"].get("commercial")) for name, rows in result["classes"].items()]
    priced = [(name, offer) for name, offer in commercial if offer is not None]
    if priced:
        lines += ["| Indikator | " + " | ".join(name for name, _ in priced) + " |",
                  "|---|" + "---:|" * len(priced)]
        for key, label in (("selling_freight_usd_mt", "Tarif jual (USD/MT)"),
                           ("net_freight_revenue_usd", "Pendapatan freight (USD)"),
                           ("surplus_usd", "**Surplus / defisit (USD)**"), ("tce_usd_day", "TCE (USD/hari)")):
            lines.append(f"| {label} | " + " | ".join(n(offer[key]) for _, offer in priced) + " |")
        lines += ["", "Pendapatan jasa freight PILOG menggunakan komisi 0%."]
    elif case.get("selling_freight_usd_mt") is None:
        lines.append("Isi tarif jual untuk menghitung pendapatan freight, surplus atau defisit, dan TCE.")
    else:
        lines.append("Dampak tarif jual belum dapat dihitung sampai muatan nominal layak.")
    lines += ["", "## Biaya voyage", ""]
    if candidates:
        lines += ["| Komponen (USD) | " + " | ".join(row["vessel_class"] for row in candidates) + " |",
                  "|---|" + "---:|" * len(candidates)]
        for key, label in (("hire_usd", "Sewa kapal"), ("bunker_usd", "Bunker"), ("port_da_usd", "Port DA"),
                           ("other_usd", "Biaya lain"), ("total_usd", "**Total**")):
            lines.append(f"| {label} | " + " | ".join(n(row[key]) for row in candidates) + " |")
    else:
        lines.append("Biaya belum dapat dihitung untuk muatan nominal.")
    for name, scenarios in result["classes"].items():
        row = scenarios["nominal"]
        if not row["feasible"]:
            continue
        source = case['sources'].get('profiles.' + name + '.hire_usd_day', case['sources'].get('hire_usd_day', {}))
        status = source.get('status')
        label = ('FIS ' + source.get('benchmark_code', '') + ' · Historis' if status == 'market_benchmark'
                 else 'Input manual' if status == 'manual_override' else source.get('source', 'Nilai awal / input kasus'))
        if status == "market_benchmark" and source.get("scope") == "route_benchmark" and source.get("description"):
            label += " · " + source["description"]
        url = source.get("source_url")
        if status == "market_benchmark" and isinstance(url, str) and REPORT_URL.fullmatch(url):
            label += f" · [Laporan FIS]({url})"
        observed = source.get('observed_on') if status != 'manual_override' else None
        observed = observed or '—'
        lines += ["", f"Sewa {name} **{n(row['hire_rate_usd_day'])} USD/hari** · {clean(label)} · {observed}"]
    if risk:
        lines += exposure_lines(result, clean)
    lines += ["", "## Kapasitas dan tindakan", ""]
    for name, scenarios in result["classes"].items():
        row = scenarios["nominal"]
        checks = row.get("capacity", {}).get("checks", [])
        if checks:
            lines += ["| Pemeriksaan | Status | Batas (MT) |", "|---|---|---:|"]
            for check in checks:
                lines.append(f"| {CHECK[check['code']]} | {STATUS[check['status']]} | {n(check.get('limit_mt'))} |")
            lines.append("")
        if row.get("error"):
            lines += [f"{name} · {input_message(row['error'])}", ""]
    for row in candidates:
        cap = row["capacity"]
        lines.append(f"- {row['vessel_class']}: batas muatan terhitung {n(cap['limit_mt'])} MT; pembatas {CHECK[cap['binding']]}.")
        if not result["classes"][row["vessel_class"]]["maximum"]["feasible"]:
            lines.append("  Batasi jumlah muatan yang ditawarkan atau gunakan kelas kapal yang memenuhi batas atas toleransi.")
        if cap["checks"][2]["status"] == "NOT_MODELLED":
            lines.append("  Lengkapi batas draft kedua pelabuhan sebelum menetapkan jumlah muatan.")
        if row["commercial"] and row["commercial"]["surplus_usd"] < 0:
            lines.append(f"  Tarif jual di bawah biaya. Naikkan minimal {n(row['commercial']['rate_change_to_break_even'], minimum=True)} USD/MT sampai {n(row['minimum_offer_usd_mt'])} USD/MT, atau ubah biaya/operasi.")
    if risk:
        lines += action_lines(risk, case, clean)
    single = len(result["classes"]) == 1
    lines += ["", "## Durasi dan toleransi", "",
              "|" + ("" if single else " Kapal |") + " Skenario | Muatan (MT) | Durasi (hari) | Freight (USD/MT) | Hasil |",
              "|" + ("" if single else "---|") + "---|---:|---:|---:|---|"]
    labels = {"minimum": "Minimum", "nominal": "Nominal", "maximum": "Maksimum"}
    for name, scenarios in result["classes"].items():
        for key, row in scenarios.items():
            status = "Dapat dihitung" if row["feasible"] else clean(row.get("error", "Kapasitas tidak cukup"))
            prefix = "|" if single else f"| {name} |"
            lines.append(f"{prefix} {labels[key]} | {n(row['cargo_mt'])} | {n(row.get('days'))} | {n(row.get('freight_usd_mt'))} | {status} |")
    mode_name = {"factor": "estimasi terms", "calendar": "kalender operasi"}
    lines += ["", f"Muat **{terms_code(load['terms'])}** ({mode_name[load['time_basis']]}) · Bongkar **{terms_code(discharge['terms'])}** ({mode_name[discharge['time_basis']]})."]
    if risk:
        lines += stress_lines(risk, clean)
    lines += ["",
        "### Sumber dan waktu", "",
        f"Fearnpulse terakhir diambil: {price_time(case['market_snapshot'].get('fetched_at'))}.",
        "| Data | Seri / nilai | Tanggal sumber |", "|---|---|---|"]
    for family, quote in case["market_snapshot"]["tc_rates"].items():
        if family in case["profiles"] and family not in result["classes"]:
            continue
        lines.append(f"| TC Rates {family} | {n(quote['value'])} USD/hari; {clean(quote['series'])} | {quote.get('source_observed_on', '—')} |")
    for grade, item in case["fuel"].items():
        manual = case['sources'].get('fuel.' + grade + '.value', {}).get('status') == 'manual_override'
        label = 'input manual' if manual else 'harga pembanding'
        series = "seri pembanding sebelumnya" if manual else "seri pembanding"
        observed = "—" if manual else item.get('source_observed_on', '—')
        market = item.get("market") or "Singapore"
        source = ""
        if item.get("provider") == "Ship & Bunker" and isinstance(market, str) and market in MARKETS:
            source = f" [Ship & Bunker {market}]({market_url(market)})"
        cached = " (data tersimpan)" if item.get("snapshot_status") == "cached" else ""
        lines.append(f"| {grade}, {label} | {n(item['value'])} USD/MT; {series}: {clean(item['series'])}{source}{cached} | {observed or '—'} |")
    sources = {(x["publisher"], x["source_file"], x["observation_date"]) for x in case.get("report_snapshot", {}).get("records", []) if x["product"] == case["commodity"]}
    for publisher, file, date in sorted(sources):
        lines.append(f"| {publisher}, konteks harga barang | {clean(file)} | {date} |")
    bunker_fetched_at = case["fuel"]["VLSFO"].get("fetched_at")
    if bunker_fetched_at:
        lines += ["", f"Harga bunker diambil pada {price_time(bunker_fetched_at)}."]
    distance_source = case['sources'].get('distance_nm', {})
    distance_label = 'Input manual' if distance_source.get('status') == 'manual_override' else distance_source.get('source_reference', 'Input manual')
    lines += ["", f"Jarak: {n(case['distance_nm'])} NM; {clean(distance_label)}.",
        f"Spesifikasi: {clean(case['profile_source']['source_url'])}, versi {clean(case['profile_source']['document_version'])}; nilai tambahan dan perubahan manual tersedia dalam paket kasus."]
    verification = case["profile_source"].get("live_verification")
    if verification:
        status = ("cocok dengan profil tersimpan" if verification["status"] == "verified"
                  else "belum terverifikasi, memakai profil tersimpan")
        lines.append(f"Pemeriksaan Baltic {price_time(verification['checked_at'])} · {status}.")
    lines.append("")
    return "\n".join(lines)
