import json

import frappe
from frappe.desk.doctype.custom_workspace.custom_workspace import (
	apply_customization,
	get_customization,
	upsert_content_customization,
)

WORKSPACE = "POSNext"
PURCHASE_PAGE = "hala-quick-purchase"
PURCHASE_LABEL = "Customized Purchase Invoice"


def ensure_purchase_shortcut():
	if not frappe.db.exists("Workspace", WORKSPACE):
		return

	workspace = frappe.get_doc("Workspace", WORKSPACE)
	customization = get_customization(WORKSPACE)
	if customization:
		apply_customization(workspace, customization)
	blocks = json.loads(workspace.content or "[]")
	shortcut_blocks = {
		block["data"]["shortcut_name"]: index
		for index, block in enumerate(blocks)
		if block["type"] == "shortcut" and block["data"].get("shortcut_name")
	}
	if PURCHASE_LABEL in shortcut_blocks:
		return

	sales_position = next(
		(
			shortcut_blocks[row.label]
			for row in workspace.shortcuts
			if row.type == "DocType" and row.link_to == "Sales Invoice" and row.label in shortcut_blocks
		),
		shortcut_blocks.get("Start POS", 0),
	)
	blocks.insert(
		sales_position + 1,
		{"id": PURCHASE_PAGE, "type": "shortcut", "data": {"col": 3, "shortcut_name": PURCHASE_LABEL}},
	)
	upsert_content_customization(
		WORKSPACE,
		blocks,
		{"shortcut": [{"label": PURCHASE_LABEL, "type": "Page", "link_to": PURCHASE_PAGE, "color": "Grey"}]},
	)
