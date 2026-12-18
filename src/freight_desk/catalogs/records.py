"""Validation for reviewed catalog files."""
from datetime import date
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator


Code = Annotated[str, StringConstraints(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}$")]
Label = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
Positive = Annotated[Decimal, Field(gt=0, max_digits=18, decimal_places=8)]
VesselClass = Literal["Handysize", "Supramax", "SR", "Handy SR", "Tug", "Barge"]
Dataset = Literal["ports", "commodities", "vessels"]


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Source(Record):
    provider: Label
    reference: Annotated[str, StringConstraints(min_length=1, max_length=1000)]
    observed_on: date | None = None
    edition: Label | None = None

    @model_validator(mode="after")
    def require_date_or_edition(self):
        if self.observed_on is None and self.edition is None:
            raise ValueError("Supply an observation date or a source edition.")
        return self


class Named(Record):
    code: Code
    name: Label


class CatalogRecord(Named):
    aliases: list[Label] = Field(default_factory=list, max_length=50)
    source_record_id: Label | None = None


class Berth(Named):
    max_draft_m: Positive | None = None


def require_unique_codes(records):
    if len({record.code for record in records}) != len(records):
        raise ValueError("Duplicate catalog codes in the same list.")


class Terminal(Named):
    berths: list[Berth] = Field(default_factory=list, max_length=200)

    @model_validator(mode="after")
    def unique_berths(self):
        require_unique_codes(self.berths)
        return self


class Port(CatalogRecord):
    country: Label
    locode: Annotated[str, StringConstraints(pattern=r"^[A-Z]{2}[A-Z0-9]{3}$")] | None = None
    djpl_code: Code | None = None
    longitude: Decimal | None = Field(default=None, ge=-180, le=180, max_digits=18, decimal_places=12)
    latitude: Decimal | None = Field(default=None, ge=-90, le=90, max_digits=18, decimal_places=12)
    channel_draft_m: Positive | None = None
    enable_routing: bool = False
    terminals: list[Terminal] = Field(default_factory=list, max_length=200)

    @model_validator(mode="after")
    def check_port(self):
        if (self.longitude is None) != (self.latitude is None):
            raise ValueError("Supply both longitude and latitude.")
        if self.enable_routing and (self.longitude is None or (self.longitude, self.latitude) == (0, 0)):
            raise ValueError("Routing requires reviewed coordinates.")
        require_unique_codes(self.terminals)
        return self


class Commodity(CatalogRecord):
    kind: Literal["dry_bulk", "liquid_bulk", "breakbulk"]
    grade: Label | None = None
    cargo_form: Label | None = None
    imsbc_name: Label | None = None
    imsbc_group: Literal["A", "B", "C", "A+B"] | None = None
    sf_min_m3_mt: Positive | None = None
    sf_max_m3_mt: Positive | None = None
    density_mt_m3: Positive | None = None
    density_basis: Label | None = None
    packaging: Label | None = None
    piece_weight_mt: Positive | None = None
    piece_length_m: Positive | None = None
    piece_width_m: Positive | None = None
    piece_height_m: Positive | None = None

    @model_validator(mode="after")
    def check_commodity(self):
        if (self.kind == "liquid_bulk") != (self.code == "ammonia"):
            raise ValueError("Anhydrous ammonia is the only liquid-bulk entry.")
        if ((self.sf_min_m3_mt is None) != (self.sf_max_m3_mt is None)
                or self.sf_min_m3_mt is not None and self.sf_min_m3_mt > self.sf_max_m3_mt):
            raise ValueError("Supply an ordered stowage-factor range in m³/MT.")
        if self.kind != "dry_bulk" and (self.imsbc_name or self.imsbc_group):
            raise ValueError("IMSBC fields apply to dry bulk.")
        if (self.density_mt_m3 is None) != (self.density_basis is None):
            raise ValueError("A density value requires its measurement or planning basis.")
        if self.kind != "breakbulk" and any((self.packaging, self.piece_weight_mt,
                                             self.piece_length_m, self.piece_width_m, self.piece_height_m)):
            raise ValueError("Piece and packaging fields apply to breakbulk.")
        return self


class Vessel(CatalogRecord):
    kind: VesselClass
    flag: Annotated[str, StringConstraints(pattern=r"^[A-Z]{2}$")] | None = None
    imo: Annotated[str, StringConstraints(pattern=r"^[1-9][0-9]{6}$")] | None = None
    mmsi: Annotated[str, StringConstraints(pattern=r"^[1-9][0-9]{8}$")] | None = None
    registration_authority: Label | None = None
    registration_number: Label | None = None
    dwt_mt: Positive | None = None
    owner: Label | None = None
    operator: Label | None = None

    @model_validator(mode="after")
    def check_identification(self):
        if bool(self.registration_authority) != bool(self.registration_number):
            raise ValueError("Supply the registration authority and number together.")
        if self.imo and sum(int(digit) * weight for digit, weight in zip(self.imo[:6], range(7, 1, -1))) % 10 != int(self.imo[-1]):
            raise ValueError("Invalid IMO check digit.")
        if self.kind in ("Tug", "Barge") and self.registration_authority != "DJPL":
            raise ValueError("Tug and barge records require Indonesian DJPL registration.")
        if not (self.imo or self.mmsi or self.registration_number):
            raise ValueError("Supply an IMO, MMSI, or documented registration identifier.")
        return self


class Batch(Record):
    dataset: Dataset
    source: Source
    vessel_origin: Literal["external_registry", "local_curated"] = "external_registry"
    records: list[dict] = Field(min_length=1, max_length=5000)
