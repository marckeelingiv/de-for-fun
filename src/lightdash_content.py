"""Read-only saved-chart reference check, not a Lightdash schema validator."""

from pathlib import Path
import sys

import yaml


CONTENT = Path(__file__).resolve().parent.parent / "lightdash"


def missing_chart_references(root=CONTENT):
    """Return (dashboard path, chart slug, expected chart path) per missing tile."""
    chart_slugs = {
        yaml.safe_load(path.read_text())["slug"]
        for path in sorted((root / "charts").glob("*.yml"))
    }
    missing = []
    for dashboard in sorted((root / "dashboards").glob("*.yml")):
        for tile in yaml.safe_load(dashboard.read_text()).get("tiles", []):
            if tile["type"] == "saved_chart":
                slug = tile["properties"]["chartSlug"]
                if slug not in chart_slugs:
                    missing.append((dashboard, slug, root / "charts" / f"{slug}.yml"))
    return missing


def require_chart_references(root=CONTENT):
    missing = missing_chart_references(root)
    if missing:
        raise ValueError(
            f"Publication blocked: {len(missing)} unresolved saved-chart references\n"
            + "\n".join(f"{dashboard.name}: {slug} -> {path}"
                        for dashboard, slug, path in missing)
        )


if __name__ == "__main__":
    try:
        require_chart_references()
    except ValueError as error:
        sys.exit(str(error))
    print("Saved-chart references resolved; version/schema/field validation still required.")
