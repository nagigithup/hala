import json
from unittest import TestCase
from unittest.mock import patch

import frappe

from hala.cloud_consolidation import _repost_evidence


class TestConsolidationReposts(TestCase):
	def setUp(self):
		self.skipped = frappe._dict(
			name="skipped",
			status="Skipped",
			docstatus=1,
			based_on="Item and Warehouse",
			item_code="secondary",
			warehouse="stores",
			posting_date="2026-12-08",
			posting_time="12:00:00",
		)
		self.entry = {
			"repost_item_valuation": "skipped",
			"item_code": "secondary",
			"warehouse": "stores",
			"posting_datetime": "2026-12-08 12:00:00",
		}
		self.batch = frappe._dict(
			name="batch", status="Completed", docstatus=1, based_on="Item and Warehouse", item_code="other"
		)

	def evidence(self):
		self.batch.items_to_be_repost = json.dumps([self.entry])
		with patch("hala.cloud_consolidation.frappe.get_all", return_value=[self.skipped, self.batch]):
			return _repost_evidence()

	def test_only_an_exact_completed_repost_confirms_skipped_work(self):
		completed, pending, unscoped = self.evidence()
		self.assertEqual([record["name"] for record in completed["skipped"]], ["batch"])
		self.assertFalse(pending)
		self.assertFalse(unscoped)

		for field, value in {
			"repost_item_valuation": "different-job",
			"item_code": "different-item",
			"warehouse": "different-warehouse",
			"posting_datetime": "2026-12-08 12:00:01",
		}.items():
			with self.subTest(field=field), patch.dict(self.entry, {field: value}):
				self.assertFalse(self.evidence()[0])

	def test_unfinished_batch_includes_secondary_in_its_scope(self):
		for status in ("Pending", "Queued", "Failed", "In Progress"):
			with self.subTest(status=status):
				self.batch.status = status
				completed, pending, unscoped = self.evidence()
				self.assertFalse(completed)
				self.assertEqual(pending["secondary"][0]["name"], "batch")
				self.assertFalse(unscoped)
