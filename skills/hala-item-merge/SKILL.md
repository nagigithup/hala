---
name: hala-item-merge
description: Audit and consolidate HALA ERPNext Items by Item.custom_oldseries, retire legacy BOM dependencies, or prepare a factory-recipe rebuild and deployment. Use for duplicate consolidation, stock UOM normalization, and verified legacy-to-primary mappings on HALA sites.
---

# HALA item consolidation

Identify the exact ERPNext site and installed versions. Revalidate archived mapping decisions and balances against that site. For read-only requests, return evidence and a plan. For authorized writes, take a restorable backup, preserve the source records needed for recovery, and rehearse the intended changes when stock, accounting, or document dependencies are involved.

- Group nonblank `Item.custom_oldseries` values. Select a primary using submitted Purchase Invoices, Purchase Receipts and other transaction history. Confirm the actual product identity, variant, stock role and units. Allow genuinely distinct materials only under an explicit verified variant key. Flag unresolved groups instead of selecting by UOM or Item code order.
- Record per-company and warehouse quantity, value and ledger provenance, plus operational links, approved POS prices, barcodes and defaults. Before disabling a secondary, check zero balance and value at every warehouse, active recipes and open transactions. A negative balance requires source vouchers and ledger evidence. Inventory transfers, if authorized, use ERPNext Repack per company and warehouse with exact conversion and value reconciliation.
- Preserve the primary Stock UOM. An Item alternate-UOM factor is stock units per alternate unit. Grams to kilogram and millilitres to litre use 0.001. The inverse uses 1000. Test any existing factors and keep package conversions separate from physical mass and volume.
- For a recipe rebuild, run `bench --site <site> execute hala.consolidation.audit_boms` and review direct, dynamic, nested and historical links. Keep historical submitted BOMs and deactivate them with ERPNext. Delete unused BOMs only within authorized scope and through the native cancel/delete workflow as applicable. Verify the affected default BOM links before disabling BOM-only duplicates.
- For a cloud rollout, build the private site manifest only from previously applied mapping CSVs and explicit BOM actions. Use `hala.cloud_consolidation.preview`, review the current blockers, then run `hala.cloud_consolidation.apply` with a fresh approved hash during a backed-up maintenance window. Keep unresolved mappings out of the executable batch. Salt legacy code `30257` and Items `H00908` and `H00909` are held by the tool.
- Write a permanent mapping with legacy code, secondary, primary, original and target UOM, quantity factor and decision evidence. Verify protected histories, Item Prices and posted ledger values after applying the authorized changes.
- For factory imports, review `hala.api.factory_bom.preview_factory_bom` before creating a draft with the approval hash. Trace every snapshot to the original recipe. Keep Factory Recipe Prices as the BOM estimate and preserve ERPNext's standard inventory valuation. Verify sufficient quantity precision through the running stock balance.

Read `docs/hala-consolidation-deployment.md` in the HALA app checkout for staging, standalone `hala_bom_costing` compatibility, dry-run and apply commands, and recovery. The site-wide quantity setting is separate from schema migration. Verify it through ERPNext's running stock balance. The deployment procedure is a plan until the user authorizes action on the named cloud site.
