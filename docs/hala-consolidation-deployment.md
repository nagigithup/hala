# HALA consolidation and factory BOM deployment

This procedure targets `helohala.frappe.cloud` after production approval. The release is on `release/hala-consolidation`. Use current staging and production data for each review. This rollout retires approved BOMs and consolidates approved Item pairs. Factory BOM creation is a separate operation.

## Rehearsal handoff

The 10 December 2026 rehearsal applied 254 secondary-to-primary mappings, seven unused BOM retirements and four explicit alternate UOM actions on a separate restore of the 8 December production snapshot. The batch returned 265 ready actions and zero blockers. A second preview returned zero ready and zero blocked. The live local rehearsal site was reconciled to the same mappings. Its six-decimal setup was verified separately.

Use the reviewed `hala-final-production-manifest-2026-12-10.json` as `approved.json` for the fresh production preview. Confirm the deployed HALA revision includes the completed-repost guard and test that revision on current staging. The base commit `5e0f0e3c8e96486288f98cf534f54ae750791cf6` predates this guard. The local approval hash belongs to the rehearsal site. Review any change to the expected 265 ready actions using the new backup and preview. Keep the 71 open groups, including salt legacy code `30257`, outside this batch. Keep negative stock in a separate accounting workstream with its source ledger and vouchers.

Keep the manifest in private handoff storage. Verify that its SHA-256 is `18949570a5930455409a12b47de47675e08442bc0d022a03002209cac88837a7` before copying it to production. A staging copy with a different site name has a different checksum.

## Stage and verify the release

1. Record the current production deploy and component revisions. In the production site's **Backups** tab take a fresh backup including the database, public files, private files and site configuration. Use the offsite backup's menu → **Restore Backup on Another Site** to restore to a separate v16 staging private bench with the same apps. Pause staging integrations and outbound delivery. [Frappe Cloud staging workflow](https://docs.frappe.io/cloud/keep-your-erpnext-site-up-to-date) · [Site backups](https://docs.frappe.io/cloud/sites/backups)
2. On the staging bench go to **Apps → HALA menu → Change Branch** and select `release/hala-consolidation`. Choose **Update Available → HALA → Next → staging site → Deploy and Update**. Check the finished Deploys and site Updates jobs and compare the HALA commit against the approved hash. Check that the managed update ran migration successfully. If the staging site is being managed over SSH outside the dashboard update, use `bench --site "$SITE" migrate` on the deployed revision. [Branch selection](https://github.com/frappe/hrms/wiki/Changes-to-branching-and-versioning/d6dea674bb40c34bfe09d087eea2023068d66ada) · [Private bench deployment](https://docs.frappe.io/cloud/sites/how-to-update-an-app-site-on-a-private-bench) · [Private bench SSH](https://docs.frappe.io/cloud/benches/ssh)
3. Inventory active BOM Server Scripts and other BOM extensions on staging. Existing `hala_bom_costing` v0.1.0 installations retain costing ownership and their configured methods. HALA owns legacy Item resolution and the approval workflow. The original recipe UOM must have an Item or inherited conversion when the standalone app is installed. The standalone v0.1.0 installer rejects a site that already has another BOM controller hook. To add the standalone app to a fresh stack, install it on the pre-release HALA revision and meet its Expected Wastage preflight before upgrading HALA. Rehearse this sequence on staging first. HALA also supports a site that uses its own Factory Recipe Prices support. Reconcile any site-specific Server Scripts before adopting the release.
4. HALA migration adds the identity and factory snapshot fields and records the installation patch. Apply quantity precision separately. ERPNext uses the site-wide Float Precision for running stock quantity. This setup raises it to six and preserves any higher setting. Review field-level precision overrides on BOM, BOM Item, Stock Entry and Stock Entry Detail. Keep Currency Precision at its existing value. Rehearse a small receipt and issue on staging and verify the ledger movement and the running balance independently. Historical ledger reposts are outside the rollout.

   ```bash
   bench --site "$SITE" list-apps
   bench --site "$SITE" execute hala.setup.enable_factory_quantity_precision
   bench --site "$SITE" execute hala.consolidation.audit_boms
   ```

## Audit and retire legacy BOMs

1. Save the fresh audit and a private export of the original BOM documents, including child tables. The audit includes child BOM links, operation and explosion rows, Item default pointers, direct and dynamic references, and cancelled documents. Inspect Work Orders, Job Cards, Stock Entry, Production Plans, Subcontracting BOMs and any site-specific integrations that hold a BOM code outside Link fields.
2. Classify each BOM by item, company, current status and actual dependency. For a BOM linked to historical manufacturing, keep the submitted document and its references. Uncheck **Is Active** and **Is Default** on the submitted BOM through ERPNext. Resolve active parent BOM and subcontracting dependencies before retiring their child BOMs. A live Work Order, draft Stock Entry or open dependent document needs an operational decision before retirement.
3. For audited unused BOMs, delete drafts through the standard Delete action. Cancel submitted unused BOMs through ERPNext and delete them only if its standard link checks pass. Keep the private export and Frappe Deleted Document record. Apply the dependency order from parent to child and verify that each affected Item default points to a valid active submitted BOM or is empty while rebuilding. Preserve all Stock Ledger, GL and transaction records.
4. Re-audit after retirement. Compare stock bins, ledger values and the affected purchase, sales and manufacturing records against the snapshot taken at the start of the maintenance window. If an assumed unused BOM has a new dependency, hold it for review.

## Consolidate Items on the target site

1. Read the applied mapping and pending decisions as candidates for the fresh site. Match the full Item identity using `Item.custom_oldseries`, names, stock role, approved variants and source evidence. Rank a primary by submitted Purchase Invoices, Purchase Receipts and other transaction history. Several verified products may legitimately share a code. Keep those products distinct and require an explicit verified item or variant selector.
2. For each pending BOM-only secondary after retirement, confirm zero quantity and no residual value in every company and warehouse. Check active BOMs, child recipes, drafts, open orders and reservations, warehouse and sales defaults, barcodes and applicable Item Prices. Compare prices in a common UOM with their date, currency, customer and list restrictions. A training default still counts as a separate decision if its use has not been resolved. Never choose a primary using UOM alone.
3. Add or validate an alternate UOM on the primary. The Item row's factor means stock units per alternate unit. Examples are Gram → Kg **0.001**, Kg → Gram **1000**, Millilitre → Litre **0.001**, and Litre → Millilitre **1000**. Keep the primary Stock UOM, POS barcodes and prices, and address conflicting configured factors explicitly. Pack weights, volumes and density need their own source evidence.
4. Disable verified zero-stock secondaries after blockers are cleared. Record legacy code, secondary, primary, both stock UOMs, the quantity factor, evidence, date and site. Preserve historical item codes. Keep positive or negative stock, open transactions and unresolved pricing outside this BOM-only batch. Look into a negative balance on its own ledger and submit any genuine correction for accounting review.
5. A submitted **Skipped** Item and Warehouse repost is eligible only if a separate submitted **Completed** batch records the same source repost ID, item, warehouse and posting date and time in `items_to_be_repost`. Review that proof in the preview. Pending, Queued, Failed, In Progress or other unresolved jobs affecting either item block the mapping, including work recorded inside the batch or its source voucher. A job with unknown scope blocks the batch. A skipped record without matching completion evidence remains blocked. Preserve the repost records during consolidation.

## Build and dry-run a batch

Select the BOM names from that site's audit. Use a JSON array of actions such as `[{"bom":"BOM-EXAMPLE-001","action":"delete_unused"}]`. Use `deactivate` for a submitted BOM with historical links and no open dependencies. Use separate batches for parents and children when a parent still links to its child. If there are no BOM actions in a batch, omit `--bom-actions`.

Generate the named site manifest from the **applied-only** local mapping CSV exports and the reviewed BOM list. Repeat `--mapping` for each approved export. The generator and execution both exclude salt legacy code `30257` and Items `H00908` and `H00909`. Pending mapping reports are review evidence. Keep the CSVs and generated JSON in private storage.

For approved UOM-only changes on purchased Items, optionally add `--uom-conversions "$WORK/uom-conversions.json"`. Use a JSON array with one entry per alternate, for example `[{"item":"H00632","stock_uom":"مل","uom":"لتر","factor":"1000"}]`. The preview confirms submitted procurement evidence, both current UOMs and existing factors.

```bash
SITE=helohala.frappe.cloud
WORK="sites/$SITE/private/hala-consolidation"
umask 077
mkdir -p "$WORK"
env/bin/python -m hala.consolidation_manifest --site "$SITE" \
  --mapping "$WORK/applied.csv" --bom-actions "$WORK/bom-actions.json" \
  > "$WORK/approved.json"
bench --site "$SITE" execute hala.consolidation.audit_boms > "$WORK/bom-audit.json"
bench --site "$SITE" execute hala.cloud_consolidation.preview \
  --kwargs '{"filename":"approved.json"}' > "$WORK/preview.json"
```

For staging, set `SITE` to the staging site before preparing the manifest. The preview reads the chosen database and returns each candidate's current dependency, stock, history and price evidence. It allocates an approval hash to that exact batch and site. Review all rows and resolve highlighted controller or Server Script conflicts. Put blocked candidates into the manual review list and issue a fresh manifest and preview for the executable batch. Verify `blocked` is zero and approve the exact hash. A staged hash is specific to staging.

## Obtain production preview approval

Before deployment, use production access to record the current app revisions and obtain a full backup. Run the released preview on an isolated restore if the live site is still on an earlier revision. Label those results with the backup timestamp and keep the preview hash tied to the restore. After a separately authorized production deploy and successful migration, place the verified manifest in `sites/helohala.frappe.cloud/private/hala-consolidation/approved.json`. Run the read-only preview before any consolidation or quantity-precision change.

```bash
SITE=helohala.frappe.cloud
WORK="sites/$SITE/private/hala-consolidation"
umask 077
sha256sum "$WORK/approved.json"
bench --site "$SITE" execute hala.cloud_consolidation.preview \
  --kwargs '{"filename":"approved.json"}' > "$WORK/production-preview.json"
```

Send the current production results for approval. Verify each skipped repost against its completed batch and review discrepancies in BOM, stock, pricing and dependency evidence. Wait for approval of a zero-blocker preview before executing consolidation.

## Execute in an approved cloud window

Use the approved production revision. Request a new offsite backup. From the bench SSH session freeze affected operations, drain running stock and manufacturing jobs, pause any external integrations that write directly, and run the following commands. Record the original scheduler and maintenance settings before the change.

```bash
SITE=helohala.frappe.cloud
WORK="sites/$SITE/private/hala-consolidation"
umask 077
mkdir -p "$WORK"
# Copy the reviewed manifest to "$WORK/approved.json" through the approved channel.
bench --site "$SITE" scheduler pause
bench --site "$SITE" set-maintenance-mode on
bench --site "$SITE" backup --with-files --compress --ignore-backup-conf
bench --site "$SITE" execute hala.setup.enable_factory_quantity_precision
bench --site "$SITE" execute hala.cloud_consolidation.preview \
  --kwargs '{"filename":"approved.json"}' > "$WORK/preview.json"
```

Use the database **basename** printed by the backup command, ending in `-database.sql.gz` or `-database-enc.sql.gz`. Verify the matching site configuration and both file archives. After reviewing and approving the fresh production preview, run the following using that backup basename and the hash from the approved preview.

```bash
BACKUP_FILE='<database basename from Bench backup>'
APPROVAL='<approval from the reviewed production preview>'
KWARGS=$(env/bin/python -c 'import json,sys; print(json.dumps(dict(filename="approved.json", approval=sys.argv[1], backup_file=sys.argv[2])))' "$APPROVAL" "$BACKUP_FILE")
bench --site "$SITE" execute hala.cloud_consolidation.apply \
  --kwargs "$KWARGS" > "$WORK/apply-result.json"
bench --site "$SITE" execute hala.cloud_consolidation.preview \
  --kwargs '{"filename":"approved.json"}' > "$WORK/verification.json"
```

The tool checks maintenance mode, the scheduler, the backup set and the current dependency plan. It refuses changed or blocked batches before updating data. Native cancellation, deletion or deactivation and the Item changes run in one transaction and leave before/after receipts in the private directory. Require zero ready and zero blocked in the verification preview. Reconcile disabled Items and retained primary Stock UOMs, active/default BOMs, all Bin quantities, valuation and values, Stock Ledger and GL, purchase and sales history, repost records, prices and barcodes against the pre-apply baseline. Verify POS barcode and price lookups before reopening. Resume the scheduler and clear maintenance mode according to their recorded pre-window state.

## Import the new factory BOMs

Use the original workbooks or their source-verified transcription as the authority for ingredient quantities, rate, extended amount, output and currency. Preserve the original file and sheet or page reference with a hash. Import one recipe at a time.

For `.xlsx` or `.xlsm`, reuse the local `hala-bom/excel_recipe.py` workbook reader with the explicit worksheet and column layout described in its README. Use the **reader**, which performs file extraction only. The older `plan_bom.py` and cloud creation flows can use a stock-UOM or Item-code tiebreaker and are superseded by the HALA server preview for the rebuild. Map a source amount column for every row. Normalize Excel identifiers as text with leading zeros intact. For transcriptions, keep the original row order and send decimal quantities and rates as strings.

From the local `hala-bom` directory, extract the manifest and source fingerprint without connecting to ERPNext.

```bash
python - recipe.xlsx layout.json > factory-recipe-request.json <<'PY'
from pathlib import Path
import json
import sys
from excel_recipe import read_recipe_source

recipe_path, layout_path = map(Path, sys.argv[1:])
recipe, source = read_recipe_source(recipe_path, layout_path)
reference = json.dumps({"file": recipe_path.name, **source}, ensure_ascii=False, sort_keys=True)
print(json.dumps({"recipe": recipe, "reference": reference}, ensure_ascii=False, indent=2))
PY
```

A request JSON file contains `recipe` and `reference`. For example:

```json
{
  "reference": "factory-recipes.xlsx, sheet Bread, rows 8–12, SHA-256 <file hash>",
  "recipe": {
    "company": "Exact ERPNext Company",
    "currency": "SAR",
    "item_legacy_code": "FG-001",
    "quantity": "1",
    "uom": "Kg",
    "items": [
      {"source_row": 8, "legacy_code": "MAT-001", "qty": "2.35", "uom": "Gram", "rate": "0.021", "amount": "0.05"}
    ]
  }
}
```

1. POST the file to `/api/method/hala.api.factory_bom.preview_factory_bom` on the approved site, or pass it as `--kwargs` to `bench --site "$approved_site" execute hala.api.factory_bom.preview_factory_bom`. Obtain the site's review approval for that exact result. Confirm the primary Items, repeated ingredient lines, original source figures, converted stock quantities and Factory Recipe Prices total. When a legacy code represents explicitly verified variants, supply `verified_variant` or the verified `item_code` for the ingredient and `item` for the output. Active unverified duplicates always block.
2. Send the same `recipe` and `reference` with the returned `approval` to `hala.api.factory_bom.create_factory_bom`. It revalidates the resolution, checks the approval hash, and creates an inactive, non-default draft. Repeating the same import returns the same draft. A quantity of 2.35 g becomes 0.00235 kg. A rate of 0.021 SAR/g becomes 21 SAR/kg. The BOM retains 0.05 SAR and the original row snapshot. Flat imports use the verified item as a component. Review phantom and nested recipes explicitly.
3. Read the saved draft back. Compare source rows, converted stock quantities, factory totals and the output quantity against the approved preview. Review the final batch with manufacturing before activating and submitting through ERPNext. Then confirm the correct active/default BOM for the item and company. Quick Manufacturing shows the factory material estimate separately from the ERPNext stock issue estimate. Verify posted values using the standard Manufacture Stock Entry and its stock ledger.

## Rollback

Keep the pre-deploy offsite backup and the separate pre-consolidation Bench backup, the old deploy ID, site configuration and encryption information. Verify a restore on staging. A blocked preview or rolled-back apply leaves data ready for another review. If execution is interrupted, inspect the receipt and rerun preview to determine the committed state.

For a failed release or committed data change before reopening, keep writes paused. Restore the matching app revision and full backup through Frappe Cloud, or use a Bench restore on the approved recovery target. Choose the pre-deploy backup to undo the schema rollout or the pre-consolidation backup to undo only that window's subsequent data changes. Use the matching site configuration and required backup encryption information without exposing credentials. [Frappe Cloud restore workflow](https://docs.frappe.io/cloud/sites/migrate-an-existing-site)

```bash
bench --site "$RECOVERY_SITE" restore "$DATABASE_BACKUP" \
  --with-public-files "$PUBLIC_BACKUP" --with-private-files "$PRIVATE_BACKUP"
```

Check the restored app revisions, affected BOMs and defaults, mapping Items, stock and GL records and POS behavior before resuming integrations. A full backup restore replaces subsequent site writes. Coordinate any rollback after reopening with operations and accounting so those writes can be reconciled.
