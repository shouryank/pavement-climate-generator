from pathlib import Path
from hashlib import sha256
import re


def generated_hcd_path(output_base: Path, scenario: str, model: str,
                       station: str, city: str | None = None) -> Path:
    """Keep city projections separate when they share a historical station."""
    root = Path(output_base) / scenario / model
    if city and scenario.casefold() != "historical":
        label = re.sub(r"[^A-Za-z0-9_-]+", "_", city).strip("_")[:64]
        suffix = sha256(city.encode("utf-8")).hexdigest()[:12]
        root = root / f"city-{label}-{suffix}"
    return (root / f"{station}.hcd").resolve()
