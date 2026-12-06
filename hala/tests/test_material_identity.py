from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from hala.api.bom_import import IMPORT_FIELD, preview_legacy_bom
from hala.api.factory_bom import create_factory_bom, preview_factory_bom
from hala.api.portal import save_document
from hala.materials import LEGACY_FIELD, VARIANT_FIELD, resolve_primary, validate_item_identity


class TestHALAMaterialIdentity(IntegrationTestCase):
	def setUp(self):
		super().setUp()
		self.legacy = "00-" + frappe.generate_hash(length=12)

	def make_item(self, stock_uom="Kg", legacy=None, variant=None, uoms=None):
		item_code = "HALA-MATERIAL-" + frappe.generate_hash(length=12)
		return frappe.get_doc(
			{
				"doctype": "Item",
				"item_code": item_code,
				"item_name": item_code,
				"item_group": frappe.db.get_value("Item Group", {"is_group": 0}, "name") or "All Item Groups",
				"stock_uom": stock_uom,
				"is_stock_item": 1,
				"include_item_in_manufacturing": 1,
				"uoms": uoms or [],
				LEGACY_FIELD: self.legacy if legacy is None else legacy,
				VARIANT_FIELD: variant,
			}
		).insert()

	def recipe(self, component, **changes):
		return {
			"doctype": "BOM",
			"item_legacy_code": self.legacy + "-output",
			"company": frappe.db.get_value("Company", {"is_group": 0}, "name"),
			"uom": "Gram",
			"quantity": 1000,
			"items": [{"legacy_code": self.legacy, "qty": 250, "uom": "Gram", "rate": 0.021, **component}],
			**changes,
		}

	def test_active_duplicate_in_another_uom_is_rejected_with_item_link(self):
		primary = self.make_item(legacy=f"  {self.legacy} ")
		with self.assertRaisesRegex(frappe.ValidationError, primary.name):
			self.make_item(stock_uom="Gram")
		self.assertEqual(primary.get(LEGACY_FIELD), self.legacy)
		primary.append("uoms", {"uom": "Gram", "conversion_factor": 0.001})
		primary.save()
		self.assertEqual(resolve_primary(self.legacy).name, primary.name)

	def test_disabled_item_does_not_occupy_identity_but_cannot_be_reactivated_over_primary(self):
		retired = self.make_item(stock_uom="Gram")
		retired.disabled = 1
		retired.save()
		primary = self.make_item()
		self.assertEqual(resolve_primary(self.legacy).name, primary.name)
		retired.disabled = 0
		with self.assertRaisesRegex(frappe.ValidationError, primary.name):
			retired.save()

	def test_verified_variants_require_identity_not_uom(self):
		primary = self.make_item()
		other = self.make_item(stock_uom="Gram", variant="Reviewed Pack")
		with self.assertRaisesRegex(frappe.ValidationError, "Select one verified active Item"):
			resolve_primary(self.legacy)
		self.assertEqual(resolve_primary(self.legacy, item_code=primary.name).name, primary.name)
		self.assertEqual(resolve_primary(self.legacy, variant="REVIEWED PACK").name, other.name)
		with self.assertRaisesRegex(frappe.ValidationError, other.name):
			self.make_item(variant="  Reviewed  pack ")

	def test_existing_unverified_group_cannot_be_imported_even_with_item_pin(self):
		primary = self.make_item()
		other = self.make_item(stock_uom="Gram", legacy=self.legacy + "-previous")
		frappe.db.set_value("Item", other.name, LEGACY_FIELD, self.legacy)
		other.reload()
		other.description = "Existing material awaiting review"
		other.save()
		with self.assertRaisesRegex(frappe.ValidationError, "ambiguous active Items"):
			resolve_primary(self.legacy, item_code=primary.name, item_name=primary.item_name)
		plain = frappe.get_doc(
			{
				"doctype": "BOM",
				"company": frappe.db.get_value("Company", {"is_group": 0}, "name"),
				"item": primary.name,
				"quantity": 1,
				"items": [{"item_code": other.name, "qty": 1, "uom": "Gram"}],
			}
		)
		with patch.dict(frappe.flags, {"in_import": True}):
			with self.assertRaisesRegex(frappe.ValidationError, "ambiguous active Items"):
				plain.insert()

	def test_old_recipe_pin_does_not_disambiguate_verified_products(self):
		primary = self.make_item()
		self.make_item(stock_uom="Gram", variant="Reviewed Pack")
		output = self.make_item(legacy=self.legacy + "-output")
		approved = frappe.get_doc(
			{
				"doctype": "BOM",
				"company": frappe.db.get_value("Company", {"is_group": 0}, "name"),
				"item": output.name,
				"quantity": 1,
				"items": [{"item_code": primary.name, "qty": 1, "uom": "Kg", "conversion_factor": 1}],
			}
		)
		approved.set("custom_recipe_cost_source", "HALA approved recipe")
		with self.assertRaisesRegex(frappe.ValidationError, "Select one verified active Item"):
			approved.insert()

	def test_verification_is_restricted_to_system_managers(self):
		new = frappe.get_doc(
			{
				"doctype": "Item",
				LEGACY_FIELD: self.legacy,
				VARIANT_FIELD: "Reviewed Pack",
			}
		)
		with self.set_user("Guest"):
			with self.assertRaises(frappe.PermissionError):
				validate_item_identity(new)

	def test_portal_import_normalizes_mass_quantity_and_inverse_rate(self):
		primary = self.make_item()
		output = self.make_item(legacy=self.legacy + "-output")
		payload = preview_legacy_bom(self.recipe({}))
		self.assertEqual((payload["item"], payload["quantity"], payload["uom"]), (output.name, 1, "Kg"))
		row = payload["items"][0]
		self.assertEqual(
			(row["item_code"], row["qty"], row["uom"], row["conversion_factor"], row["rate"]),
			(primary.name, 0.25, "Kg", 1, 21),
		)
		result = save_document(self.recipe({}))
		saved = frappe.get_doc("BOM", result["doc"]["name"])
		self.assertEqual(
			(saved.item, saved.quantity, saved.items[0].item_code, saved.items[0].stock_qty),
			(output.name, 1, primary.name, 0.25),
		)

	def test_native_insert_uses_configured_alternate_when_factor_is_blank(self):
		primary = self.make_item(uoms=[{"uom": "Gram", "conversion_factor": 0.001}])
		output = self.make_item(legacy=self.legacy + "-output")
		saved = frappe.get_doc(
			{
				"doctype": "BOM",
				"company": frappe.db.get_value("Company", {"is_group": 0}, "name"),
				"quantity": 1,
				IMPORT_FIELD: self.legacy + "-output",
				"items": [{IMPORT_FIELD: self.legacy, "uom": "Gram", "qty": 250}],
			}
		).insert()
		row = saved.items[0]
		self.assertEqual(
			(saved.item, row.item_code, row.uom, row.conversion_factor, row.stock_qty),
			(output.name, primary.name, "Gram", 0.001, 0.25),
		)

	def test_import_rejects_conflicting_factor_unknown_unit_and_rounding(self):
		self.make_item()
		self.make_item(legacy=self.legacy + "-output")
		with self.assertRaisesRegex(frappe.ValidationError, "differs from the verified factor"):
			preview_legacy_bom(self.recipe({"conversion_factor": 1}))
		with self.assertRaisesRegex(frappe.ValidationError, "no valid conversion"):
			preview_legacy_bom(self.recipe({"uom": "Nos"}))
		with self.assertRaisesRegex(frappe.ValidationError, "current BOM precision"):
			preview_legacy_bom(self.recipe({"qty": "0.000000001"}))

	def test_factory_import_preserves_source_cost_and_small_converted_quantities(self):
		material = self.make_item(uoms=[{"uom": "Gram", "conversion_factor": 0.001}])
		liquid = self.make_item(
			stock_uom="Litre",
			legacy=self.legacy + "-liquid",
			uoms=[{"uom": "Millilitre", "conversion_factor": 0.001}],
		)
		self.make_item(legacy=self.legacy + "-output")
		recipe = self.recipe({"qty": "2.35", "amount": "0.05"})
		recipe["items"].append(
			{
				"legacy_code": liquid.get(LEGACY_FIELD),
				"qty": "3.5",
				"uom": "Millilitre",
				"rate": "2",
				"amount": "7",
			}
		)
		get_default = frappe.db.get_default
		with patch.object(
			frappe.db,
			"get_default",
			side_effect=lambda field, *args, **kwargs: (
				"6" if field == "float_precision" else get_default(field, *args, **kwargs)
			),
		):
			result = preview_factory_bom(recipe, "Factory workbook, test recipe")
			self.assertEqual(result["recipe_cost"], "7.05")
			with self.assertRaisesRegex(frappe.ValidationError, "preview has changed"):
				create_factory_bom(recipe, "Factory workbook, another version", result["approval"])
			saved = create_factory_bom(recipe, "Factory workbook, test recipe", result["approval"])
			self.assertEqual(
				saved["name"],
				create_factory_bom(recipe, "Factory workbook, test recipe", result["approval"])["name"],
			)
			bom = frappe.get_doc("BOM", saved["name"])
			self.assertEqual(
				(bom.docstatus, bom.is_active, bom.is_default, bom.raw_material_cost), (0, 0, 0, 7.05)
			)
			self.assertEqual(
				[(row.item_code, row.stock_qty, row.rate, row.amount) for row in bom.items],
				[(material.name, 0.00235, 21, 0.05), (liquid.name, 0.0035, 2000, 7)],
			)
			self.assertEqual(bom.items[0].custom_original_recipe_quantity, 2.35)
			bom.items[0].custom_original_recipe_rate = 10
			with self.assertRaisesRegex(frappe.ValidationError, "factory recipe fields are locked"):
				bom.save()
