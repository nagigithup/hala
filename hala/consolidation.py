"""Read-only dependency census for a HALA BOM rebuild."""

import frappe
from frappe.model.dynamic_links import get_dynamic_links
from frappe.model.rename_doc import get_link_fields


def incoming_links(target, names, *, dynamic=True):
	"""Include cancelled documents and child rows in addition to native delete blockers."""
	if not names:
		return []
	fields = [(r["parent"], r["fieldname"], None) for r in get_link_fields(target)]
	if dynamic:
		fields.extend((r.parent, r.fieldname, r.options) for r in get_dynamic_links())
	links = []
	for doctype, field, selector in fields:
		meta = frappe.get_meta(doctype)
		if meta.is_virtual or not (meta.issingle or frappe.db.table_exists(doctype)):
			continue
		if meta.issingle:
			doc = frappe.db.get_singles_dict(doctype)
			if doc.get(field) in names and (not selector or doc.get(selector) == target):
				links.append({"target": doc[field], "doctype": doctype, "document": doctype, "field": field})
			continue
		filters = {field: ("in", names)}
		if selector:
			filters[selector] = target
		columns = [field, "name", "docstatus"]
		if meta.istable:
			columns += ["parenttype", "parent", "idx"]
		for row in frappe.get_all(doctype, filters=filters, fields=columns):
			links.append(
				{
					"target": row[field],
					"doctype": row.parenttype or doctype,
					"document": row.parent or row.name,
					"docstatus": row.docstatus,
					"table": doctype,
					"row": row.idx,
					"field": field,
				}
			)
	return links


def audit_boms():
	"""Read-only output for bench execute. Use the actual maintenance target site."""
	boms = frappe.get_all(
		"BOM",
		fields=[
			"name",
			"item",
			"company",
			"docstatus",
			"is_active",
			"is_default",
			"modified",
			"quantity",
			"uom",
		],
		order_by="name",
	)
	names = [bom.name for bom in boms]
	outgoing = []
	if names:
		for table in ("BOM Item", "BOM Explosion Item", "BOM Secondary Item", "BOM Operation"):
			meta = frappe.get_meta(table)
			columns = [
				"parent",
				"name",
				"idx",
				*(
					field
					for field in (
						"item_code",
						"bom_no",
						"operation",
						"finished_good",
						"stock_qty",
						"stock_uom",
					)
					if meta.has_field(field)
				),
			]
			rows = frappe.get_all(table, filters={"parent": ("in", names)}, fields=columns)
			outgoing.extend({"table": table, **row} for row in rows)
	return {
		"site": frappe.local.site,
		"boms": boms,
		"incoming": incoming_links("BOM", names),
		"outgoing": outgoing,
	}
