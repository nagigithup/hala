"""Import factory recipe snapshots and preserve their BOM estimates."""

import hashlib
import json
from decimal import Decimal, ROUND_HALF_UP

import frappe
from frappe import _
from frappe.utils import cint

from hala.api.bom_import import IMPORT_FIELD, _decimal, _factor, _legacy_input, _quantity, _resolve, _unit
from hala.materials import lock_material_validation

FACTORY = "Factory Recipe Prices"
METHOD = "custom_bom_costing_method"
SOURCE = "custom_recipe_cost_source"
KEY = "custom_hala_factory_recipe_key"
RECORDED = "custom_recipe_price_recorded"
RATE = "custom_original_recipe_rate"
AMOUNT = "custom_original_recipe_amount"
QUANTITY = "custom_original_recipe_quantity"
UOM = "custom_recipe_price_uom"
STOCK_UOM = "custom_recipe_price_stock_uom"
FACTOR = "custom_recipe_price_conversion_factor"
CURRENCY = "custom_recipe_price_currency"
ROW = "custom_recipe_source_row"
SNAPSHOT = (RECORDED, RATE, AMOUNT, QUANTITY, UOM, STOCK_UOM, FACTOR, CURRENCY, ROW)
STANDALONE_APP = "hala_bom_costing"


def standalone_costing_installed():
	return STANDALONE_APP in frappe.get_installed_apps()


def _hash(value):
	return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def _money(value, precision):
	return value.quantize(Decimal(1).scaleb(-precision), rounding=ROUND_HALF_UP)


def _source_number(value, field, allow_zero=False):
	message = _("Invalid factory recipe value for {0}.").format(field)
	number = _decimal(value, message, allow_zero=allow_zero)
	if number != number.quantize(Decimal("0.000000001")):
		frappe.throw(message)
	return number


def _component(row, idx, currency, precision, for_update, standalone):
	item = _resolve(row, _legacy_input(row, "legacy_code"), "item_code", for_update)
	uom = _unit(row.get("uom") or item.stock_uom).name
	factor, configured = _factor(item, uom)
	if standalone and not configured:
		frappe.throw(
			_("Add UOM {0} to Item {1} before importing this factory-priced line.").format(uom, item.name)
		)
	if row.get("conversion_factor") not in (None, "") and (
		_source_number(row["conversion_factor"], _("Conversion Factor")) != factor
	):
		frappe.throw(_("Factory recipe row {0} has a conflicting UOM conversion factor.").format(idx))
	if item.default_bom and frappe.get_cached_value("BOM", item.default_bom, "is_phantom_bom"):
		frappe.throw(
			_("Factory recipe row {0} points to a phantom BOM. Review it as a sub-assembly.").format(idx)
		)
	qty = _source_number(row.get("qty"), _("Quantity"))
	rate = _source_number(row.get("rate"), _("Rate"), allow_zero=True)
	amount = _source_number(row.get("amount"), _("Amount"), allow_zero=True)
	if _money(qty * rate, precision) != amount:
		frappe.throw(
			_("Factory recipe row {0} has a quantity, rate and amount that do not agree.").format(idx)
		)

	stock_qty = qty * factor
	_quantity(stock_qty, "BOM Item", "stock_qty", item.stock_uom)
	_quantity(stock_qty, "Stock Entry Detail", "qty", item.stock_uom)
	_quantity(stock_qty, "Stock Entry Detail", "transfer_qty", item.stock_uom)
	return {
		IMPORT_FIELD: _legacy_input(row, "legacy_code"),
		"item_code": item.name,
		"qty": _quantity(stock_qty, "BOM Item", "qty", item.stock_uom),
		"stock_qty": float(stock_qty),
		"uom": item.stock_uom,
		"stock_uom": item.stock_uom,
		"conversion_factor": 1,
		"do_not_explode": 1,
		"rate": float(rate / factor),
		"amount": float(amount),
		RECORDED: 1,
		ROW: idx,
		RATE: float(rate),
		AMOUNT: float(amount),
		QUANTITY: float(qty),
		UOM: uom,
		STOCK_UOM: item.stock_uom,
		FACTOR: float(factor),
		CURRENCY: currency,
	}


def _prepare(recipe, reference, for_update=False):
	if cint(frappe.db.get_default("float_precision")) < 6:
		frappe.throw(_("Factory recipe import requires at least six places of stock quantity precision."))
	standalone = standalone_costing_installed()
	if standalone:
		from hala_bom_costing.costing import require_costing_enabled

		require_costing_enabled()
	recipe = frappe.parse_json(recipe)
	reference = str(reference or "").strip()
	if not reference or not isinstance(recipe, dict):
		frappe.throw(_("Provide the original factory recipe and its source reference."))
	rows = recipe.get("items")
	if not isinstance(rows, list) or not rows or any(not isinstance(row, dict) for row in rows):
		frappe.throw(_("Provide a BOM recipe containing an item list."))
	company = recipe.get("company")
	if not isinstance(company, str) or not frappe.db.exists("Company", company):
		frappe.throw(_("Select a valid Company for the factory recipe."))
	frappe.get_doc("Company", company).check_permission("read")
	currency = recipe.get("currency") or frappe.get_cached_value("Company", company, "default_currency")
	if not isinstance(currency, str) or not frappe.db.exists("Currency", currency):
		frappe.throw(_("Select a valid Currency for the factory recipe."))
	code = _legacy_input(recipe, "item_legacy_code")
	item = _resolve(recipe, code, "item", for_update)
	uom = _unit(recipe.get("uom") or item.stock_uom).name
	qty = _source_number(recipe.get("quantity"), _("Quantity"))
	factor, _configured = _factor(item, uom)
	quantity = _quantity(qty * factor, "BOM", "quantity", item.stock_uom)
	prototype = frappe.new_doc("BOM", company=company, currency=currency)
	precision = prototype.append("items", {}).precision("amount")
	components = [
		_component(row, cint(row.get("source_row")) or idx, currency, precision, for_update, standalone)
		for idx, row in enumerate(rows, 1)
	]
	positions = [row[ROW] for row in components]
	if min(positions) < 1 or len(positions) != len(set(positions)):
		frappe.throw(_("Factory recipe source row numbers must be positive and unique."))
	total = sum(Decimal(str(row[AMOUNT])) for row in components)
	source = json.dumps(
		{"reference": reference, "recipe_sha256": _hash(recipe), "quantity": str(qty), "uom": uom},
		ensure_ascii=False,
		sort_keys=True,
	)
	payload = {
		"doctype": "BOM",
		"company": company,
		"currency": currency,
		IMPORT_FIELD: code,
		"item": item.name,
		"uom": item.stock_uom,
		"quantity": quantity,
		"items": components,
		"is_active": 0,
		"is_default": 0,
		"rm_cost_as_per": "Valuation Rate",
		METHOD: FACTORY,
		SOURCE: source,
		KEY: _hash([company, item.name, source]),
	}
	return {"approval": _hash(payload), "recipe_cost": str(total), "bom": payload}


@frappe.whitelist(methods=["POST"])
def preview_factory_bom(recipe, reference):
	frappe.has_permission("BOM", "create", throw=True)
	return _prepare(recipe, reference)


@frappe.whitelist(methods=["POST"])
def create_factory_bom(recipe, reference, approval):
	frappe.has_permission("BOM", "create", throw=True)
	lock_material_validation()
	prepared = _prepare(recipe, reference, for_update=True)
	if prepared["approval"] != approval:
		frappe.throw(_("The factory recipe preview has changed. Review a fresh preview before importing."))
	payload = prepared["bom"]
	if existing := frappe.db.get_value("BOM", {KEY: payload[KEY], "docstatus": ("<", 2)}, "name"):
		bom = frappe.get_doc("BOM", existing)
		bom.check_permission("read")
		return {"name": bom.name, "docstatus": bom.docstatus, "recipe_cost": bom.raw_material_cost}

	if frappe.db.exists(
		"BOM",
		{
			"company": payload["company"],
			"item": payload["item"],
			"docstatus": ("<", 2),
			"is_active": 1,
		},
	):
		frappe.throw(_("Retire the active BOM for this item and company before importing a factory recipe."))
	bom = frappe.get_doc(payload)
	bom.flags.hala_factory_import = True
	bom.insert()
	return {"name": bom.name, "docstatus": bom.docstatus, "recipe_cost": bom.raw_material_cost}


class FactoryBOMCosting:
	"""ERPNext still owns BOM structure, Stock Entry and inventory valuation."""

	def before_validate(self):
		previous = self.get_doc_before_save()
		if not (self.get(KEY) or previous and previous.get(KEY)) and standalone_costing_installed():
			return super().before_validate()
		if self.get(METHOD) == FACTORY:
			if self.is_new() and not self.flags.hala_factory_import:
				frappe.throw(_("Create factory-priced BOMs from an approved HALA recipe preview."))
			self.rm_cost_as_per = "Valuation Rate"
			if previous:
				headers = (
					METHOD,
					KEY,
					SOURCE,
					"item",
					"company",
					"currency",
					"quantity",
					"uom",
					IMPORT_FIELD,
				)
				lines = (
					*SNAPSHOT,
					"item_code",
					"qty",
					"uom",
					"stock_uom",
					"conversion_factor",
					"do_not_explode",
					"bom_no",
					IMPORT_FIELD,
				)
				if (
					any(self.get(k) != previous.get(k) for k in headers)
					or len(self.items) != len(previous.items)
					or any(
						new.get(k) != old.get(k)
						for new, old in zip(self.items, previous.items, strict=True)
						for k in lines
					)
				):
					frappe.throw(
						_("Original factory recipe fields are locked. Import a new recipe for changes.")
					)
			if self.get(KEY):
				lock_material_validation()
				for owner, field in [(self, "item"), *((row, "item_code") for row in self.items)]:
					_resolve(owner, owner.get(IMPORT_FIELD), field, True)
		elif previous and previous.get(METHOD) == FACTORY:
			frappe.throw(_("Original factory recipe fields are locked. Import a new recipe for changes."))
		super().before_validate()

	def get_rm_rate(self, arg, notify=True):
		if self._uses_hala_factory_cost() and arg and not arg.get("force_valuation_rate"):
			return 0
		return super().get_rm_rate(arg, notify=notify)

	def calculate_rm_cost(self, save=False):
		if not self._uses_hala_factory_cost():
			return super().calculate_rm_cost(save=save)

		rates = []
		for row in self.items:
			message = _("Invalid original factory price or quantity on BOM row {0}.").format(row.idx)
			if not cint(row.get(RECORDED)) or row.get(CURRENCY) != self.currency:
				frappe.throw(message)
			original_qty = _decimal(row.get(QUANTITY), message)
			original_factor = _decimal(row.get(FACTOR), message)
			original_rate = _decimal(row.get(RATE), message, allow_zero=True)
			amount = _decimal(row.get(AMOUNT), message, allow_zero=True)
			if (
				row.get(STOCK_UOM) != row.stock_uom
				or original_qty * original_factor
				!= Decimal(str(row.qty)) * Decimal(str(row.conversion_factor))
				or _money(original_qty * original_rate, row.precision("amount")) != amount
			):
				frappe.throw(message)
			rates.append((row, original_rate * Decimal(str(row.conversion_factor)) / original_factor, amount))

		exchange = _decimal(self.conversion_rate, _("A positive BOM currency conversion rate is required."))
		total = base_total = Decimal(0)
		for row, rate, amount in rates:
			row.rate = float(rate)
			row.base_rate = float(rate * exchange)
			row.amount = float(amount)
			base_amount = _money(amount * exchange, row.precision("base_amount"))
			row.base_amount = float(base_amount)
			row.qty_consumed_per_unit = row.stock_qty / self.quantity
			total += amount
			base_total += base_amount
			if save:
				row.db_update()
		self.raw_material_cost = float(total)
		self.base_raw_material_cost = float(base_total)

	def _uses_hala_factory_cost(self):
		return self.get(METHOD) == FACTORY and not standalone_costing_installed()
