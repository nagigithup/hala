"""HALA's material identity rules. Stock UOM is never an identity discriminator."""

from html import escape
from unicodedata import normalize

import frappe
from frappe import _
from frappe.utils import cint, get_link_to_form, getdate

LEGACY_FIELD = "custom_oldseries"
VARIANT_FIELD = "custom_hala_verified_material_variant"
VARIANT_CUSTOM_FIELD = f"Item-{VARIANT_FIELD}"


def legacy_code(value):
	return str(value).strip() if value is not None else ""


def identity_text(value):
	return " ".join(normalize("NFC", str(value or "")).casefold().split())


def require_material_fields():
	meta = frappe.get_meta("Item")
	if not (meta.has_field(LEGACY_FIELD) and meta.has_field(VARIANT_FIELD)):
		frappe.throw(
			_("HALA material verification is unavailable. Ask your administrator to migrate the site.")
		)


def lock_material_validation():
	"""Serialize identity changes even when no Item exists for the code yet."""
	if not frappe.db.get_value("Custom Field", VARIANT_CUSTOM_FIELD, "name", for_update=True):
		frappe.throw(
			_("HALA material verification is unavailable. Ask your administrator to migrate the site.")
		)


def active_materials(code, for_update=False):
	return frappe.qb.get_query(
		"Item",
		filters={LEGACY_FIELD: code, "disabled": 0, "has_variants": 0},
		fields=[
			"name",
			"item_name",
			"stock_uom",
			"variant_of",
			"end_of_life",
			"is_fixed_asset",
			"include_item_in_manufacturing",
			"is_stock_item",
			VARIANT_FIELD,
		],
		order_by="name",
		for_update=for_update,
	).run(as_dict=True)


def _item_links(items):
	return ", ".join(
		get_link_to_form("Item", row.name, escape(row.name))
		for row in items
		if frappe.has_permission("Item", "read", doc=row.name)
	) or _("an item you do not have permission to view")


def validate_item_identity(doc, method=None):
	previous = doc.get_doc_before_save()
	code = legacy_code(doc.get(LEGACY_FIELD))
	variant = identity_text(doc.get(VARIANT_FIELD))
	old_code = legacy_code(previous.get(LEGACY_FIELD)) if previous else ""
	old_variant = identity_text(previous.get(VARIANT_FIELD)) if previous else ""

	if variant != old_variant and (
		frappe.session.user != "Administrator" and "System Manager" not in frappe.get_roles()
	):
		frappe.throw(
			_("Only a System Manager can verify a distinct HALA material variant."), frappe.PermissionError
		)
	if variant and not code:
		frappe.throw(_("Enter a legacy material code before verifying a HALA material variant."))
	if doc.get(LEGACY_FIELD) and doc.get(LEGACY_FIELD) != code:
		doc.set(LEGACY_FIELD, code)
	if variant != old_variant:
		doc.set(VARIANT_FIELD, variant or None)

	if not code or cint(doc.disabled) or cint(doc.has_variants):
		return
	if (
		previous
		and not (cint(previous.disabled) or cint(previous.has_variants))
		and code == old_code
		and variant == old_variant
	):
		return

	require_material_fields()
	lock_material_validation()
	is_new = doc.is_new()
	conflicts = [
		row
		for row in active_materials(code, for_update=True)
		if (is_new or row.name != doc.name)
		and (not variant or identity_text(row.get(VARIANT_FIELD)) == variant)
	]
	if conflicts:
		frappe.throw(
			_(
				"Legacy material {0} already has an active Item: {1}. Use its UOM table or ask a System Manager to verify a distinct variant."
			).format(escape(code), _item_links(conflicts)),
			title=_("Duplicate HALA material"),
		)


def resolve_primary(code, *, item_code=None, item_name=None, variant=None, for_update=False):
	code = legacy_code(code)
	if not code:
		frappe.throw(_("Enter a legacy material code for the BOM import."))
	require_material_fields()
	active = active_materials(code, for_update=for_update)
	if not active:
		frappe.throw(_("Legacy material {0} has no active Item.").format(escape(code)))

	identities = [identity_text(row.get(VARIANT_FIELD)) for row in active]
	if len(set(identities)) != len(identities):
		frappe.throw(
			_(
				"Legacy material {0} has ambiguous active Items: {1}. Verify the distinct materials before importing."
			).format(escape(code), _item_links(active))
		)

	selected = [
		row
		for row in active
		if (not item_code or row.name == item_code)
		and (not item_name or identity_text(row.item_name) == identity_text(item_name))
		and (not variant or identity_text(row.get(VARIANT_FIELD)) == identity_text(variant))
	]
	if len(selected) != 1:
		frappe.throw(
			_(
				"Select one verified active Item for legacy material {0}: {1}. A UOM does not identify a variant."
			).format(escape(code), _item_links(active))
		)
	item = frappe.get_doc("Item", selected[0].name)
	item.check_permission("read")
	if (
		not cint(item.is_stock_item)
		or not cint(item.include_item_in_manufacturing)
		or cint(item.is_fixed_asset)
		or (item.end_of_life and getdate(item.end_of_life) < getdate())
	):
		frappe.throw(_("Item {0} is unavailable for manufacturing.").format(escape(item.name)))
	return item
