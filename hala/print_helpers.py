"""Read-only values used by Hala's invoice print formats."""

import frappe
from frappe.utils import cint, flt
from pos_next.api.credit_sales import get_credit_redeem_remark


def get_sales_invoice_paid_on_invoice(doc):
	"""Return posted POS payments and native allocations, in invoice currency.

	The print route already checks access to the invoice. This is a Jinja helper,
	not an RPC endpoint, and never saves or reconciles accounting documents.
	"""
	if doc.get("doctype") != "Sales Invoice" or not doc.get("name"):
		return 0.0

	invoice = frappe.db.get_value(
		"Sales Invoice",
		doc.name,
		[
			"docstatus",
			"is_pos",
			"company",
			"customer",
			"debit_to",
			"currency",
			"party_account_currency",
			"conversion_rate",
			"grand_total",
			"paid_amount",
			"change_amount",
		],
		as_dict=True,
	)
	if not invoice or cint(invoice.docstatus) != 1:
		return 0.0

	pos_paid = flt(invoice.paid_amount) if cint(invoice.is_pos) else 0.0
	# POS Next already caps payment rows to the amount applied, keeping change
	# separately. Older POS invoices can retain gross tender in paid_amount.
	if abs(pos_paid) > abs(flt(invoice.grand_total)) + 0.00001:
		pos_paid -= flt(invoice.change_amount)

	allocated = frappe.db.sql(
		"""
		SELECT COALESCE(-SUM(ple.amount_in_account_currency), 0)
		FROM `tabPayment Ledger Entry` ple
		LEFT JOIN `tabPayment Entry` pe
		  ON ple.voucher_type = 'Payment Entry' AND pe.name = ple.voucher_no
		LEFT JOIN `tabJournal Entry` je
		  ON ple.voucher_type = 'Journal Entry' AND je.name = ple.voucher_no
		WHERE ple.against_voucher_type = 'Sales Invoice'
		  AND ple.against_voucher_no = %(invoice)s
		  AND ple.delinked = 0
		  AND ple.account_type = 'Receivable'
		  AND ple.account = %(account)s
		  AND ple.company = %(company)s
		  AND ple.party_type = 'Customer' AND ple.party = %(customer)s
		  AND (
		    (pe.docstatus = 1 AND pe.company = %(company)s
		      AND pe.party_type = 'Customer' AND pe.party = %(customer)s)
		    OR (je.docstatus = 1 AND je.company = %(company)s
		      AND je.user_remark = %(pos_credit_remark)s)
		  )
		""",
		{
			"invoice": doc.name,
			"account": invoice.debit_to,
			"company": invoice.company,
			"customer": invoice.customer,
			"pos_credit_remark": get_credit_redeem_remark(doc.name),
		},
	)[0][0]
	allocated = flt(allocated)
	if invoice.party_account_currency != invoice.currency:
		# The optional multi-currency/single-party-account configuration keeps
		# allocations in company currency; display them in invoice currency.
		allocated /= flt(invoice.conversion_rate) or 1

	# Never also add Payment Entry.paid_amount, child references, POS payment
	# rows or total-minus-outstanding: these would duplicate or include credits.
	return flt(pos_paid + flt(allocated))
