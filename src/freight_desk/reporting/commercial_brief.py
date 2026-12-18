"""Presentation only: every amount and action comes from engine/rules."""
from freight_desk.reporting.formatting import input_message, number_text as n, price_time
from freight_desk.calculations.freight_desk import forward_freight_curve
from freight_desk.models.freight_desk import case_commodity_label, is_current_gas, terms_code
from freight_desk.sources.freightx import REPORT_URL
from freight_desk.sources.shipandbunker import MARKETS, market_url

def clean(value):
    return str(value).replace("|", "/").replace("\r", " ").replace("\n", " ")

STATUS = {"PASS": "Lolos", "FAIL": "Tidak lolos", "NOT_MODELLED": "Belum dimodelkan",
          "ESTIMATED_PASS": "Lolos pendekatan TPC", "PARTIAL_ESTIMATE": "Batas satu port saja",
          "UNVERIFIED": "Belum terverifikasi", "INDICATIVE_PASS": "Lolos batas estimasi"}
CHECK = {"WEIGHT": "Berat", "VOLUME": "Ruang palka", "DRAFT": "Draft", "DOCUMENTED_CARGO_LIMIT": "Batas muatan dari dokumen",
         "GROSS_DWT": "Batas atas DWT", "DRAFT_LOAD": "Draft pelabuhan muat", "DRAFT_DISCHARGE": "Draft pelabuhan bongkar",
         "WEIGHT_BASIS": "Dasar berat kapal"}
GAS_CHECK = {**CHECK, "VOLUME": "Volume tangki", "HEEL_DENSITY": "Densitas heel",
             "TANK_CAPACITY": "Kapasitas tangki",
             "VESSEL_NH3": "Kapal untuk NH₃", "TERMINAL_LOAD": "Terminal muat", "TERMINAL_DISCHARGE": "Terminal bongkar",
             "HEEL": "Sisa muatan di tangki (heel)", "DOCUMENTED_LIMIT_BASIS": "Basis batas muat dari dokumen",
             "TANK_BASIS": "Dokumen basis volume tangki", "WEIGHT_CONDITION": "Dokumen kondisi berat kapal"}
GAS_CAPACITY_CHECKS = {"WEIGHT", "VOLUME", "GROSS_DWT", "DOCUMENTED_CARGO_LIMIT", "DRAFT_LOAD", "DRAFT_DISCHARGE"}


def commercial_brief(result, market=None):
    case, rec = result["case"], result["recommendation"]
    load, discharge = case["ports"]["load"], case["ports"]["discharge"]
    route = " → ".join(", ".join(clean(port[key]) for key in ("name", "country") if port[key])
                       for port in (load, discharge))
    current_gas = is_current_gas(case)
    cargo_label = clean(case_commodity_label(case))
    checks_labels = GAS_CHECK if current_gas else {**CHECK, "VOLUME": "Volume tangki (98%)"} if case["commodity"] == "ammonia" else CHECK
    candidates = [result["classes"][name]["nominal"] for name in rec["selected"]]
    lines = ["# Commercial Brief", "",
        f"**{route}** · {cargo_label} · {n(case['cargo_mt'])} MT",
        "", f"Dihitung {price_time(result['calculated_at'])} · Satu arah (PoL → PoD)", "",
        "## Rekomendasi", "", f"**{rec['action']}**", ""]
    cargo = case.get("commodity_snapshot")
    if isinstance(cargo, dict) and cargo.get("kind") == "breakbulk":
        lines += ["Estimasi breakbulk menggunakan model dry bulk dan stowage factor yang dimasukkan pengguna.", ""]
    if market is None:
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
    if market:
        lines += ["", "## Pembanding pasar", "",
                  "| Jenis | Komoditas | Rute / pasar | Muatan (MT) | USD/MT | Sumber |",
                  "|---|---|---|---:|---:|---|"]
        for name, scenarios in result["classes"].items():
            row = scenarios["nominal"]
            indication = n(row.get("minimum_offer_usd_mt")) if row["feasible"] else "—"
            lines.append(f"| Indikasi freight | {cargo_label} | {name} | {n(row['cargo_mt'])} | {indication} | Freight Desk |")
        for row in [*market["voyages"], *market["prices"]]:
            kind = "Freight pasar" if row["kind"] == "freight" else "Harga " + row["basis"]
            price = n(row["low"]) if row["low"] == row["high"] else f"{n(row['low'])}–{n(row['high'])}"
            label = clean(row["label"])
            if row.get("route_scope") == "destination":
                label += " (asal berbeda)"
            lines.append(f"| {kind} | {row['product_label']} | {label} | {n(row.get('cargo_mt'))} | {price} | {row['publisher']} · {row['observation_date']} |")
        if not market["voyages"] and not market["prices"]:
            lines.append("| — | — | Pembanding untuk rute ini belum tersedia. | — | — | — |")
    commercial = [(name, rows["nominal"].get("commercial")) for name, rows in result["classes"].items()]
    priced = [(name, offer) for name, offer in commercial if offer is not None]
    lines += ["", "## Dampak tarif jual", ""]
    if priced:
        lines += ["| Indikator | " + " | ".join(name for name, _ in priced) + " |",
                  "|---|" + "---:|" * len(priced)]
        for key, label in (("selling_freight_usd_mt", "Tarif jual (USD/MT)"),
                           ("net_freight_revenue_usd", "Pendapatan freight (USD)"),
                           ("surplus_usd", "**Surplus / defisit (USD)**"), ("tce_usd_day", "TCE (USD/hari)")):
            lines.append(f"| {label} | " + " | ".join(n(offer[key]) for _, offer in priced) + " |")
        lines += ["", "Pendapatan jasa freight menggunakan komisi 0%."]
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
        if any(case["sources"].get(f"ports.{side}.port_da_usd", {}).get("status") == "default_assumption"
               for side in ("load", "discharge")):
            lines += ["", "Biaya pelabuhan memakai nilai awal estimasi."]
    else:
        lines.append("Biaya belum dapat dihitung untuk muatan nominal.")
    for name, scenarios in result["classes"].items():
        row = scenarios["nominal"]
        if not row["feasible"]:
            continue
        if quote := row.get("forward_hire_quote"):
            proxy = " · Proxy Ultramax" if name == "Ultramax" or case["formula_version"] == "FD.3" and name == "Supramax" else ""
            cached = " · Data tersimpan" if quote["cached"] else ""
            lines += ["", f"Sewa {name} **{n(row['hire_rate_usd_day'])} USD/hari** · FFA {quote['month']} "
                      f"· {clean(quote['provider'])} {quote['series']} · {quote['observed_on']}{proxy}{cached}."]
            continue
        source = case['sources'].get('profiles.' + name + '.hire_usd_day', case['sources'].get('hire_usd_day', {}))
        status = source.get('status')
        if status == "market_benchmark":
            provider = source.get("provider")
            label = ("FreightX " + clean(source.get("benchmark_code", "")) if provider == "FreightX"
                     else "Tarif dari kasus tersimpan")
            if source.get("scope") == "class_proxy":
                label += " · Estimasi Ultramax 63.500 DWT"
            if provider == "FreightX" and source.get("source_url") == REPORT_URL:
                label += f" · [Laporan]({REPORT_URL})"
        else:
            label = "Input manual" if status == "manual_override" else "Nilai awal untuk estimasi"
        observed = source.get('observed_on') if status != 'manual_override' else None
        if current_gas:
            profile = case["profiles"][name]
            label = profile.get("hire_source") or "Tarif sewa diisi manual"
            observed = profile.get("hire_observed_on")
        observed = observed or '—'
        lines += ["", f"Sewa {name} **{n(row['hire_rate_usd_day'])} USD/hari** · {clean(label)} · {observed}"]
    for name in result["classes"]:
        forward = forward_freight_curve(case, name, result["classes"][name]["nominal"])
        if not forward or not forward["points"]:
            continue
        lines.extend(forward_table(forward, name, "Freight", "USD/MT", "freight_usd_mt"))
        lines.extend(forward_table(forward, name, "Hire Rate", "USD/hari", "usd_day"))
    lines += ["", "## Kapasitas dan tindakan", ""]
    for name, scenarios in result["classes"].items():
        row = scenarios["nominal"]
        checks = row.get("capacity", {}).get("checks", [])
        if current_gas:
            checks = [check for check in checks if check["code"] in GAS_CAPACITY_CHECKS or check["status"] == "FAIL"]
        if checks:
            lines += ["| Pemeriksaan | Status | Batas (MT) |", "|---|---|---:|"]
            for check in checks:
                lines.append(f"| {checks_labels[check['code']]} | {STATUS[check['status']]} | {n(check.get('limit_mt'))} |")
            lines.append("")
        if row.get("error"):
            lines += [f"{name} · {input_message(row['error'])}", ""]
    for row in candidates:
        cap = row["capacity"]
        if cap.get("requested_cargo_mt") is not None:
            bound = "Batas atas estimasi" if cap["capacity_is_provisional"] else "Kapasitas muat"
            limiting = ", ".join(checks_labels[code] for code in cap["binding_constraints"])
            lines += [f"- Muatan diminta {n(cap['requested_cargo_mt'])} MT · volume dibutuhkan {n(cap['volume_required_m3'])} m³.",
                      f"- {bound} {n(cap['limit_mt'])} MT ({limiting}) · sisa terhadap batas {n(cap['cargo_headroom_mt'])} MT.",
                      f"- Dasar tagihan freight {n(row['freight_paying_cargo_mt'])} MT."]
            if not current_gas and cap["unverified_checks"]:
                lines.append("- Konfirmasi: " + ", ".join(checks_labels[key] for key in cap["unverified_checks"]) + ".")
        else:
            lines.append(f"- {row['vessel_class']}: batas muatan terhitung {n(cap['limit_mt'])} MT; pembatas {checks_labels[cap['binding']]}.")
        maximum = result["classes"][row["vessel_class"]]["maximum"]
        if maximum["status"] == "CAPACITY_FAIL":
            lines.append(f"  Indikasi untuk {n(row['cargo_mt'])} MT. Toleransi +{n(case['tolerance_percent'])}% "
                         f"({n(maximum['cargo_mt'])} MT) melebihi kapasitas kapal.")
        if not current_gas and cap.get("requested_cargo_mt") is None and cap["checks"][2]["status"] == "NOT_MODELLED":
            lines.append("  Lengkapi batas draft kedua pelabuhan sebelum menetapkan jumlah muatan.")
        if row["commercial"] and row["commercial"]["surplus_usd"] < 0:
            lines.append(f"  Tarif jual di bawah biaya. Naikkan minimal {n(row['commercial']['rate_change_to_break_even'], minimum=True)} USD/MT sampai {n(row['minimum_offer_usd_mt'])} USD/MT, atau ubah biaya/operasi.")
    single = len(result["classes"]) == 1
    lines += ["", "## Durasi dan toleransi", "",
              "|" + ("" if single else " Kapal |") + " Skenario | Muatan (MT) | Durasi (hari) | Indikasi freight (USD/MT) | Hasil |",
              "|" + ("" if single else "---|") + "---|---:|---:|---:|---|"]
    labels = {"minimum": "Minimum", "nominal": "Nominal", "maximum": "Maksimum"}
    for name, scenarios in result["classes"].items():
        for key, row in scenarios.items():
            status = ("Estimasi awal" if row["status"] == "PROVISIONAL" else
                      "Kompatibilitas tidak sesuai" if row["status"] == "COMPATIBILITY_FAIL" else
                      "Dapat dihitung" if row["feasible"] else
                      input_message(row["error"]) if row.get("error") else "Kapasitas tidak cukup")
            prefix = "|" if single else f"| {name} |"
            lines.append(f"{prefix} {labels[key]} | {n(row['cargo_mt'])} | {n(row.get('days'))} | {n(row.get('minimum_offer_usd_mt'))} | {status} |")
    if candidates:
        lines += ["", "| Kelas kapal | Kecepatan (knot) | Berlayar (hari) | Operasi muat (hari) | Operasi bongkar (hari) |",
                  "|---|---:|---:|---:|---:|"]
        for row in candidates:
            name = row["vessel_class"]
            speed = row.get("legs", {}).get("laden", {}).get("speed_knots", case["profiles"][name]["speed_knots"])
            port_times = row["port_times"]
            lines.append(f"| {name} | {n(speed)} | {n(row['sea_days'])} | {n(port_times['load']['operation_days'])} "
                         f"| {n(port_times['discharge']['operation_days'])} |")
    if not current_gas:
        mode_name = {"factor": "estimasi terms", "calendar": "kalender operasi"}
        lines += ["", f"Muat **{terms_code(load['terms'])}** ({mode_name[load['time_basis']]}) · Bongkar **{terms_code(discharge['terms'])}** ({mode_name[discharge['time_basis']]})."]
    lines += ["",
        "### Sumber dan waktu", "",
        f"Fearnpulse terakhir diambil: {price_time(case['market_snapshot'].get('fetched_at'))}.",
        "| Data | Seri / nilai | Tanggal sumber |", "|---|---|---|"]
    gas = case["commodity"] == "ammonia"
    market_rates = case["market_snapshot"].get("gas_rates" if gas else "tc_rates", {})
    for family, quote in market_rates.items():
        if family not in result["classes"]:
            continue
        title, unit = ("Sewa LPG", "USD/bulan") if gas else ("TC 1 tahun", "USD/hari")
        lines.append(f"| {title} {family} | {n(quote['value'])} {unit} | {clean(quote['source_observed_on'])} |")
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
    lines += ["", f"Jarak: {n(case['distance_nm'])} NM; {clean(distance_label)}."]
    if current_gas:
        for family in result["classes"]:
            source = case["sources"].get(f"profiles.{family}.tank_m3", {}).get("source")
            if source:
                lines.append(f"- Sumber volume tangki {clean(family)}: {clean(source)}.")
        gas_assumptions(lines, case, candidates)
    else:
        lines.append(f"Spesifikasi: {clean(case['profile_source']['source_url'])}, versi {clean(case['profile_source']['document_version'])}; nilai tambahan dan perubahan manual tersedia dalam paket kasus.")
    verification = case["profile_source"].get("live_verification")
    if verification:
        status = ("cocok dengan profil tersimpan" if verification["status"] == "verified"
                  else "belum terverifikasi, memakai profil tersimpan")
        lines.append(f"Pemeriksaan Baltic {price_time(verification['checked_at'])} · {status}.")
    lines.append("")
    return "\n".join(lines)


def forward_table(forward, vessel, label, unit, field):
    lines = ["", f"### {label} berdasarkan FFA · {vessel}", "",
             f"| Bulan | {label} ({unit}) | Kontrak | Sumber dan tanggal quote |",
             "|---|---:|---|---|"]
    active = (forward.get("selected") or {}).get("month") if forward["status"] == "applied" else None
    for point in forward["points"]:
        month = point["month"]
        if point.get("usd_day") is None:
            lines.append(f"| {month} | - | - | Belum tersedia |")
            continue
        bounds = point.get("range", {})
        low, high = bounds.get("low", point), bounds.get("high", point)
        value = displayed_range(low, high, field, minimum=field == "freight_usd_mt")
        contract = point.get("contract_period", month)
        sources = [forward_source(low)]
        if (upper := forward_source(high)) != sources[0]:
            sources = [f"Low {sources[0]}", f"High {upper}"]
        if month == active:
            month += " (laycan)"
        lines.append(f"| {month} | {value} | {point['series']} {contract} | {' / '.join(sources)} |")
    return lines


def displayed_range(low, high, field, *, minimum=False):
    floor = n(low.get(field), minimum=minimum)
    ceiling = n(high.get(field), minimum=minimum)
    return floor if floor == ceiling else f"{floor}–{ceiling}"


def forward_source(point):
    source = f"[{clean(point['provider'])}]({point['source_url']})"
    if point.get("observed_on"):
        source += f" · {point['observed_on']}"
    if point.get("delay_minutes"):
        source += f" · Delay {point['delay_minutes']} menit"
    if point.get("cached"):
        source += " · Data tersimpan"
    return source


def gas_assumptions(lines, case, candidates):
    gas = case["gas"]
    density = clean(gas["density_mt_m3"]).replace(".", ",")
    source = case["sources"].get("gas.density_mt_m3", {})
    density_source = "Input manual" if source.get("status") == "manual_override" else gas["density_source"]
    lines += ["",
              f"**Densitas NH₃:** {density} MT/m³ · {clean(density_source)}."]
    if not gas.get("density_condition"):
        lines.append("- Kondisi aktual untuk densitas belum dicatat.")
    if gas.get("density_condition"):
        lines.append("- " + clean(gas["density_condition"]))
    for side, label in (("load", "Terminal muat"), ("discharge", "Terminal bongkar")):
        port = case["ports"][side]
        if port.get("draft_limit_m") is not None:
            lines.append(f"- {label} · batas draft {n(port['draft_limit_m'])} m.")
        if port.get("transfer_method") != "fixed_days":
            time_basis = port.get("time_basis") or ("calendar" if port.get("transfer_hours_basis") == "working" else "factor")
            term = terms_code(port.get("terms", "SHINC"))
            basis = "kalender operasi" if time_basis == "calendar" else "estimasi terms"
            lines.append(f"- {label} · {term} ({basis}) · margin waktu {n(port.get('time_margin_percent') or '0')}%.")
        if port.get("terminal_reference") or port.get("compatibility_reference"):
            sources = " · ".join(clean(port[key]) for key in
                                 ("terminal_reference", "compatibility_reference", "compatibility_observed_on")
                                 if port.get(key))
            lines.append(f"- {label}: {sources}.")
    for row in candidates:
        cap = row["capacity"]
        profile = case["profiles"][row["vessel_class"]]
        lines += ["", f"**{row['vessel_class']}** · Muatan untuk tagihan {n(row['payable_mt'])} MT "
                  f"({'sesuai muatan' if row['payable_basis'] == 'loaded' else 'basis kontrak'}).",
                  f"- Volume muatan {n(cap['volume_required_m3'])} m³ · volume tangki pakai {n(cap['usable_volume_m3'])} m³."]
        if cap.get("usable_tank_fraction") is not None:
            basis = ("terverifikasi sesuai kondisi" if cap.get("tank_loading_basis_status") == "approved_matching_condition"
                     else "asumsi estimasi")
            lines.append(f"- Fraksi volume tangki {n(cap['usable_tank_fraction'] * 100)}% dari volume geometris ({basis}).")
        else:
            lines.append("- Basis volume tangki pakai dari input.")
        lines.append(f"- Konsumsi: VLSFO {n(row['vlsfo_mt'])} MT · LSMGO {n(row['lsmgo_mt'])} MT.")
        tank_total = cap.get("gross_tank_utilisation_pct")
        tank_limit = cap.get("usable_limit_utilisation_pct")
        if cap.get("requested_cargo_mt") is not None:
            total_usable = cap.get("total_usable_utilisation_pct")
            if total_usable is not None:
                lines.append(f"- Tangki terisi {n(total_usable)}% dari volume pakai, termasuk heel.")
            elif tank_limit is not None:
                lines.append("- Total utilisasi tangki belum diketahui karena volume heel belum tersedia.")
            if tank_limit is not None:
                lines.append(f"- Muatan baru saja: {n(tank_limit)}% dari volume pakai.")
        elif tank_limit is not None:
            total = f"{n(tank_total)}% dari volume total · " if tank_total is not None else ""
            lines.append(f"- Tangki terisi {total}{n(tank_limit)}% dari batas volume estimasi.")
        if profile.get("tank_basis_reference"):
            lines.append("- Dokumen tangki: " + clean(profile["tank_basis_reference"]) + ".")
        if profile.get("weight_condition"):
            lines.append("- Kondisi berat kapal: " + clean(profile["weight_condition"]) + ".")
        if profile.get("compatibility_reference"):
            evidence = " · ".join(clean(profile[key]) for key in
                                  ("compatibility_reference", "compatibility_observed_on") if profile.get(key))
            lines.append("- Bukti kompatibilitas kapal: " + evidence + ".")
        if cap["unverified_checks"]:
            lines.append("- Konfirmasi: " + ", ".join(GAS_CHECK[key] for key in cap["unverified_checks"]) + ".")
        if row.get("unverified_operations"):
            labels = {"load": "data terminal muat",
                      "discharge": "data terminal bongkar", "HIRE_QUOTATION": "sumber dan tanggal tarif sewa",
                      "HIRE_MARKET_PROXY": "tarif sewa kapal aktual"}
            lines.append("- Konfirmasi dasar biaya: " + ", ".join(labels[key] for key in row["unverified_operations"]) + ".")
