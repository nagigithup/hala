"""Bench-only, manifest-driven retirement and zero-stock consolidation."""

import hashlib
import json
import os
import re
from collections import defaultdict
from decimal import Decimal, InvalidOperation
from pathlib import Path

import frappe
from frappe.model import child_table_fields, default_fields
from frappe.utils import cint, get_datetime, nowdate
from frappe.utils.scheduler import is_scheduler_disabled

from hala.consolidation import incoming_links
from hala.consolidation_manifest import MAPPING_FIELDS, PROTECTED_ITEMS, PROTECTED_LEGACY
from hala.materials import LEGACY_FIELD, VARIANT_FIELD, identity_text, lock_material_validation
from hala.uom import physical_uom_factor

BOM_ACTIONS = {"delete_unused", "deactivate"}
ITEM_FLAGS = (
	"is_stock_item",
	"is_fixed_asset",
	"has_batch_no",
	"has_serial_no",
	"is_purchase_item",
	"is_sales_item",
	"include_item_in_manufacturing",
	"brand",
	"item_group",
)
STOCK_FIELDS = ("name", "item_code", "warehouse", "actual_qty", "stock_value")
PRICE_TERMS = (
	"price_list",
	"currency",
	"supplier",
	"customer",
	"batch_no",
	"packing_unit",
	"buying",
	"selling",
	"valid_from",
	"valid_upto",
	"lead_time_days",
	"reference",
)
ADMIN_LINKS = {
	"Item Price",
	"Bin",
	"Stock Ledger Entry",
	"Item Barcode",
	"Item Default",
	"UOM Conversion Detail",
	"Comment",
	"Communication",
	"Version",
	"File",
	"Activity Log",
}
TERMINAL = {
	"Closed",
	"Completed",
	"Stopped",
	"Delivered",
	"Paid",
	"Return",
	"Credit Note Issued",
	"Debit Note Issued",
}
INVOICES = {"Purchase Invoice", "Sales Invoice", "POS Invoice"}
ITEM_WAREHOUSE_REPOST = "Item and Warehouse"
SUPPORTED_BOM_EXTENSIONS = {
	"hala.api.factory_bom.FactoryBOMCosting",
	"hala_bom_costing.bom.BOMCostingMixin",
}


def _json(value):
	return json.dumps(value, default=str, sort_keys=True, ensure_ascii=False)


def _private_file(folder, filename, suffix):
	if not isinstance(filename, str) or Path(filename).name != filename or not filename.endswith(suffix):
		frappe.throw(f"Provide a {suffix} filename inside private/{folder}.")
	root = Path(frappe.get_site_path("private", folder)).resolve()
	path = root / filename
	if path.resolve() != path or not path.is_file() or not path.stat().st_size:
		frappe.throw(f"File not found in private/{folder}: {filename}")
	return path


def _backup(filename):
	site_slug = re.escape(frappe.local.site.replace(".", "_"))
	match = re.fullmatch(rf"(\d{{8}}_\d{{6}}-{site_slug})-database(-enc)?\.sql\.gz", filename or "")
	if not match:
		frappe.throw("Provide the full Bench backup for this site, created with --with-files.")
	path = _private_file("backups", filename, ".sql.gz")
	stem, enc = match.group(1), match.group(2) or ""
	_private_file("backups", f"{stem}-site_config_backup{enc}.json", ".json")
	for label in ("files", "private-files"):
		base = f"{stem}-{label}{enc}"
		ext = ".tgz" if path.with_name(f"{base}.tgz").is_file() else ".tar"
		_private_file("backups", base + ext, ext)
	return path


def _manifest(filename):
	with _private_file("hala-consolidation", filename, ".json").open(encoding="utf-8") as handle:
		data = json.load(handle)
	if not isinstance(data, dict) or data.get("site") != frappe.local.site:
		frappe.throw("The HALA manifest must name the current bench site.")
	if set(data) - {"site", "bom_actions", "item_mappings", "uom_conversions"}:
		frappe.throw("Unknown HALA manifest fields.")
	boms, items = data.get("bom_actions", []), data.get("item_mappings", [])
	units = data.get("uom_conversions", [])
	if (
		not isinstance(boms, list)
		or not isinstance(items, list)
		or not isinstance(units, list)
		or not (boms or items or units)
	):
		frappe.throw("Provide BOM actions, applied mappings or approved UOM conversions.")
	seen = set()
	for row in boms:
		if (
			not isinstance(row, dict)
			or set(row) != {"bom", "action"}
			or (
				not isinstance(row["bom"], str)
				or not row["bom"]
				or row["bom"] in seen
				or not isinstance(row["action"], str)
				or row["action"] not in BOM_ACTIONS
			)
		):
			frappe.throw("Each BOM action needs a unique BOM and a supported action.")
		seen.add(row["bom"])
	secondary = set()
	primary = set()
	for row in items:
		if (
			not isinstance(row, dict)
			or set(row) != set(MAPPING_FIELDS)
			or (
				any(not isinstance(row[key], str) or not row[key].strip() for key in MAPPING_FIELDS)
				or row["status"] != "Applied"
				or row["secondary_item_code"] in secondary
			)
		):
			frappe.throw("Every mapping must be a complete, unique and previously applied mapping.")
		secondary.add(row["secondary_item_code"])
		primary.add(row["primary_item_code"])
	if secondary & primary:
		frappe.throw("Mapping chains and secondary-to-self mappings require manual review.")
	unit_pairs = set()
	for row in units:
		if (
			not isinstance(row, dict)
			or set(row) != {"item", "stock_uom", "uom", "factor"}
			or any(not isinstance(value, str) or not value.strip() for value in row.values())
			or (row["item"], row["uom"]) in unit_pairs
			or row["item"] in secondary
		):
			frappe.throw("Provide each approved UOM for a primary Item once.")
		unit_pairs.add((row["item"], row["uom"]))
	return boms, items, units


def _group(rows, key):
	result = defaultdict(list)
	for row in rows:
		result[row[key]].append(row)
	return result


def _disposition(link):
	doctype, name = link["doctype"], link["document"]
	if link.get("docstatus") == 2:
		return "cancelled"
	if link.get("docstatus") != 1:
		return "open"
	meta = frappe.get_meta(doctype)
	fields = [field for field in ("status", "outstanding_amount") if meta.has_field(field)]
	record = frappe.db.get_value(doctype, name, fields, as_dict=True) if fields else None
	if doctype in INVOICES and record and record.get("outstanding_amount") is not None:
		return "settled" if not record.outstanding_amount else "open balance"
	if doctype == "Stock Entry" or record and record.get("status") in TERMINAL:
		return "closed"
	return "open"


def _merged_repost_items(record):
	try:
		rows = json.loads(record.items_to_be_repost or "[]")
	except (TypeError, ValueError):
		return None
	if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
		return None
	return rows


def _covers_skipped_repost(entry, skipped):
	if (
		entry.get("repost_item_valuation") != skipped.name
		or entry.get("item_code") != skipped.item_code
		or entry.get("warehouse") != skipped.warehouse
		or not skipped.posting_date
		or skipped.posting_time is None
		or not entry.get("posting_datetime")
	):
		return False
	try:
		return get_datetime(entry["posting_datetime"]) == get_datetime(
			f"{skipped.posting_date} {skipped.posting_time}"
		)
	except (TypeError, ValueError):
		return False


def _repost_evidence():
	"""Match skipped jobs to a submitted completed batch and find open repost work."""
	rows = frappe.get_all(
		"Repost Item Valuation",
		filters={"docstatus": ("!=", 2)},
		fields=[
			"name",
			"docstatus",
			"status",
			"item_code",
			"warehouse",
			"based_on",
			"posting_date",
			"posting_time",
			"voucher_type",
			"voucher_no",
			"items_to_be_repost",
			"modified",
		],
		order_by="name",
	)
	skipped = {
		row.name: row
		for row in rows
		if row.docstatus == 1 and row.status == "Skipped" and row.based_on == ITEM_WAREHOUSE_REPOST
	}
	completed = defaultdict(list)
	pending = defaultdict(list)
	unscoped = []
	for row in rows:
		entries = _merged_repost_items(row)
		if row.docstatus == 1 and row.status == "Completed":
			if row.based_on == ITEM_WAREHOUSE_REPOST:
				for entry in entries or []:
					job = skipped.get(entry.get("repost_item_valuation"))
					if job and row.name != job.name and _covers_skipped_repost(entry, job):
						completed[job.name].append(
							{"name": row.name, "modified": row.modified, "skipped_modified": job.modified}
						)
			continue
		if row.docstatus == 1 and row.status == "Skipped":
			continue
		evidence = {"name": row.name, "status": row.status, "modified": row.modified}
		items = {row.item_code} - {None, ""}
		items.update(entry["item_code"] for entry in entries or [] if entry.get("item_code"))
		if row.based_on == "Transaction" and row.voucher_type and row.voucher_no:
			items.update(
				frappe.get_all(
					"Stock Ledger Entry",
					filters={"voucher_type": row.voucher_type, "voucher_no": row.voucher_no},
					pluck="item_code",
				)
			)
		if not items or entries is None:
			unscoped.append(evidence)
		for item in items:
			pending[item].append(evidence)
	return completed, pending, unscoped


def _bom_plan(requests):
	links = _group(incoming_links("BOM", [row["bom"] for row in requests]), "target")
	result = []
	for row in requests:
		name, action = row["bom"], row["action"]
		doc = frappe.db.get_value(
			"BOM", name, ["item", "docstatus", "is_active", "is_default", "modified"], as_dict=True
		)
		all_links = links[name]
		foreign = [
			link
			for link in all_links
			if (link["doctype"], link["field"], link["document"])
			!= ("Item", "default_bom", doc.item if doc else None)
		]
		blockers = []
		if doc:
			if action == "delete_unused":
				blockers = [f"{link['doctype']} {link['document']} ({link['field']})" for link in foreign]
				if frappe.db.get_value("BOM", name, "bom_creator"):
					blockers.append("Linked BOM Creator")
			elif doc.docstatus != 1:
				blockers = ["Deactivation requires a submitted BOM."]
			elif doc.is_active or doc.is_default:
				for link in foreign:
					doctype, dependency = link["doctype"], link["document"]
					if doctype in ADMIN_LINKS:
						continue
					if doctype in ("BOM", "Subcontracting BOM"):
						active = frappe.db.get_value(doctype, dependency, "is_active")
						if not active or link.get("docstatus") == 2:
							continue
					elif _disposition(link) in {"cancelled", "closed", "settled"}:
						continue
					blockers.append(f"Open {doctype} {dependency}")
			elif any(link not in foreign for link in all_links):
				blockers.append("An inactive BOM still has an Item default pointer.")
		status = "blocked" if blockers else "ready"
		if not doc:
			if (
				action == "delete_unused"
				and not all_links
				and frappe.db.exists("Deleted Document", {"deleted_doctype": "BOM", "deleted_name": name})
			):
				status = "already applied"
			else:
				blockers = ["BOM is missing or still has references."]
				status = "blocked"
		elif status == "ready" and action == "deactivate" and not (doc.is_active or doc.is_default):
			status = "already applied"
		result.append(
			{**row, "status": status, "blockers": sorted(set(blockers)), "data": doc, "links": all_links}
		)
	return result


def _unit_factor(item, uom):
	if not uom or uom == item.stock_uom:
		return Decimal(1)
	factors = [Decimal(str(row.conversion_factor)) for row in item.uoms if row.uom == uom]
	physical = physical_uom_factor(uom, item.stock_uom)
	if len(factors) == 1 and factors[0] > 0 and (physical is None or physical == factors[0]):
		return factors[0]
	return None


def _price_covered(row, others, secondary, primary, factor, alternate_uom):
	source = _unit_factor(secondary, row.uom)
	if source is None:
		return False
	for other in others:
		if tuple(row.get(key) for key in PRICE_TERMS) != tuple(other.get(key) for key in PRICE_TERMS):
			continue
		target = _unit_factor(primary, other.uom)
		if target is None and other.uom == alternate_uom:
			target = factor
		if (
			target
			and Decimal(str(row.price_list_rate)) * target
			== Decimal(str(other.price_list_rate)) * source * factor
		):
			return True
	return False


def _history(code, purchases, ledger):
	return (purchases.get(code, 0), len(ledger.get(code, [])))


def _defaults(item):
	return sorted(
		_json(
			{
				k: row.get(k)
				for k in row.meta.get_valid_columns()
				if k not in default_fields + child_table_fields
			}
		)
		for row in item.item_defaults
	)


def _item_plans(requests, retiring):
	if not requests:
		return []
	secondaries = [row["secondary_item_code"] for row in requests]
	codes = sorted(set(secondaries) | {row["primary_item_code"] for row in requests})
	items = {code: frappe.get_doc("Item", code) for code in codes if frappe.db.exists("Item", code)}
	links = _group(incoming_links("Item", secondaries), "target")
	bins = _group(
		frappe.get_all("Bin", filters={"item_code": ("in", secondaries)}, fields=STOCK_FIELDS), "item_code"
	)
	ledger = _group(
		frappe.get_all(
			"Stock Ledger Entry",
			filters={"item_code": ("in", codes), "is_cancelled": 0},
			fields=["name", "item_code", "warehouse", "qty_after_transaction", "stock_value"],
			order_by="posting_datetime, creation, name",
		),
		"item_code",
	)
	prices = _group(
		frappe.get_all(
			"Item Price",
			filters={"item_code": ("in", codes)},
			fields=["name", "item_code", "price_list_rate", "uom", *PRICE_TERMS],
		),
		"item_code",
	)
	purchases = defaultdict(int)
	for table in ("Purchase Invoice Item", "Purchase Receipt Item"):
		rows = frappe.get_all(
			table, filters={"docstatus": 1, "item_code": ("in", codes)}, fields=["item_code", "parent"]
		)
		for code, parents in _group(rows, "item_code").items():
			purchases[code] += len({record.parent for record in parents})
	legacy_items = _group(
		frappe.get_all(
			"Item",
			filters={LEGACY_FIELD: ("in", [row["legacy_item_code"] for row in requests]), "disabled": 0},
			fields=["name", LEGACY_FIELD, VARIANT_FIELD],
		),
		LEGACY_FIELD,
	)
	requests_by_legacy = _group(requests, "legacy_item_code")
	completed_reposts, pending_reposts, unscoped_reposts = _repost_evidence()
	result = []
	for row in requests:
		s, p = row["secondary_item_code"], row["primary_item_code"]
		legacy, original, target = (
			row[key] for key in ("legacy_item_code", "original_stock_uom", "target_stock_uom")
		)
		secondary, primary = items.get(s), items.get(p)
		blockers = []
		pending = {job["name"]: job for job in pending_reposts[s] + pending_reposts[p] + unscoped_reposts}
		skipped_reposts = {}
		for job in pending.values():
			blockers.append(f"Unresolved Repost Item Valuation {job['name']} ({job['status']}).")
		stock = list({rec.warehouse: rec for rec in ledger[s]}.values())
		active = [r.name for r in legacy_items[legacy]]
		expected = {candidate["secondary_item_code"] for candidate in requests_by_legacy[legacy]} | {p}
		single_primary = all(candidate["primary_item_code"] == p for candidate in requests_by_legacy[legacy])
		uom_change = False
		if legacy in PROTECTED_LEGACY or {s, p} & PROTECTED_ITEMS:
			blockers.append("Unresolved salt identity or training-company default.")
		if not secondary or not primary:
			blockers.append("One of the Items is missing.")
		else:
			if (
				secondary.get(LEGACY_FIELD) != legacy
				or primary.get(LEGACY_FIELD) != legacy
				or secondary.stock_uom != original
				or primary.stock_uom != target
				or identity_text(secondary.item_name) != identity_text(primary.item_name)
				or primary.disabled
				or not single_primary
				or set(active) - expected
				or any(
					item.has_variants or item.variant_of or item.get(VARIANT_FIELD)
					for item in (secondary, primary)
				)
				or any(secondary.get(key) != primary.get(key) for key in ITEM_FLAGS)
				or not primary.is_stock_item
				or primary.is_fixed_asset
				or primary.end_of_life
				and str(primary.end_of_life) < nowdate()
				or not frappe.db.get_value("UOM", target, "enabled")
			):
				blockers.append("Identity, stock UOM, active Items or operational flags differ.")
			if _history(p, purchases, ledger) < _history(s, purchases, ledger):
				blockers.append("The proposed secondary has stronger submitted purchase or ledger history.")
			if secondary.barcodes:
				blockers.append("The secondary still owns barcodes.")
			if set(_defaults(secondary)) - set(_defaults(primary)):
				blockers.append("The secondary has unmatched transactional defaults.")
			if any(rec.actual_qty or rec.stock_value for rec in bins[s]) or any(
				rec.qty_after_transaction or rec.stock_value for rec in stock
			):
				blockers.append("A warehouse has stock quantity or residual stock value.")
			factor = Decimal(1) if original == target else physical_uom_factor(original, target)
			try:
				supplied = Decimal(row["quantity_conversion_factor"])
			except InvalidOperation:
				supplied = None
			if not factor or factor != supplied:
				blockers.append("Stock units or approved conversion need manual verification.")
			else:
				for item in (primary, secondary):
					for unit in item.uoms:
						physical = physical_uom_factor(unit.uom, item.stock_uom)
						if physical and Decimal(str(unit.conversion_factor)) != physical:
							blockers.append(f"Conflicting factor for {item.name} / {unit.uom}.")
				already = [rec for rec in primary.uoms if rec.uom == original]
				if len(already) > 1 or already and Decimal(str(already[0].conversion_factor)) != factor:
					blockers.append("Conflicting primary alternate UOM.")
				elif original != target and not already:
					uom_change = bool(frappe.db.get_value("UOM", original, "enabled"))
					if not uom_change:
						blockers.append("The alternate UOM is unavailable.")
				for price in prices[s]:
					if (not price.valid_upto or str(price.valid_upto) >= nowdate()) and not _price_covered(
						price, prices[p], secondary, primary, factor, original if uom_change else None
					):
						blockers.append(f"Applicable price {price.name} has no equivalent on the primary.")
			for link in links[s]:
				doctype, name = link["doctype"], link["document"]
				if doctype in ADMIN_LINKS:
					continue
				if doctype == "Repost Item Valuation" and name in completed_reposts:
					skipped_reposts[name] = completed_reposts[name]
					continue
				if doctype == "BOM" and (
					name in retiring
					or link.get("docstatus") == 1
					and not frappe.db.get_value("BOM", name, "is_active")
				):
					continue
				if _disposition(link) not in {"cancelled", "closed", "settled"}:
					blockers.append(f"Open {doctype} {name} ({link['field']}).")
		status = "blocked" if blockers else "ready"
		if status == "ready" and secondary.disabled and not uom_change:
			status = "already applied"
		result.append(
			{
				**row,
				"status": status,
				"source_status": row["status"],
				"blockers": sorted(set(blockers)),
				"add_uom": uom_change,
				"active_items": sorted(active),
				"warehouses": bins[s],
				"last_ledger_by_warehouse": stock,
				"links": links[s],
				"repost_evidence": {"pending": pending, "verified_skipped": skipped_reposts},
				"prices": prices[s] + prices[p],
				"history": {code: _history(code, purchases, ledger) for code in (s, p)},
				"modified": {code: items[code].modified for code in (s, p) if code in items},
			}
		)
	return result


def _conversion_plans(requests):
	result = []
	for row in requests:
		code, stock, uom = (row[key] for key in ("item", "stock_uom", "uom"))
		item = frappe.get_doc("Item", code) if frappe.db.exists("Item", code) else None
		factor = physical_uom_factor(uom, stock)
		blockers = []
		already = []
		if code in PROTECTED_ITEMS or item and item.get(LEGACY_FIELD) in PROTECTED_LEGACY:
			blockers.append("Unresolved salt identity or training-company default.")
		try:
			valid_factor = factor in (Decimal("0.001"), Decimal(1000)) and factor == Decimal(row["factor"])
		except InvalidOperation:
			valid_factor = False
		if (
			not valid_factor
			or not item
			or item.disabled
			or not item.is_stock_item
			or item.has_variants
			or item.end_of_life
			and str(item.end_of_life) < nowdate()
			or item.stock_uom != stock
			or not all(frappe.db.get_value("UOM", unit, "enabled") for unit in (stock, uom))
		):
			blockers.append("Active Item, stock UOM or exact mass/volume conversion could not be verified.")
		else:
			if not any(
				frappe.db.exists(table, {"item_code": code, "docstatus": 1})
				for table in ("Purchase Invoice Item", "Purchase Receipt Item")
			):
				blockers.append("The explicit UOM candidate lacks submitted purchasing evidence.")
			already = [unit.conversion_factor for unit in item.uoms if unit.uom == uom]
			if len(already) > 1 or any(
				physical_uom_factor(unit.uom, stock) == factor
				and Decimal(str(unit.conversion_factor)) != factor
				for unit in item.uoms
			):
				blockers.append("An existing Item conversion conflicts with the physical factor.")
		status = "blocked" if blockers else "already applied" if already else "ready"
		result.append(
			{**row, "status": status, "blockers": blockers, "modified": item.modified if item else None}
		)
	return result


def _plan(filename):
	requested_boms, mappings, requested_units = _manifest(filename)
	boms = _bom_plan(requested_boms)
	items = _item_plans(mappings, {row["bom"] for row in boms if row["status"] != "blocked"})
	units = _conversion_plans(requested_units)
	for row in boms + items:
		for key in ("links", "prices", "warehouses", "last_ledger_by_warehouse"):
			if key in row:
				row[key].sort(key=_json)
	extensions = set(frappe.get_hooks("extend_doctype_class", {}).get("BOM", []))
	overrides = frappe.get_hooks("override_doctype_class", {}).get("BOM", [])
	scripts = frappe.get_all(
		"Server Script",
		filters={
			"disabled": 0,
			"reference_doctype": ("in", ["BOM", "BOM Item", "Item", "UOM Conversion Detail"]),
		},
		pluck="name",
		order_by="name",
	)
	environment_blockers = [
		*(f"Review active Server Script {name}." for name in scripts),
		*(
			f"Review BOM controller hook {path}."
			for path in sorted((extensions - SUPPORTED_BOM_EXTENSIONS) | set(overrides))
		),
	]
	output = {
		"site": frappe.local.site,
		"boms": boms,
		"items": items,
		"uom_conversions": units,
		"environment_blockers": environment_blockers,
	}
	return {
		**output,
		"approval": hashlib.sha256(_json(output).encode()).hexdigest(),
		"ready": sum(row["status"] == "ready" for row in boms + items + units),
		"blocked": len(environment_blockers)
		+ sum(row["status"] == "blocked" for row in boms + items + units),
	}


def preview(filename):
	"""Read current site data. The returned approval covers the exact proposed batch."""
	return _plan(filename)


def _write_archive(path, value):
	with os.fdopen(
		os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w", encoding="utf-8"
	) as handle:
		handle.write(_json(value))
		handle.flush()
		os.fsync(handle.fileno())


def _add_item_uom(item, uom, factor):
	# Item.on_update also rewrites Item Price metadata.
	if not any(unit.uom == uom for unit in item.uoms):
		item.append("uoms", {"uom": uom, "conversion_factor": float(factor)}).db_insert()
		frappe.clear_document_cache("Item", item.name)


def apply(filename, approval, backup_file):
	"""Execute the approved batch atomically during a backed-up maintenance window."""
	if not cint(frappe.conf.maintenance_mode) or not (
		cint(frappe.conf.pause_scheduler) or is_scheduler_disabled(verbose=False)
	):
		frappe.throw(
			"Enable maintenance mode and pause or disable the scheduler before applying HALA changes."
		)
	backup = _backup(backup_file)
	lock_material_validation()
	plan = _plan(filename)
	if plan["approval"] != approval or plan["blocked"]:
		frappe.throw(
			"The current HALA preview changed or contains blockers. Apply a freshly reviewed ready batch."
		)
	if not plan["ready"]:
		return {"site": frappe.local.site, "applied": 0, "approval": approval}
	boms = [frappe.get_doc("BOM", row["bom"]) for row in plan["boms"] if row["status"] == "ready"]
	mappings = [row for row in plan["items"] if row["status"] == "ready"]
	units = [row for row in plan["uom_conversions"] if row["status"] == "ready"]
	item_names = {row[key] for row in mappings for key in ("secondary_item_code", "primary_item_code")} | {
		row["item"] for row in units
	}
	items = {name: frappe.get_doc("Item", name) for name in sorted(item_names)}
	attempt = f"{approval}-{frappe.generate_hash(length=12)}"
	archive = backup.parent.parent / "hala-consolidation" / f"before-{attempt}.json"
	_write_archive(
		archive,
		{
			"plan": plan,
			"backup": backup.name,
			"boms": [doc.as_dict() for doc in boms],
			"items": [doc.as_dict() for doc in items.values()],
		},
	)

	try:
		for doc in boms:
			action = next(row["action"] for row in plan["boms"] if row["bom"] == doc.name)
			if action == "delete_unused":
				if doc.docstatus == 1:
					doc.cancel()
				frappe.delete_doc("BOM", doc.name, delete_permanently=False)
			else:
				doc.is_active = doc.is_default = 0
				doc.save()
		for row in mappings:
			secondary = items[row["secondary_item_code"]]
			primary = items[row["primary_item_code"]]
			if row["add_uom"]:
				_add_item_uom(primary, row["original_stock_uom"], row["quantity_conversion_factor"])
			if not secondary.disabled:
				secondary.db_set("disabled", 1)
		for row in units:
			_add_item_uom(items[row["item"]], row["uom"], row["factor"])
	except Exception:
		frappe.db.rollback()
		raise

	result = {
		"site": frappe.local.site,
		"applied": plan["ready"],
		"archive": str(archive),
		"approval": approval,
	}
	frappe.db.after_commit.add(lambda: _write_archive(archive.with_name(f"applied-{attempt}.json"), result))
	return result
