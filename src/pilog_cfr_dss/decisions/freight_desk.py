"""Prescriptive option selection; no arithmetic, awards or invented thresholds."""
def recommend(result):
    nominal = [rows["nominal"] for rows in result["classes"].values()]
    feasible = [row for row in nominal if row["feasible"]]
    incomplete = [row["vessel_class"] for row in nominal if row["status"] == "INPUT_ERROR"]
    if not feasible:
        errors = {row.get("error") for row in nominal}
        for code, action in (
                ("FFA_OUTSIDE_HORIZON", "Pilih laycan dalam batas tiga bulan untuk memakai estimasi FFA."),
                ("FFA_MONTH_UNAVAILABLE", "Quote FFA bulanan belum tersedia. Coba perbarui data pasar.")):
            if code in errors:
                return {"action": action, "status": "REVISE", "selected": [], "reasons": [code]}
        if incomplete:
            return {"action": "Lengkapi input kapal untuk menghitung freight.",
                    "status": "REVISE", "selected": [], "reasons": ["VESSEL_INPUT_INCOMPLETE"]}
        if any(row["status"] == "COMPATIBILITY_FAIL" for row in nominal):
            return {"action": "Kapal atau terminal tidak cocok untuk muatan amonia.",
                    "status": "REVISE", "selected": [], "reasons": ["GAS_COMPATIBILITY_FAIL"]}
        return {"action": "Ubah muatan atau profil kapal sebelum melanjutkan.",
                "status": "REVISE", "selected": [], "reasons": ["NO_FEASIBLE_NOMINAL_OPTION"]}
    profitable = [row for row in feasible if row["commercial"] is not None and row["commercial"]["surplus_usd"] >= 0]
    eligible = profitable or feasible
    lowest = min(row["freight_usd_mt"] for row in eligible)
    winners = [row for row in eligible if row["freight_usd_mt"] == lowest]
    names = [row["vessel_class"] for row in winners]
    quote = winners[0]["commercial"]
    negative = quote is not None and quote["surplus_usd"] < 0
    limited = any(result["classes"][name]["maximum"]["status"] == "CAPACITY_FAIL" for name in names)
    limit_action = " Batasi muatan dalam penawaran atau cek kelas kapal yang dapat memenuhi toleransi penuh."
    action = ("Naikkan tarif jual atau ubah biaya/operasi sebelum menawarkan." if negative else
              "Gunakan " + " / ".join(names) + " sebagai dasar penawaran untuk muatan nominal.")
    if result.get("vessel_selection") == "requested" and not negative:
        action = f"Gunakan indikasi freight {names[0]} untuk muatan nominal."
    basis = {"auto": "NOMINAL_CAPACITY_MATCH", "requested": "USER_SELECTED_VESSEL"}
    reasons = ["FULL_TOLERANCE_CAPACITY_MATCH" if result.get("selection_basis") == "full_tolerance" else
               basis.get(result.get("vessel_selection"), "LOWEST_COST_FEASIBLE_NOMINAL")]
    if limited:
        reasons.append("UPPER_TOLERANCE_NOT_FULLY_FEASIBLE")
        action += limit_action
    if negative:
        reasons.append("SELLING_RATE_BELOW_MODELED_COST")
    if quote is None:
        reasons.append("COST_FLOOR_NOT_PROFIT_FORECAST")
    if len(names) > 1:
        reasons.append("EQUAL_COST_OPTIONS")
    if incomplete:
        reasons.append("VESSEL_INPUT_INCOMPLETE")
        action += " Lengkapi input " + " / ".join(incomplete) + " untuk membandingkan kelas kapal."
    if any(row["capacity"].get("capacity_is_provisional") for row in winners):
        reasons.append("CAPACITY_ASSUMPTIONS_UNVERIFIED")
        action = "Gunakan indikasi sebagai estimasi awal. Konfirmasi batas muat dengan pemilik kapal dan terminal sebelum menawarkan."
        if negative:
            action += " Tarif jual perlu dinaikkan atau biaya voyage ditinjau."
        if limited:
            action += limit_action
        return {"action": action, "status": "PROVISIONAL", "selected": names, "reasons": reasons}
    if result["formula_version"] == "FD.5" and any(row["status"] == "PROVISIONAL" for row in winners):
        reasons.append("GAS_COMPATIBILITY_OR_CAPACITY_UNVERIFIED")
        action = "Gunakan indikasi untuk estimasi awal. Konfirmasi batas muat dan kompatibilitas kapal serta terminal sebelum menawarkan."
        if negative:
            action += " Tarif jual juga perlu dinaikkan atau biaya voyage ditinjau."
        if limited:
            action += limit_action
        return {"action": action, "status": "PROVISIONAL", "selected": names, "reasons": reasons}
    status = "REPRICE" if negative else "LIMIT_QUANTITY" if limited else "PREPARE_OFFER"
    return {"action": action, "status": status,
            "selected": names, "reasons": reasons}
