"""Versioned input catalog. Factors transcribed from supplied CMN screenshots."""
import re

SCHEMA = "FREIGHT-DESK.1"
SUPPORTED_SCHEMAS = (SCHEMA, "PILOG-FREIGHT.1")
FORMULA = "FD.4"
GAS_FORMULA = "FD.5"
CAPACITY_POLICY = "CAP.2"
LEGACY_VESSELS = ("Handysize", "Supramax")
DRY_VESSELS = (*LEGACY_VESSELS, "Ultramax")
GAS_VESSELS = ("SR", "Handy SR")
VESSEL_CLASSES = (*DRY_VESSELS, *GAS_VESSELS)
GRADES = ("VLSFO", "LSMGO")
AMMONIA = "ammonia"
AMMONIA_DENSITY_MT_M3 = "0.684"
GAS_DENSITY_MT_M3 = "0.6814"
GAS_FILL_FRACTION = "0.98"
AMMONIA_VOYAGE_SCOPE = "laden_only"
FULL_TOLERANCE_SELECTION = "full_tolerance"
CLASS_HIRE_FORMULAS = ("FD.3", FORMULA, GAS_FORMULA)
GAS_FORMULAS = (FORMULA, GAS_FORMULA)


def is_current_gas(case):
    return case.get("formula_version") == GAS_FORMULA and case.get("commodity") == AMMONIA


def supports_full_tolerance_selection(case):
    return is_current_gas(case) or (case.get("formula_version") == FORMULA and case.get("commodity") != AMMONIA)


def vessel_families(case):
    if case.get("formula_version") not in GAS_FORMULAS:
        return LEGACY_VESSELS
    return GAS_VESSELS if case.get("commodity") == AMMONIA else DRY_VESSELS

COMMODITIES = {
    "urea_granular": "Urea granular",
    "ammonium_sulphate": "Ammonium sulphate / ZA",
    "ammonium_chloride": "Ammonium chloride",
    AMMONIA: "Amonia",
}


def case_commodity_label(case):
    return COMMODITIES.get(case["commodity"]) or case["commodity_snapshot"]["name"]


def valid_case_commodity(case):
    code = case.get("commodity")
    if not isinstance(code, str):
        return False
    if code in COMMODITIES:
        return case.get("commodity_snapshot") is None
    cargo = case.get("commodity_snapshot")
    return (isinstance(cargo, dict) and cargo.get("code") == code
            and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}", code) is not None
            and cargo.get("kind") in ("dry_bulk", "breakbulk")
            and isinstance(cargo.get("name"), str) and 0 < len(cargo["name"].strip()) <= 200)
# Exclusions are local weekday/minute boundaries; Monday=0, Sunday=6.
# Factors are source observations, not universal contractual coefficients.
_ROWS = [
    ("CQD1", "Customary Quick Despatch SHINC", "1", None),
    ("FHEX1", "Friday & holidays excluded", "1.1667", (4, 0, 5, 0)),
    ("FHEX2", "Wednesday 17:00–Saturday 08:00 excluded", "1.6", (2, 1020, 5, 480)),
    ("FHEX3", "Friday 12:00–Sunday 08:00 excluded", "1.3548", (4, 720, 6, 480)),
    ("FHEX4", "Friday 12:00–Monday 08:00 excluded", "1.68", (4, 720, 7, 480)),
    ("FHINC", "Friday & holidays included", "1", None),
    ("SHEX0", "Sunday & holidays excluded", "1.1667", (6, 0, 7, 0)),
    ("SHEX1", "Saturday 12:00–Sunday 24:00 excluded", "1.2727", (5, 720, 7, 0)),
    ("SHEX10", "Saturday 18:00–Monday 08:00 excluded", "1.2923", (5, 1080, 7, 480)),
    ("SHEX2", "Saturday 12:00–Monday 08:00 excluded", "1.3548", (5, 720, 7, 480)),
    ("SHEX3", "Friday 24:00–Sunday 24:00 excluded", "1.4", (5, 0, 7, 0)),
    ("SHEX4", "Friday 17:00–Sunday 24:00 excluded", "1.4867", (4, 1020, 7, 0)),
    ("SHEX5", "Friday 24:00–Monday 08:00 excluded", "1.5", (5, 0, 7, 480)),
    ("SHEX6", "Friday 17:00–Monday 08:00 excluded", "1.6", (4, 1020, 7, 480)),
    ("SHEX7", "Friday 20:00–Monday 08:00 excluded", "1.55", (4, 1200, 7, 480)),
    ("SHEX8", "Saturday 14:00–Sunday 24:00 excluded", "1.3333", (5, 840, 7, 0)),
    ("SHEX9", "Saturday 17:00–Monday 08:00 excluded", "1.3023", (5, 1020, 7, 480)),
    ("SHINC", "Sunday & holidays included", "1", None),
    ("SSINCHEX", "Saturday & Sunday included; holidays excluded", "1.04", None),
    ("THEX", "Thursday 12:00–Sunday 08:00 excluded", "1.68", (3, 720, 6, 480)),
    ("THEX1", "Thursday 16:00–Sunday 08:00 excluded", "1.615", (3, 960, 6, 480)),
    ("THEX2", "Thursday 17:00–Saturday 08:00 excluded", "1.3", (3, 1020, 5, 480)),
    ("THEX3", "Thursday 12:00–Saturday 08:00 excluded", "1.35", (3, 720, 5, 480)),
]
TERMS = {
    code: {"label": label, "factor": factor, "excluded_interval": interval,
           "source": ("User confirmation 2026-11-13 :: THEX3 Thu 12:00–Sat 08:00 EXCL 1.35"
                      if code == "THEX3" else
                      "docs/UI References/" + ("terms_1.jpeg" if i < 11 else "term_2.jpeg"))}
    for i, (code, label, factor, interval) in enumerate(_ROWS)
}

TERMS_VERSION = "CMN-TERMS.2"
TERMS_EVIDENCE_SHA256 = {'terms_1.jpeg': '3ca5e0804d24459ff15d5c3a269eee707ce0eaf4790028c75541f5a39c79169d', 'term_2.jpeg': 'd031abcadf2e06013dbcb812566b615820d7916e0c9db4fce4205d08faebd4d9'}
for term in TERMS.values():
    term["source_sha256"] = TERMS_EVIDENCE_SHA256.get(term["source"].rsplit("/",1)[-1])


def terms_catalog(version):
    if version == TERMS_VERSION:
        return TERMS
    if version == "CMN-TERMS.1":
        return {key: value for key, value in TERMS.items() if key != "THEX3"}
    raise ValueError("FORMULA_OR_TERMS_VERSION_MISMATCH")


def terms_code(code):
    return {"FHEX1": "FHEX", "SHEX0": "SHEX", "SHEX3": "SSHEX (SHEX 3)", "CQD1": "CQD 1 (SHINC)"}.get(code, code)


def terms_label(code):
    return f"{terms_code(code)} · {TERMS[code]['label']}"
