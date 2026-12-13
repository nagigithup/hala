from __future__ import annotations

import re
from collections import Counter, defaultdict
from math import isclose, isfinite

import frappe
from frappe import _
from frappe.utils import cint, flt, getdate, get_time, nowdate, nowtime

from erpnext.manufacturing.doctype.bom.bom import get_bom_items_as_dict
from erpnext.stock.get_item_details import get_conversion_factor
from erpnext.stock.stock_ledger import is_negative_stock_allowed
from erpnext.stock.utils import get_stock_balance

from hala.access import require_portal_access
from hala.uom import physical_uom_factor


REQUEST_ID_FIELD = "custom_hala_manufacturing_request_id"
REQUEST_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{16,80}$")


def _posting_time(value: str | None = None):
	return get_time(value or nowtime()).replace(microsecond=0)


def _require_permissions(*, submit: bool = False) -> None:
	require_portal_access()
	for doctype in ("Item", "BOM", "Warehouse"):
		frappe.has_permission(doctype, "read", throw=True)
	frappe.has_permission("Stock Entry", "create", throw=True)
	if submit:
		frappe.has_permission("Stock Entry", "submit", throw=True)


def _get_valid_bom(bom_no: str, item_code: str | None = None):
	bom = frappe.get_doc("BOM", bom_no)
	frappe.has_permission("BOM", "read", doc=bom, throw=True)
	if bom.docstatus != 1 or not cint(bom.is_active):
		frappe.throw(_("Only an active submitted BOM can be used."))
	if item_code and bom.item != item_code:
		frappe.throw(_("The selected BOM does not belong to the finished item."))
	return bom


def _get_item(item_code: str):
	item = frappe.get_doc("Item", item_code)
	frappe.has_permission("Item", "read", doc=item, throw=True)
	if cint(item.disabled):
		frappe.throw(_("The finished item is disabled."))
	if not cint(item.is_stock_item):
		frappe.throw(_("The finished item must be a stock item."))
	return item


def _get_warehouse(warehouse: str, company: str):
	doc = frappe.get_doc("Warehouse", warehouse)
	frappe.has_permission("Warehouse", "read", doc=doc, throw=True)
	if cint(doc.is_group) or cint(doc.disabled):
		frappe.throw(_("Please select an enabled non-group warehouse."))
	if doc.company != company:
		frappe.throw(_("Warehouse {0} does not belong to company {1}.").format(warehouse, company))
	return doc


def _validate_bom_quantities(bom, validated, ancestors):
	if bom.name in validated:
		return
	if bom.name in ancestors:
		frappe.throw(_("BOM {0} has a circular sub-assembly reference.").format(bom.name))

	stock_uom = frappe.get_cached_value("Item", bom.item, "stock_uom")
	if not stock_uom or bom.uom != stock_uom or flt(bom.quantity) <= 0:
		frappe.throw(_("BOM {0} has an invalid output quantity or stock UOM.").format(bom.name))

	for row in bom.items + (bom.get("secondary_items") or []):
		stock_uom = frappe.get_cached_value("Item", row.item_code, "stock_uom")
		if not stock_uom or row.stock_uom != stock_uom or not row.uom:
			frappe.throw(
				_("BOM {0}, item {1}: the saved stock UOM does not match the Item.").format(
					bom.name, row.item_code
				)
			)
		configured = get_conversion_factor(row.item_code, row.uom, throw_if_missing=True)
		configured_factor = flt(configured["conversion_factor"])
		expected_factor = float(physical_uom_factor(row.uom, stock_uom) or configured_factor)
		if not isclose(configured_factor, expected_factor, rel_tol=0, abs_tol=1e-9):
			frappe.throw(
				_("Item {0}: the configured factor {1} from {2} to {3} should be {4}.").format(
					row.item_code, configured_factor, row.uom, stock_uom, expected_factor
				)
			)
		factor = flt(row.conversion_factor)
		if factor <= 0 or not isclose(factor, expected_factor, rel_tol=0, abs_tol=1e-9):
			frappe.throw(
				_(
					"BOM {0}, item {1}: factor {2} from {3} to {4} does not match the required factor {5}."
				).format(bom.name, row.item_code, factor, row.uom, stock_uom, expected_factor)
			)
		precision = 9 if row.doctype == "BOM Item" else row.precision("stock_qty")
		if flt(row.stock_qty, precision) != flt(flt(row.qty) * factor, precision):
			frappe.throw(
				_(
					"BOM {0}, item {1}: the saved stock quantity does not match the recipe quantity and conversion."
				).format(bom.name, row.item_code)
			)
		if child_bom := row.get("bom_no"):
			child = _get_valid_bom(child_bom, row.item_code)
			_validate_bom_quantities(child, validated, ancestors | {bom.name})

	# Recalculate the explosion in memory. The stored rows, including those of child BOMs,
	# are the quantities ERPNext uses when loading a multi-level Manufacture entry.
	bom.get_exploded_items()
	saved = {bom.get_key(row): row for row in bom.exploded_items}
	if (
		len(saved) != len(bom.exploded_items)
		or saved.keys() != bom.cur_exploded_items.keys()
		or any(
			row.stock_uom != saved[key].stock_uom
			or not isclose(flt(row.stock_qty), flt(saved[key].stock_qty), rel_tol=0, abs_tol=5e-9)
			for key, row in bom.cur_exploded_items.items()
		)
	):
		frappe.throw(_("BOM {0} has outdated exploded material quantities.").format(bom.name))
	validated.add(bom.name)


def _finished_quantity(stock_entry, item_code):
	return sum(
		flt(row.transfer_qty)
		for row in stock_entry.items
		if row.is_finished_item and row.item_code == item_code and row.t_warehouse and not row.s_warehouse
	)


def _validate_material_transfers(stock_entry, bom, quantity):
	# In the direct BOM path ERPNext can group rows entered in different recipe UOMs.
	# Compare the generated transfer with the native plan fetched in stock UOM.
	expected = Counter()
	for row in get_bom_items_as_dict(bom.name, bom.company, qty=quantity).values():
		if flt(row.qty) > 0:
			expected[row.item_code] += flt(row.qty)

	transferred = Counter()
	rounding = Counter()
	for row in stock_entry.items:
		if row.s_warehouse and not row.t_warehouse:
			transferred[row.item_code] += flt(row.transfer_qty)
			qty_step = 10 ** -row.precision("qty")
			stock_step = 10 ** -row.precision("transfer_qty")
			rounding[row.item_code] += (qty_step * flt(row.conversion_factor) + stock_step) / 2

	for item_code in expected.keys() | transferred.keys():
		if (
			item_code not in expected
			or item_code not in transferred
			or not isclose(
				expected[item_code], transferred[item_code], rel_tol=0, abs_tol=rounding[item_code] + 1e-9
			)
		):
			frappe.throw(
				_(
					"BOM {0}, item {1}: required stock quantity {2} differs from the generated Stock Entry quantity {3}."
				).format(bom.name, item_code, expected[item_code], transferred[item_code])
			)


def _validate_inputs(
	item_code: str,
	bom_no: str,
	quantity: float,
	source_warehouse: str,
	target_warehouse: str,
	posting_date: str | None,
	posting_time: str | None,
):
	if not source_warehouse or not target_warehouse:
		frappe.throw(_("Please select the source and finished-goods warehouses."))
	quantity = flt(quantity)
	if not isfinite(quantity) or quantity <= 0:
		frappe.throw(_("Manufacturing quantity must be greater than zero."))

	item = _get_item(item_code)
	bom = _get_valid_bom(bom_no, item_code)
	_get_warehouse(source_warehouse, bom.company)
	_get_warehouse(target_warehouse, bom.company)
	_validate_bom_quantities(bom, set(), set())
	return frappe._dict(
		item=item,
		bom=bom,
		quantity=quantity,
		posting_date=getdate(posting_date or nowdate()),
		posting_time=_posting_time(posting_time),
	)


def _build_stock_entry(
	item_code: str,
	bom_no: str,
	quantity: float,
	source_warehouse: str,
	target_warehouse: str,
	posting_date: str | None = None,
	posting_time: str | None = None,
	remarks: str | None = None,
):
	values = _validate_inputs(
		item_code,
		bom_no,
		quantity,
		source_warehouse,
		target_warehouse,
		posting_date,
		posting_time,
	)
	stock_entry = frappe.new_doc("Stock Entry")
	stock_entry.update(
		{
			"stock_entry_type": "Manufacture",
			"purpose": "Manufacture",
			"company": values.bom.company,
			"set_posting_time": 1,
			"posting_date": values.posting_date,
			"posting_time": values.posting_time,
			"from_bom": 1,
			"bom_no": values.bom.name,
			"fg_completed_qty": values.quantity,
			"use_multi_level_bom": 1,
			"from_warehouse": source_warehouse,
			"to_warehouse": target_warehouse,
			"remarks": remarks or _("Created using Hala Quick Manufacturing"),
		}
	)
	stock_entry.get_items()
	preview_quantities = [row.transfer_qty for row in stock_entry.items]
	stock_entry.set_transfer_qty()
	if preview_quantities != [row.transfer_qty for row in stock_entry.items]:
		stock_entry.calculate_rate_and_amount(raise_error_if_no_rate=False)
	_validate_material_transfers(stock_entry, values.bom, values.quantity)
	if not _finished_quantity(stock_entry, values.item.name):
		frappe.throw(_("The requested quantity produces no finished stock at the current precision."))
	return stock_entry, values


def _preview(stock_entry, values):
	direct_recipe = defaultdict(Counter)
	for row in values.bom.get("items"):
		if not row.bom_no:
			direct_recipe[row.item_code][(row.uom, flt(row.conversion_factor))] += flt(row.qty)

	outgoing = [row for row in stock_entry.items if row.s_warehouse and not row.t_warehouse]
	outgoing_count = Counter(row.item_code for row in outgoing)
	remaining = {}

	components = []
	blocking_shortage = False
	for row in outgoing:
		key = (row.item_code, row.s_warehouse)
		if key not in remaining:
			remaining[key] = flt(
				get_stock_balance(
					row.item_code, row.s_warehouse, stock_entry.posting_date, stock_entry.posting_time
				)
			)
		available = remaining[key]
		required_stock_qty = flt(row.transfer_qty)
		qty, uom, factor = required_stock_qty, row.stock_uom, 1
		recipe_units = direct_recipe[row.item_code]
		if len(recipe_units) == 1 and outgoing_count[row.item_code] == 1:
			(recipe_uom, recipe_factor), recipe_qty = next(iter(recipe_units.items()))
			scaled_qty = recipe_qty * values.quantity / flt(values.bom.quantity)
			if isclose(scaled_qty * recipe_factor, required_stock_qty, rel_tol=0, abs_tol=1e-9):
				qty, uom, factor = scaled_qty, recipe_uom, recipe_factor
		difference = round(available - required_stock_qty, 9)
		remaining[key] = difference
		shortage = max(round(max(-difference, 0) - max(-available, 0), 9), 0)
		negative_allowed = bool(is_negative_stock_allowed(item_code=row.item_code))
		if shortage and not negative_allowed:
			blocking_shortage = True
		components.append(
			{
				"item_code": row.item_code,
				"item_name": row.item_name,
				"required_qty": qty,
				"uom": uom,
				"conversion_factor": factor,
				"required_stock_qty": required_stock_qty,
				"stock_uom": row.stock_uom,
				"available_qty": available,
				"difference": difference,
				"shortage": shortage,
				"warehouse": row.s_warehouse,
				"negative_stock_allowed": negative_allowed,
			}
		)

	estimated_cost = sum(flt(row.basic_amount) for row in outgoing)
	bom_output_qty = flt(values.bom.quantity)
	# Scale the saved BOM material total in company currency at its approved row rounding.
	# The estimate for valuation comes from the native Stock Entry and its warehouses.
	bom_material_cost = (
		flt(values.bom.base_raw_material_cost) * values.quantity / bom_output_qty
		if bom_output_qty > 0 and values.bom.base_raw_material_cost is not None
		else None
	)
	return {
		"item_code": values.item.name,
		"item_name": values.item.item_name,
		"bom_no": values.bom.name,
		"bom_output_qty": bom_output_qty,
		"finished_uom": values.item.stock_uom,
		"expected_finished_qty": _finished_quantity(stock_entry, values.item.name),
		"components": components,
		"raw_materials_count": len(components),
		"shortages_count": sum(bool(row["shortage"]) for row in components),
		"blocking_shortage": blocking_shortage,
		"bom_material_cost": bom_material_cost,
		"estimated_manufacturing_cost": estimated_cost,
		"currency": frappe.get_cached_value("Company", values.bom.company, "default_currency"),
		"company": values.bom.company,
		"negative_stock_enabled": not blocking_shortage
		and any(row["shortage"] and row["negative_stock_allowed"] for row in components),
	}


@frappe.whitelist()
def get_context(item_code: str | None = None, bom_no: str | None = None):
	_require_permissions()
	if bom_no:
		bom = _get_valid_bom(bom_no)
		item_code = bom.item

	result = {
		"item_code": item_code,
		"bom_no": None,
		"boms": [],
		"finished_uom": None,
		"company": frappe.defaults.get_user_default("Company"),
		"posting_date": nowdate(),
		"posting_time": _posting_time().strftime("%H:%M:%S"),
		"can_create_bom": frappe.has_permission("BOM", "create"),
	}
	if not item_code:
		return result

	item = _get_item(item_code)
	boms = frappe.get_list(
		"BOM",
		filters={"item": item_code, "docstatus": 1, "is_active": 1},
		fields=["name", "item", "company", "quantity", "uom", "is_default", "total_cost"],
		order_by="is_default desc, modified desc",
		limit=0,
	)
	selected = bom_no if bom_no and any(row.name == bom_no for row in boms) else None
	if not selected and boms:
		selected = next((row.name for row in boms if row.is_default), boms[0].name)
	result.update(
		{
			"item_name": item.item_name,
			"finished_uom": item.stock_uom,
			"bom_no": selected,
			"boms": boms,
			"company": next((row.company for row in boms if row.name == selected), result["company"]),
		}
	)
	return result


@frappe.whitelist()
def preview(
	item_code: str,
	bom_no: str,
	quantity: float,
	source_warehouse: str,
	target_warehouse: str,
	posting_date: str | None = None,
	posting_time: str | None = None,
):
	_require_permissions()
	stock_entry, values = _build_stock_entry(
		item_code,
		bom_no,
		quantity,
		source_warehouse,
		target_warehouse,
		posting_date,
		posting_time,
	)
	return _preview(stock_entry, values)


def _existing_result(request_id: str):
	name = frappe.db.get_value("Stock Entry", {REQUEST_ID_FIELD: request_id}, "name")
	if not name:
		return None
	doc = frappe.get_doc("Stock Entry", name)
	frappe.has_permission("Stock Entry", "read", doc=doc, throw=True)
	finished_item = frappe.db.get_value("BOM", doc.bom_no, "item")
	return {
		"stock_entry": doc.name,
		"docstatus": doc.docstatus,
		"finished_item": finished_item,
		"manufactured_qty": _finished_quantity(doc, finished_item),
		"duplicate_request": True,
	}


@frappe.whitelist()
def manufacture(
	item_code: str,
	bom_no: str,
	quantity: float,
	source_warehouse: str,
	target_warehouse: str,
	request_id: str,
	posting_date: str | None = None,
	posting_time: str | None = None,
	remarks: str | None = None,
):
	_require_permissions(submit=True)
	if not REQUEST_ID_PATTERN.fullmatch(request_id or ""):
		frappe.throw(_("Invalid manufacturing request identifier."))

	lock_name = f"hala:quick-manufacturing:{request_id}"
	with frappe.cache.lock(lock_name, timeout=120, blocking_timeout=15):
		if existing := _existing_result(request_id):
			return existing

		stock_entry, values = _build_stock_entry(
			item_code,
			bom_no,
			quantity,
			source_warehouse,
			target_warehouse,
			posting_date,
			posting_time,
			remarks,
		)
		availability = _preview(stock_entry, values)
		if availability["blocking_shortage"]:
			frappe.throw(
				_("Available material quantity is lower than the required quantity."),
				title=_("Insufficient Stock"),
			)

		stock_entry.set(REQUEST_ID_FIELD, request_id)
		stock_entry.insert()
		stock_entry.submit()
		return {
			"stock_entry": stock_entry.name,
			"docstatus": stock_entry.docstatus,
			"finished_item": values.item.name,
			"manufactured_qty": _finished_quantity(stock_entry, values.item.name),
			"duplicate_request": False,
		}
