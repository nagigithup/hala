"""Print-only payment totals, using rolled-back native accounting on the isolated site."""

import json
from pathlib import Path
import unittest
from unittest.mock import patch

import frappe
from frappe.utils import flt

from hala.print_helpers import get_sales_invoice_paid_on_invoice
from hala.tests import test_disbursement as fixture


class TestSalesA4PaidOnInvoice(unittest.TestCase):
	@classmethod
	def setUpClass(cls):
		fixture.TestDisbursement.setUpClass()

	def setUp(self):
		self.base = fixture.TestDisbursement()
		self.base.setUp()

	def tearDown(self):
		self.base.tearDown()

	def invoice(self, pos_paid=None, tendered=None):
		doc = self.base.invoice("Sales Invoice")
		if pos_paid is not None:
			from pos_next.api.invoices import _cap_pos_payment_amounts_to_invoice_due

			doc.is_pos = 1
			doc.pos_profile = "HDT Profile"
			doc.set("payments", [dict(mode_of_payment="HDT Cash", amount=pos_paid)])
			_cap_pos_payment_amounts_to_invoice_due(doc)
			doc.save()
		if tendered is not None:
			doc.custom_tendered_amount = tendered
		doc.submit()
		return doc

	def payment(self, invoice, paid, allocated, submit=True):
		from erpnext.accounts.doctype.payment_entry.payment_entry import get_payment_entry

		pe = get_payment_entry("Sales Invoice", invoice.name, bank_account=self.base.cash)
		pe.mode_of_payment = "HDT Cash"
		pe.paid_amount = paid
		pe.received_amount = paid
		pe.references[0].allocated_amount = allocated
		pe.insert()
		if submit:
			pe.submit()
		return pe

	def test_unpaid_and_draft_invoices_have_no_actual_payment(self):
		draft = self.base.invoice("Sales Invoice")
		self.assertEqual(get_sales_invoice_paid_on_invoice(draft), 0)
		draft.submit()
		self.assertEqual(get_sales_invoice_paid_on_invoice(draft), 0)

	def test_pos_tender_and_change_are_not_the_invoice_payment(self):
		doc = self.invoice(pos_paid=150, tendered=150)
		self.assertEqual(doc.paid_amount, 100)
		self.assertEqual(doc.custom_tendered_amount, 150)
		self.assertEqual(get_sales_invoice_paid_on_invoice(doc), 100)

	def test_partial_pos_and_later_payment_are_each_counted_once(self):
		doc = self.invoice(pos_paid=40)
		pe = self.payment(doc, paid=80, allocated=35)
		self.assertEqual(pe.unallocated_amount, 45)
		self.assertEqual(get_sales_invoice_paid_on_invoice(doc), 75)
		self.assertEqual(frappe.db.get_value("Sales Invoice", doc.name, "paid_amount"), 40)

	def test_only_the_allocation_is_counted_not_the_total_received(self):
		doc = self.invoice()
		pe = self.payment(doc, paid=200, allocated=60)
		self.assertEqual(pe.unallocated_amount, 140)
		self.assertEqual(get_sales_invoice_paid_on_invoice(doc), 60)

	def test_unallocated_draft_and_cancelled_payments_are_excluded(self):
		doc = self.invoice()
		self.payment(doc, paid=100, allocated=0)
		self.payment(doc, paid=20, allocated=20, submit=False)
		self.assertEqual(get_sales_invoice_paid_on_invoice(doc), 0)
		pe = self.payment(doc, paid=30, allocated=30)
		self.assertEqual(get_sales_invoice_paid_on_invoice(doc), 30)
		pe.cancel()
		self.assertEqual(get_sales_invoice_paid_on_invoice(doc), 0)

	def test_payment_split_across_invoices_counts_only_each_share(self):
		first, second = self.invoice(), self.invoice()
		pe = self.payment(first, paid=70, allocated=30, submit=False)
		pe.append(
			"references",
			dict(
				reference_doctype="Sales Invoice",
				reference_name=second.name,
				total_amount=100,
				outstanding_amount=100,
				allocated_amount=40,
				exchange_rate=1,
			),
		)
		pe.save()
		pe.submit()
		self.assertEqual(get_sales_invoice_paid_on_invoice(first), 30)
		self.assertEqual(get_sales_invoice_paid_on_invoice(second), 40)

	def test_cancelled_invoice_does_not_retain_a_pos_payment(self):
		doc = self.invoice(pos_paid=100)
		doc.cancel()
		self.assertEqual(get_sales_invoice_paid_on_invoice(doc), 0)

	def test_writeoff_is_not_misreported_as_a_payment(self):
		doc = self.invoice(pos_paid=40)
		journal = frappe.get_doc(
			dict(
				doctype="Journal Entry",
				voucher_type="Write Off Entry",
				company=doc.company,
				posting_date=doc.posting_date,
				accounts=[
					dict(
						account=self.base.expense,
						debit_in_account_currency=60,
						cost_center=self.base.cost_center,
					),
					dict(
						account=self.base.receivable,
						party_type="Customer",
						party=doc.customer,
						credit_in_account_currency=60,
						reference_type="Sales Invoice",
						reference_name=doc.name,
					),
				],
			)
		).insert()
		journal.submit()
		doc.reload()
		self.assertEqual(doc.outstanding_amount, 0)
		self.assertEqual(get_sales_invoice_paid_on_invoice(doc), 40)

	def test_reference_and_ledger_are_not_added_twice_after_advance_allocation(self):
		from erpnext.accounts.utils import reconcile_against_document

		doc = self.invoice()
		pe = self.payment(doc, paid=80, allocated=0)
		self.assertEqual(get_sales_invoice_paid_on_invoice(doc), 0)
		reconcile_against_document(
			[
				frappe._dict(
					voucher_type="Payment Entry",
					voucher_no=pe.name,
					voucher_detail_no=None,
					against_voucher_type="Sales Invoice",
					against_voucher=doc.name,
					account=self.base.receivable,
					party_type="Customer",
					party=doc.customer,
					dr_or_cr="credit_in_account_currency",
					unreconciled_amount=80,
					unadjusted_amount=80,
					allocated_amount=45,
					exchange_rate=1,
					grand_total=100,
					outstanding_amount=100,
					difference_amount=0,
					difference_account=None,
					difference_posting_date=None,
					cost_center=self.base.cost_center,
				)
			]
		)
		pe.reload()
		self.assertEqual(sum(flt(row.allocated_amount) for row in pe.references), 45)
		self.assertEqual(get_sales_invoice_paid_on_invoice(doc), 45)

	def test_payment_in_another_currency_uses_invoice_currency_allocation(self):
		from erpnext.accounts.doctype.payment_entry.payment_entry import get_payment_entry

		account = frappe.get_doc(
			dict(
				doctype="Account",
				account_name="HDT Print USD Debtors",
				company=self.base.company.name,
				parent_account=frappe.db.get_value("Account", self.base.receivable, "parent_account"),
				account_type="Receivable",
				account_currency="USD",
			)
		).insert()
		customer = frappe.get_doc(
			dict(
				doctype="Customer",
				customer_name="HDT Print USD Customer",
				customer_type="Individual",
				customer_group="HDT Customers",
				territory="HDT Territory",
				default_currency="USD",
				accounts=[dict(company=self.base.company.name, account=account.name)],
			)
		).insert()
		doc = self.base.invoice("Sales Invoice")
		doc.customer = customer.name
		doc.debit_to = account.name
		doc.currency = "USD"
		doc.conversion_rate = 3.75
		doc.save()
		doc.submit()
		self.assertEqual(doc.party_account_currency, "USD")
		pe = get_payment_entry("Sales Invoice", doc.name, bank_account=self.base.cash)
		pe.paid_amount = 40
		pe.received_amount = 150
		pe.references[0].allocated_amount = 40
		pe.mode_of_payment = "HDT Cash"
		pe.insert()
		pe.submit()
		self.assertEqual(pe.paid_from_account_currency, "USD")
		self.assertEqual(pe.paid_to_account_currency, "SAR")
		self.assertEqual(get_sales_invoice_paid_on_invoice(doc), 40)

	def test_configured_multi_currency_single_party_account(self):
		frappe.db.set_single_value(
			"Accounts Settings", "allow_multi_currency_invoices_against_single_party_account", 1
		)
		doc = self.base.invoice("Sales Invoice")
		doc.currency = "USD"
		doc.conversion_rate = 3.75
		doc.save()
		doc.submit()
		self.assertEqual(doc.party_account_currency, "SAR")
		self.payment(doc, paid=225, allocated=150)
		self.assertEqual(get_sales_invoice_paid_on_invoice(doc), 40)

	def test_pos_next_allocated_customer_credit_and_its_cancellation(self):
		from erpnext.accounts.doctype.sales_invoice.sales_invoice import make_sales_return
		from pos_next.api.credit_sales import redeem_customer_credit

		original = self.invoice(pos_paid=100)
		credit_note = make_sales_return(original.name)
		credit_note.is_pos = 0
		credit_note.set("payments", [])
		credit_note.update_outstanding_for_self = 1
		credit_note.insert()
		credit_note.submit()
		doc = self.invoice(pos_paid=40)
		names = redeem_customer_credit(
			doc.name,
			[
				dict(
					type="Invoice",
					credit_origin=credit_note.name,
					credit_to_redeem=35,
				)
			],
		)
		self.assertEqual(get_sales_invoice_paid_on_invoice(doc), 75)
		frappe.get_doc("Journal Entry", names[0]).cancel()
		self.assertEqual(get_sales_invoice_paid_on_invoice(doc), 40)

	def test_legacy_gross_pos_tender_deducts_native_change_once(self):
		invoice = frappe._dict(
			docstatus=1,
			is_pos=1,
			paid_amount=150,
			grand_total=100,
			change_amount=50,
			currency="SAR",
			party_account_currency="SAR",
			conversion_rate=1,
			company="Company",
			customer="Customer",
			debit_to="Debtors",
		)
		with (
			patch("hala.print_helpers.frappe.db.get_value", return_value=invoice),
			patch("hala.print_helpers.frappe.db.sql", return_value=[(0,)]),
		):
			self.assertEqual(
				get_sales_invoice_paid_on_invoice(
					frappe._dict(
						doctype="Sales Invoice",
						name="Legacy POS Invoice",
					)
				),
				100,
			)

	def test_a4_renders_one_paid_row_and_keeps_change_formula(self):
		from bs4 import BeautifulSoup

		formats = json.loads((Path(__file__).parents[1] / "fixtures/print_format.json").read_text())
		template = next(row["html"] for row in formats if row["name"] == "فاتورة مبيعات A4")
		frappe.db.set_value("Print Format", "فاتورة مبيعات A4", "html", template)
		frappe.clear_document_cache("Print Format", "فاتورة مبيعات A4")
		for pos_paid, tendered, paid, change in [(150, 150, 100, 50), (None, None, 60, None)]:
			with self.subTest(pos_paid=pos_paid):
				doc = self.invoice(pos_paid=pos_paid, tendered=tendered)
				if pos_paid is None:
					self.payment(doc, paid=200, allocated=60)
				counts = {
					dt: frappe.db.count(dt)
					for dt in (
						"Sales Invoice",
						"Payment Entry",
						"Journal Entry",
						"GL Entry",
						"Payment Ledger Entry",
					)
				}
				with patch.dict(
					frappe.get_jenv().globals,
					{
						"get_zatca_phase_1_qr_for_invoice": lambda _: "",
					},
				):
					rendered = frappe.get_print(
						"Sales Invoice", doc.name, print_format="فاتورة مبيعات A4", doc=doc, no_letterhead=1
					)
				soup = BeautifulSoup(rendered, "html.parser")
				labels = soup.find_all("td", string="المدفوع على الفاتورة / Paid on Invoice")
				self.assertEqual(len(labels), 1)
				self.assertNotIn("المبلغ المستلم من العميل", rendered)
				self.assertIn(f"{paid:.2f}", labels[0].find_next_sibling("td").get_text())
				change_label = soup.find("td", string="الباقي المرجع للعميل")
				if change is None:
					self.assertIsNone(change_label)
				else:
					self.assertIn(f"{change:.2f}", change_label.find_next_sibling("td").get_text())
				self.assertEqual(counts, {dt: frappe.db.count(dt) for dt in counts})
