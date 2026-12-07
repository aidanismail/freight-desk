"""Pure presentation of numbers and recorded instants; no business calculation."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_CEILING, ROUND_FLOOR, localcontext


INPUT_MESSAGES = {
    "SAME_PORT": "Pilih pelabuhan muat dan bongkar yang berbeda.",
    "INVALID_DISTANCE": "Isi jarak laut lebih dari 0 NM.",
    "INVALID_CARGO_OR_TOLERANCE": "Isi muatan lebih dari 0 MT dan toleransi dari 0 sampai kurang dari 100%.",
    "INVALID_PORT_TERMS_OR_RATE": "Periksa laytime terms dan isi kapasitas muat serta bongkar lebih dari 0 MT/hari.",
    "INVALID_BULK_CAPACITY": "Periksa DWT, volume palka, dan berat yang dialokasikan untuk bunker serta perlengkapan kapal.",
    "INVALID_CARGO_CAPACITY": "Periksa DWT, kapasitas volume kapal, dan alokasi berat bunker serta perlengkapan kapal.",
    "INVALID_CAPACITY_EVIDENCE": "Periksa format dokumen batas muat pada paket kasus.",
    "INVALID_DWCC": "DWCC tidak boleh melebihi DWT.",
    "OFFER_CAPACITY_FAIL": "Muatan maksimum sesuai toleransi melebihi kapasitas kapal. Sesuaikan muatan atau toleransi.",
    "OFFER_CAPACITY_INPUT_REQUIRED": "Lengkapi spesifikasi kapal dan batas muat untuk memeriksa kapasitas.",
    "OFFER_COMPATIBILITY_FAIL": "Kapal atau terminal tidak sesuai untuk amonia.",
    "INVALID_STOWAGE_FACTOR": "Isi stowage factor lebih dari nol.",
    "INVALID_DRAFT_SCREEN": "Periksa batas draft pelabuhan, summer draft, dan TPC.",
    "INVALID_DISTANCE_OR_SPEED": "Isi jarak laut dan kecepatan kapal lebih dari nol.",
    "HIRE_MUST_BE_POSITIVE": "Isi tarif sewa kapal lebih dari 0 USD/hari.",
    "INVALID_LAYCAN_DATE": "Tanggal awal laycan tidak valid.",
    "FFA_MONTH_UNAVAILABLE": "Quote FFA bulanan untuk laycan belum tersedia.",
    "FFA_OUTSIDE_HORIZON": "Laycan di luar batas tiga bulan untuk estimasi FFA.",
    "INVALID_OR_DUPLICATE_OTHER_COST": "Periksa biaya tambahan dan hapus baris yang ganda.",
    "CASE_PACKAGE_HASH_MISMATCH": "Isi file kasus telah berubah. Buka file asli yang diekspor dari Freight Desk.",
    "GAS_TRANSFER_REQUIRED": "Pilih metode transfer di terminal muat dan bongkar.",
    "GAS_CAPACITY_INPUT_REQUIRED": "Isi volume serta basis kapasitas tangki.",
    "GAS_PORT_FUEL_BASIS_REQUIRED": "Pilih basis konsumsi bahan bakar di pelabuhan.",
    "INCOMPATIBLE_GAS_HIRE_BENCHMARK": "Gunakan quotation sewa kapal gas sesuai kelas kapal.",
    "CHOOSE_DWCC_OR_ALLOWANCE": "Isi DWCC atau total berat selain muatan. Gunakan satu basis.",
    "INVALID_USABLE_TANK_FRACTION": "Isi fraksi volume tangki lebih dari 0 sampai dengan 1.",
    "INVALID_CALENDAR_WINDOWS": "Isi jam kerja terminal yang valid.",
    "GAS_ACTIVITY_STAGE_REQUIRED": "Pilih posisi aktivitas tambahan dalam voyage.",
    "LEGACY_AMMONIA_CASE_REQUIRED": "Buka kasus amonia FD.4 untuk menyalinnya ke model baru.",
}
FIELD_LABELS = {
    "cargo_mt": "muatan", "tolerance_percent": "toleransi muatan", "distance_nm": "jarak laut",
    "handling_rate": "kapasitas muat dan bongkar harian", "SF": "stowage factor", "grain_m3": "volume palka",
    "speed_knots": "kecepatan kapal", "hire_usd_day": "tarif sewa kapal",
    "dwt_mt": "DWT", "bunkers_allowance_mt": "alokasi berat bunker",
    "constants_allowance_mt": "alokasi berat constants kapal", "tpc_mt_cm": "TPC",
    "summer_draft_m": "summer draft", "volume tangki": "volume tangki",
    "selling_freight_usd_mt": "tarif jual freight", "time_margin_percent": "margin waktu",
    "Gas TC hire USD/day": "tarif sewa kapal gas (USD/hari)", "load.port_da_usd": "DA terminal muat",
    "discharge.port_da_usd": "DA terminal bongkar", "transfer_value": "laju atau durasi transfer",
    "tank_m3": "volume tangki", "VLSFO": "harga VLSFO", "LSMGO": "harga LSMGO",
    "density_mt_m3": "densitas amonia (MT/m³)",
}


def input_message(error, default="Periksa nilai dan format input."):
    code, _, field = str(error).partition(":")
    if code in INPUT_MESSAGES:
        return INPUT_MESSAGES[code]
    if code in ("INVALID_NUMBER", "INVALID_RANGE") and field in FIELD_LABELS:
        return "Periksa nilai " + FIELD_LABELS[field] + "."
    message = str(error)
    return message if " " in code and not code.isupper() else default


def number_text(value, *, minimum=False) -> str:
    """Show two Indonesian decimals, rounding down except for a required minimum."""
    try:
        value = Decimal(str(value))
        if not value.is_finite():
            return "—"
        with localcontext() as context:
            context.prec = max(context.prec, len(value.as_tuple().digits), value.adjusted() + 4)
            value = value.quantize(Decimal("0.01"), rounding=ROUND_CEILING if minimum else ROUND_FLOOR)
        return format(value, ",.2f").translate(str.maketrans({",": ".", ".": ","}))
    except (InvalidOperation, ValueError, TypeError):
        return "—"


def percent_text(value) -> str:
    try:
        value = Decimal(str(value))
        if not value.is_finite():
            return "—"
        with localcontext() as context:
            context.prec = max(context.prec, len(value.as_tuple().digits), value.adjusted() + 6)
            value = value.quantize(Decimal("0.0001"), rounding=ROUND_FLOOR)
        return format(value, ".2%").replace(".", ",")
    except (InvalidOperation, ValueError, TypeError):
        return "—"


def price_time(value) -> str:
    if not value:
        return "Tidak tersedia"
    try:
        instant = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if instant.tzinfo is None:
            return str(value)
        return instant.astimezone(timezone(timedelta(hours=7))).strftime("%d %b %Y %H:%M:%S WIB")
    except (ValueError, TypeError):
        return str(value)
