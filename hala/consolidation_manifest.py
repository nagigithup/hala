"""Build a review manifest from private, previously applied mapping exports."""

import argparse
import csv
import json
from pathlib import Path

MAPPING_FIELDS = (
	"legacy_item_code",
	"secondary_item_code",
	"primary_item_code",
	"original_stock_uom",
	"target_stock_uom",
	"quantity_conversion_factor",
	"status",
)
PROTECTED_LEGACY = {"30257"}
PROTECTED_ITEMS = {"H00908", "H00909"}


def main():
	parser = argparse.ArgumentParser(description=__doc__)
	parser.add_argument("--site", required=True)
	parser.add_argument("--mapping", action="append", type=Path, default=[])
	parser.add_argument("--bom-actions", type=Path)
	parser.add_argument("--uom-conversions", type=Path)
	args = parser.parse_args()
	mappings = []
	for path in args.mapping:
		with path.open(encoding="utf-8-sig", newline="") as handle:
			reader = csv.DictReader(handle)
			if not set(MAPPING_FIELDS).issubset(reader.fieldnames or []):
				parser.error(f"{path.name} lacks the applied mapping columns.")
			for row in reader:
				if (
					row["status"] == "Applied"
					and row["legacy_item_code"] not in PROTECTED_LEGACY
					and not {row["secondary_item_code"], row["primary_item_code"]} & PROTECTED_ITEMS
				):
					mappings.append({field: row[field] for field in MAPPING_FIELDS})

	actions = json.loads(args.bom_actions.read_text(encoding="utf-8")) if args.bom_actions else []
	units = json.loads(args.uom_conversions.read_text(encoding="utf-8")) if args.uom_conversions else []
	if not isinstance(actions, list) or not isinstance(units, list) or not (actions or mappings or units):
		parser.error("Provide BOM actions, previously applied mappings or approved UOM conversions.")
	print(
		json.dumps(
			{"site": args.site, "bom_actions": actions, "item_mappings": mappings, "uom_conversions": units},
			ensure_ascii=False,
			indent=2,
		)
	)


if __name__ == "__main__":
	main()
