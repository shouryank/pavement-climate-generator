from pathlib import Path


def generated_hcd_path(output_base: Path, scenario: str, model: str, station: str) -> Path:
    """Return the canonical path for a generated, station-based HCD file."""
    return (Path(output_base) / scenario / model / f"{station}.hcd").resolve()
