from decimal import Decimal


_KILOGRAMS = {
	**dict.fromkeys(
		("kg", "kilogram", "kilograms", "كيلو", "كيلوجرام", "كيلو جرام", "كجم", "كغ"), Decimal(1)
	),
	**dict.fromkeys(("g", "gram", "grams", "جرام", "غرام"), Decimal("0.001")),
}
_LITRES = {
	**dict.fromkeys(("l", "litre", "litres", "liter", "liters", "لتر"), Decimal(1)),
	**dict.fromkeys(
		("ml", "millilitre", "millilitres", "milliliter", "milliliters", "مل", "ملليلتر", "مليلتر"),
		Decimal("0.001"),
	),
}


def mass_uom_factor(source_uom, target_uom):
	"""Return target units per source unit for a recognized pair of mass units."""
	return _factor(_KILOGRAMS, source_uom, target_uom)


def physical_uom_factor(source_uom, target_uom):
	"""Return exact factors for known compatible mass or volume units."""
	return mass_uom_factor(source_uom, target_uom) or _factor(_LITRES, source_uom, target_uom)


def _factor(units, source_uom, target_uom):
	source = units.get((source_uom or "").strip().casefold())
	target = units.get((target_uom or "").strip().casefold())
	return source / target if source and target else None
