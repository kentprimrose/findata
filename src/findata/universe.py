"""Investable Universe configuration and Google Sheets tab helpers."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from findata.holdings import CellValue

UNIVERSE_TAB_NAME = "Universe"
UNIVERSE_HEADERS: list[str] = [
    "Symbol",
    "Type",
    "Sleeve",
    "Active",
    "Review",
    "Notes",
]


@dataclass(frozen=True, slots=True)
class UniverseEntry:
    """Single security in the candidate screening universe."""

    symbol: str
    sec_type: str
    sleeve: str
    active: bool = True
    review: bool = False
    notes: str = ""


DEFAULT_UNIVERSE: tuple[UniverseEntry, ...] = (
    # --- Listed BDCs (24 liquid names covering Tier 1 & Tier 2) ---
    UniverseEntry("ARCC", "BDC", "BDC", True, False, "Ares Capital (largest BDC)"),
    UniverseEntry("BBDC", "BDC", "BDC", True, False, "Barings BDC"),
    UniverseEntry("BCSF", "BDC", "BDC", True, False, "Bain Capital Specialty Finance"),
    UniverseEntry("BXSL", "BDC", "BDC", True, False, "Blackstone Secured Lending"),
    UniverseEntry("CGBD", "BDC", "BDC", True, False, "Carlyle Secured Lending"),
    UniverseEntry("CSWC", "BDC", "BDC", True, False, "Capital Southwest (internal)"),
    UniverseEntry("FDUS", "BDC", "BDC", True, False, "Fidus Investment"),
    UniverseEntry("GAIN", "BDC", "BDC", True, False, "Gladstone Investment"),
    UniverseEntry("GBDC", "BDC", "BDC", True, False, "Golub Capital BDC"),
    UniverseEntry("GLAD", "BDC", "BDC", True, False, "Gladstone Capital"),
    UniverseEntry("GSBD", "BDC", "BDC", True, False, "Goldman Sachs BDC"),
    UniverseEntry("HTGC", "BDC", "BDC", True, False, "Hercules Capital (internal)"),
    UniverseEntry("KBDC", "BDC", "BDC", True, False, "Kayne Anderson BDC"),
    UniverseEntry("MAIN", "BDC", "BDC", True, False, "Main Street Capital (internal)"),
    UniverseEntry("MFIC", "BDC", "BDC", True, False, "MidCap Financial Investment"),
    UniverseEntry("MSDL", "BDC", "BDC", True, False, "Morgan Stanley Direct Lending"),
    UniverseEntry("NCDL", "BDC", "BDC", True, False, "Nuveen Churchill Direct Lending"),
    UniverseEntry("NMFC", "BDC", "BDC", True, False, "New Mountain Finance"),
    UniverseEntry("OBDC", "BDC", "BDC", True, False, "Blue Owl Capital Corp"),
    UniverseEntry("OCSL", "BDC", "BDC", True, False, "Oaktree Specialty Lending"),
    UniverseEntry("OTF", "BDC", "BDC", True, False, "Blue Owl Technology Finance"),
    UniverseEntry("PFLT", "BDC", "BDC", True, False, "PennantPark Floating Rate"),
    UniverseEntry("TRIN", "BDC", "BDC", True, False, "Trinity Capital (internal)"),
    UniverseEntry("TSLX", "BDC", "BDC", True, False, "Sixth Street Specialty Lending"),
    # --- CEFs by Systematic Income Peer Sleeve (18 funds, >=3 per sleeve) ---
    UniverseEntry(
        "BBN", "CEF", "CEF: Taxable Muni", True, False, "BlackRock Taxable Muni"
    ),
    UniverseEntry(
        "GBAB", "CEF", "CEF: Taxable Muni", True, False, "Guggenheim Taxable Muni"
    ),
    UniverseEntry(
        "NBB", "CEF", "CEF: Taxable Muni", True, False, "Nuveen Taxable Muni"
    ),
    UniverseEntry(
        "FSCO", "CEF", "CEF: Multi-Sector", True, False, "FS Credit Opportunities"
    ),
    UniverseEntry(
        "PDI", "CEF", "CEF: Multi-Sector", True, False, "PIMCO Dynamic Income"
    ),
    UniverseEntry(
        "PDO", "CEF", "CEF: Multi-Sector", True, False, "PIMCO Dynamic Income Opp"
    ),
    UniverseEntry(
        "PTY", "CEF", "CEF: Multi-Sector", True, False, "PIMCO Corporate & Income"
    ),
    UniverseEntry(
        "BGT", "CEF", "CEF: Senior Loan / CLO", True, False, "BlackRock Floating Rate"
    ),
    UniverseEntry(
        "EIC", "CEF", "CEF: Senior Loan / CLO", True, False, "Eagle Point Income"
    ),
    UniverseEntry(
        "JFR", "CEF", "CEF: Senior Loan / CLO", True, False, "Nuveen Floating Rate"
    ),
    UniverseEntry(
        "XFLT", "CEF", "CEF: Senior Loan / CLO", True, False, "XAI Octagon FR & Alt Inc"
    ),
    UniverseEntry(
        "FFC", "CEF", "CEF: Preferred", True, False, "Flaherty & Crumrine Pref"
    ),
    UniverseEntry(
        "JPC", "CEF", "CEF: Preferred", True, False, "Nuveen Preferred & Income"
    ),
    UniverseEntry(
        "LDP", "CEF", "CEF: Preferred", True, False, "Cohen & Steers Ltd Dur Pref"
    ),
    UniverseEntry(
        "PFO", "CEF", "CEF: Preferred", True, False, "Flaherty & Crumrine Pref Opp"
    ),
    UniverseEntry(
        "DNP", "CEF", "CEF: Utilities / Infra", True, False, "DNP Select Income"
    ),
    UniverseEntry(
        "UTF", "CEF", "CEF: Utilities / Infra", True, False, "Cohen & Steers Infra"
    ),
    UniverseEntry(
        "UTG", "CEF", "CEF: Utilities / Infra", True, False, "Reaves Utility Income"
    ),
    # --- Preferreds & Baby Bonds (13 live securities seeded in Terms tab) ---
    UniverseEntry(
        "ADAMG",
        "Note",
        "Fixed Income: Note",
        True,
        False,
        "Adamas 9.125% Sr Notes 2030",
    ),
    UniverseEntry(
        "AOMN",
        "Note",
        "Fixed Income: Note",
        True,
        False,
        "Angel Oak 9.50% Sr Notes 2029",
    ),
    UniverseEntry(
        "GAINZ",
        "Note",
        "Fixed Income: Note",
        True,
        False,
        "Gladstone Inv 4.875% Notes 2028",
    ),
    UniverseEntry(
        "OXSQH",
        "Note",
        "Fixed Income: Note",
        True,
        False,
        "Oxford Square 7.75% Notes 2030",
    ),
    UniverseEntry(
        "RWAYL",
        "Note",
        "Fixed Income: Note",
        True,
        False,
        "Runway Growth 7.50% Notes 2027",
    ),
    UniverseEntry(
        "AGNCN",
        "Preferred",
        "Fixed Income: mREIT Pref",
        True,
        False,
        "AGNC Ser C SOFR+5.111%",
    ),
    UniverseEntry(
        "EFC-B",
        "Preferred",
        "Fixed Income: mREIT Pref",
        True,
        False,
        "Ellington Ser B 5Y+4.99%",
    ),
    UniverseEntry(
        "EFC-C",
        "Preferred",
        "Fixed Income: mREIT Pref",
        True,
        False,
        "Ellington Ser C 5Y+5.13%",
    ),
    UniverseEntry(
        "NLY-F",
        "Preferred",
        "Fixed Income: mREIT Pref",
        True,
        False,
        "Annaly Ser F SOFR+4.993%",
    ),
    UniverseEntry(
        "NLY-G",
        "Preferred",
        "Fixed Income: mREIT Pref",
        True,
        False,
        "Annaly Ser G SOFR+4.172%",
    ),
    UniverseEntry(
        "RITM-A",
        "Preferred",
        "Fixed Income: mREIT Pref",
        True,
        False,
        "Rithm Ser A SOFR+5.802%",
    ),
    UniverseEntry(
        "RITM-B",
        "Preferred",
        "Fixed Income: mREIT Pref",
        True,
        False,
        "Rithm Ser B SOFR+5.640%",
    ),
    UniverseEntry(
        "RITM-D",
        "Preferred",
        "Fixed Income: mREIT Pref",
        True,
        False,
        "Rithm Ser D 5Y+6.223%",
    ),
)


def _parse_bool(raw: str, *, default: bool) -> bool:
    val = raw.strip().lower()
    if not val:
        return default
    return val in ("yes", "y", "true", "1", "x")


def default_universe_rows() -> list[list[CellValue]]:
    """Build initial headered rows for the ``Universe`` tab."""
    rows: list[list[CellValue]] = [list(UNIVERSE_HEADERS)]
    for entry in DEFAULT_UNIVERSE:
        rows.append(
            [
                entry.symbol,
                entry.sec_type,
                entry.sleeve,
                "Yes" if entry.active else "No",
                "Yes" if entry.review else "No",
                entry.notes,
            ]
        )
    return rows


def parse_universe_rows(rows: Sequence[Sequence[str]]) -> list[UniverseEntry]:
    """Parse ``Universe`` tab rows into ``UniverseEntry`` items.

    Args:
        rows: Raw string rows from the ``Universe`` tab (including header row).

    Returns:
        Deduplicated list of ``UniverseEntry`` records preserving row order.
    """
    if len(rows) < 2:
        return []
    header = [" ".join(c.split()) for c in rows[0]]
    idx_map = {name: i for i, name in enumerate(header)}
    if "Symbol" not in idx_map:
        return []

    def _cell(row: Sequence[str], col: str) -> str:
        idx = idx_map.get(col)
        if idx is None or idx >= len(row):
            return ""
        return row[idx].strip()

    entries: list[UniverseEntry] = []
    seen: set[str] = set()
    for row in rows[1:]:
        sym = _cell(row, "Symbol").upper()
        if not sym or sym in seen:
            continue
        seen.add(sym)
        sec_type = _cell(row, "Type") or "BDC"
        sleeve = _cell(row, "Sleeve") or sec_type
        entries.append(
            UniverseEntry(
                symbol=sym,
                sec_type=sec_type,
                sleeve=sleeve,
                active=_parse_bool(_cell(row, "Active"), default=True),
                review=_parse_bool(_cell(row, "Review"), default=False),
                notes=_cell(row, "Notes"),
            )
        )
    return entries


def active_entries(entries: Sequence[UniverseEntry]) -> list[UniverseEntry]:
    """Return only active ``UniverseEntry`` items."""
    return [e for e in entries if e.active]


def sleeves_by_symbol(entries: Sequence[UniverseEntry]) -> dict[str, str]:
    """Return ``symbol -> sleeve`` mapping for active universe entries."""
    return {e.symbol: e.sleeve for e in entries if e.active}


def types_by_symbol(entries: Sequence[UniverseEntry]) -> dict[str, str]:
    """Return ``symbol -> sec_type`` mapping for active universe entries."""
    return {e.symbol: e.sec_type for e in entries if e.active}


def universe_descriptions(entries: Sequence[UniverseEntry]) -> Mapping[str, str]:
    """Return synthetic descriptions for NAV eligibility checks when offline."""
    out: dict[str, str] = {}
    for entry in entries:
        if entry.sec_type in ("Preferred", "Note"):
            out[entry.symbol] = f"{entry.sec_type} {entry.notes}".strip()
        else:
            out[entry.symbol] = entry.notes
    return out
