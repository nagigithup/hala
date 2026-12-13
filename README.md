# Hala

Hala is a responsive bilingual portal for day-to-day ERPNext work. It uses the
standard ERPNext documents, permissions, controllers, workflows, stock ledger,
and general ledger. It does not define replacement business documents.

After installation, open `/hala`. Users need the **Hala Portal User** role plus
the normal ERPNext roles and user permissions required for the records they use.
System Managers can always open the portal.

### HALA material codes and BOM imports

Use **Legacy Material Code** on Item to record the source identifier. Keep
kilograms, grams, and other verified units in the same Item's UOM table. A
System Manager can enter a **HALA Verified Material Variant** key on a genuinely
separate product that shares the legacy identifier. A key belongs to the
product, so all of its units share that key. Existing unresolved duplicates can
still be maintained. HALA blocks new conflicting Items and reactivations.

For new BOM recipes, send `item_legacy_code` on the BOM and `legacy_code` on
each material row, with `quantity` or `qty` and the recipe `uom`. Use the
**HALA Legacy Material Code** fields for ERPNext Data Import. If several verified
products share the code, specify the selected `item` or `item_code`, an exact
`item_name`, or the `verified_variant` in the HALA recipe payload. UOMs never
select a product.

POST the recipe to `hala.api.bom_import.preview_legacy_bom` to resolve it
without saving. Create the draft through `hala.api.portal.save_document` with
`doctype` set to `BOM`. The server rechecks pinned Items from native Data Import
and approved recipe drafts. Older recipe clients must use the HALA preview
when more than one active product shares a legacy code. The importer preserves
configured recipe UOMs and applies their factors. For a known KG/Gram or
Litre/Millilitre pair, it can express an unconfigured alternate in the selected
Item's stock UOM and convert a supplied unit rate. The import rejects missing
product identity, invalid conversions, and quantities that would round at the
current BOM precision.

Run the site's normal HALA migration to install the Item and BOM fields.

Use `hala.api.factory_bom.preview_factory_bom` for original factory recipes.
Review its approved quantities, Item identities and costs before calling
`hala.api.factory_bom.create_factory_bom`. This creates an inactive draft
with the original price snapshot and stock-unit quantities. Follow the
[deployment and consolidation procedure](docs/hala-consolidation-deployment.md)
for workbook extraction, stock quantity precision, retirement and staging.
