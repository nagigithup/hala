"""Resolve legacy recipe lines before the standard ERPNext BOM controller runs."""

from decimal import Decimal, DecimalException
from html import escape

import frappe
from frappe import _
from frappe.utils import cint

from hala.materials import LEGACY_FIELD, legacy_code, lock_material_validation, resolve_primary
from hala.uom import physical_uom_factor

IMPORT_FIELD = "custom_hala_legacy_material_code"
DECIMAL_LIMIT = Decimal(10) ** 12


def _decimal(value, message, allow_zero=False):
	try:
		number = Decimal(str(value))
		if number.is_finite() and (number > 0 or allow_zero and number == 0) and number < DECIMAL_LIMIT:
			return number
	except DecimalException:
		pass
	frappe.throw(message)


def _quantity(value, doctype, field, uom):
	message = _("Quantity {0} in {1} cannot be represented at the current BOM precision.").format(
		value, escape(uom)
	)
	try:
		scale = Decimal(1).scaleb(-frappe.get_precision(doctype, field))
		if value >= DECIMAL_LIMIT or value != value.quantize(scale):
			frappe.throw(message)
	except DecimalException:
		frappe.throw(message)
	unit = _unit(uom)
	if cint(unit.must_be_whole_number) and value % 1:
		frappe.throw(_("Unit of Measure {0} requires a whole quantity.").format(escape(uom)))
	return float(value)


def _unit(uom):
	row = frappe.db.get_value("UOM", uom, ["name", "enabled", "must_be_whole_number"], as_dict=True)
	if not row or not cint(row.enabled):
		frappe.throw(_("Unit of Measure {0} is missing or disabled.").format(escape(uom)))
	return row


def _factor(item, uom):
	"""Return stock units per recipe unit and whether the Item defines the UOM."""
	if uom == item.stock_uom:
		return Decimal(1), True
	error = _("Item {0} has no valid conversion from {1} to {2}.").format(
		escape(item.name), escape(uom), escape(item.stock_uom)
	)
	physical_factor = physical_uom_factor(uom, item.stock_uom)
	rows = [row for row in item.get("uoms", []) if row.uom == uom]
	if not rows and item.variant_of:
		rows = frappe.get_all(
			"UOM Conversion Detail",
			filters={"parent": item.variant_of, "parenttype": "Item", "parentfield": "uoms", "uom": uom},
			fields=["conversion_factor"],
		)
	if rows:
		if len(rows) != 1:
			frappe.throw(error)
		factor = _decimal(rows[0].conversion_factor, error)
		if physical_factor is not None and factor != physical_factor:
			frappe.throw(error)
		return factor, True
	if physical_factor is None:
		frappe.throw(error)
	return physical_factor, False


def _legacy_input(row, alias):
	canonical = legacy_code(row.get(IMPORT_FIELD))
	alternate = legacy_code(row.get(alias))
	if canonical and alternate and canonical != alternate:
		frappe.throw(_("Conflicting legacy material codes were supplied for the BOM import."))
	return canonical or alternate


def _resolve(row, legacy, item_field, for_update):
	return resolve_primary(
		legacy,
		item_code=row.get(item_field),
		item_name=row.get("item_name"),
		variant=row.get("verified_variant"),
		for_update=for_update,
	)


def _component(row, item):
	uom = _unit(row.get("uom") or item.stock_uom).name
	factor, configured = _factor(item, uom)
	provided = row.get("conversion_factor")
	if (
		provided not in (None, "")
		and _decimal(provided, _("Enter a positive UOM conversion factor.")) != factor
	):
		frappe.throw(
			_("The supplied UOM factor differs from the verified factor for Item {0}.").format(
				escape(item.name)
			)
		)

	qty = _decimal(row.get("qty"), _("Enter a positive recipe quantity."))
	stock_qty = qty * factor
	row["stock_qty"] = _quantity(stock_qty, "BOM Item", "stock_qty", item.stock_uom)
	if not configured:
		if cint(row.get("custom_recipe_price_recorded")):
			frappe.throw(
				_("Add UOM {0} to Item {1} before importing this factory-priced line.").format(
					escape(uom), escape(item.name)
				)
			)
		# Native Item Price and the costing extension require an Item UOM row for an
		# alternate. Express a verified physical conversion in stock UOM without editing Item.
		if row.get("rate") not in (None, ""):
			message = _("Enter a non-negative recipe rate within the supported range.")
			rate = _decimal(row["rate"], message, allow_zero=True)
			row["rate"] = float(_decimal(rate / factor, message, allow_zero=True))
		uom, qty, factor = item.stock_uom, stock_qty, Decimal(1)

	row.update(
		item_code=item.name,
		item_name=item.item_name,
		qty=_quantity(qty, "BOM Item", "qty", uom),
		uom=uom,
		stock_uom=item.stock_uom,
		conversion_factor=float(factor),
	)


def prepare_legacy_payload(payload, for_update=False):
	"""Accept the recipe-manifest keys or HALA's BOM Data Import fields."""
	parent_code = _legacy_input(payload, "item_legacy_code")
	rows = payload.get("items") or []
	if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
		frappe.throw(_("Provide a BOM recipe containing an item list."))
	component_codes = [_legacy_input(row, "legacy_code") for row in rows]
	if not parent_code and not any(component_codes):
		return payload

	if for_update:
		lock_material_validation()

	if parent_code:
		item = _resolve(payload, parent_code, "item", for_update)
		uom = _unit(payload.get("uom") or item.stock_uom).name
		factor, _configured = _factor(item, uom)
		qty = _decimal(payload.get("quantity"), _("Enter a positive recipe quantity."))
		payload.update(
			item=item.name,
			item_name=item.item_name,
			uom=item.stock_uom,
			quantity=_quantity(qty * factor, "BOM", "quantity", item.stock_uom),
		)
		payload[IMPORT_FIELD] = parent_code
		payload.pop("item_legacy_code", None)
		payload.pop("verified_variant", None)
	for row, code in zip(rows, component_codes, strict=True):
		if code:
			_component(row, _resolve(row, code, "item_code", for_update))
			row[IMPORT_FIELD] = code
			row.pop("legacy_code", None)
			row.pop("verified_variant", None)
	return payload


@frappe.whitelist(methods=["POST"])
def preview_legacy_bom(recipe):
	"""Prepare a HALA recipe for review without saving a BOM or an Item."""
	frappe.has_permission("BOM", "create", throw=True)
	payload = frappe.parse_json(recipe)
	if (
		not isinstance(payload, dict)
		or not isinstance(payload.get("items"), list)
		or any(not isinstance(row, dict) for row in payload["items"])
	):
		frappe.throw(_("Provide a BOM recipe containing an item list."))
	return prepare_legacy_payload(payload)


def _document_component(row):
	values = row.as_dict()
	# Frappe serializes an unset Float as zero. For a document import the
	# verified factor is filled in when the conversion field is blank.
	if not row.get("conversion_factor"):
		values.pop("conversion_factor", None)
	return values


def validate_legacy_import(doc, method=None):
	"""Guard standard Data Import and approved recipe drafts sent through the REST API."""
	rows = doc.get("items") or []
	explicit = legacy_code(doc.get(IMPORT_FIELD)) or any(legacy_code(row.get(IMPORT_FIELD)) for row in rows)
	approved_recipe = doc.get("custom_recipe_cost_source") or doc.get("custom_import_notes")
	if not (explicit or frappe.flags.in_import or approved_recipe):
		return

	if explicit:
		payload = doc.as_dict()
		payload["items"] = [_document_component(row) for row in rows]
		prepare_legacy_payload(payload, for_update=True)
		for key in ("item", "item_name", "quantity", "uom", IMPORT_FIELD):
			if key in payload:
				doc.set(key, payload[key])
		for row, incoming in zip(rows, payload["items"], strict=True):
			for key in (
				"item_code",
				"item_name",
				"qty",
				"uom",
				"stock_uom",
				"stock_qty",
				"conversion_factor",
				"rate",
				IMPORT_FIELD,
			):
				if key in incoming:
					row.set(key, incoming[key])
	else:
		lock_material_validation()

	# Revalidate pinned Item codes from Data Import or an already approved
	# recipe. An approved draft keeps its pricing snapshot and recipe UOM.
	for owner, field in [(doc, "item"), *((row, "item_code") for row in rows)]:
		code = owner.get(field)
		if not code:
			continue
		legacy = frappe.db.get_value("Item", code, LEGACY_FIELD)
		if legacy:
			# Older recipe clients only send their chosen Item code. A pin
			# without a legacy selector cannot prove which variant was requested.
			item = resolve_primary(
				legacy,
				item_code=code if owner.get(IMPORT_FIELD) or not approved_recipe else None,
				for_update=True,
			)
			if item.name != code:
				frappe.throw(
					_(
						"Item {0} is no longer the active primary. Prepare the recipe again using Item {1}."
					).format(escape(code), escape(item.name))
				)
			if field == "item_code" and not owner.get(IMPORT_FIELD):
				if frappe.flags.in_import and not approved_recipe:
					values = _document_component(owner)
					_component(values, item)
					owner.update(values)
				else:
					uom = _unit(owner.get("uom") or item.stock_uom).name
					factor, configured = _factor(item, uom)
					if (
						not configured
						or _decimal(
							owner.get("conversion_factor") or 1, _("Enter a positive UOM conversion factor.")
						)
						!= factor
					):
						frappe.throw(
							_(
								"The supplied UOM factor differs from the verified factor for Item {0}."
							).format(escape(code))
						)
					qty = _decimal(owner.get("qty"), _("Enter a positive recipe quantity."))
					_quantity(qty * factor, "BOM Item", "stock_qty", item.stock_uom)
