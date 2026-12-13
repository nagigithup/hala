import { PurchaseEntryForm } from "./quick_purchase_form.js";

(() => {
	"use strict";
	if (window.HalaQuickPurchase) return;
	const api = "hala.api.quick_purchase.";
	const call = async (method, args) => (await frappe.call({method: api + method, args})).message;
	const escape = value => frappe.utils.escape_html(String(value ?? ""));
	window.HalaQuickPurchase = class HalaQuickPurchase {
		constructor(wrapper) {
			this.wrapper = wrapper;
			this.$pane = $(`<div class="hala-purchase-page" dir="rtl">
				<div class="hala-purchase-tools">
					<button type="button" class="btn btn-primary" data-new disabled>فاتورة جديدة</button>
					<button type="button" class="btn btn-default" data-refresh>تحديث القائمة</button>
					<button type="button" class="btn btn-default" data-recover>استعادة آخر طلب حفظ</button>
				</div>
				<div data-purchase-entry></div>
				<section class="hala-purchase-history"><h4>فواتير المشتريات الأخيرة</h4><div data-history></div></section>
			</div>`).appendTo(wrapper.page.main);
			this.$entry = this.$pane.find("[data-purchase-entry]");
			this.$pane.on("click", "[data-new]", () => this.open())
				.on("click", "[data-refresh]", () => this.history())
				.on("click", "[data-invoice]", event => this.open(event.currentTarget.dataset.invoice))
				.on("click", "[data-recover]", () => this.recover())
				.on("click", "[data-prev]", () => {this.start = Math.max(0, (this.start || 0) - 20); this.history();})
				.on("click", "[data-next]", () => {this.start = (this.start || 0) + 20; this.history();});
		}
		async show() {
			this.context = await call("get_context");
			if (frappe.container.page !== this.wrapper) return;
			this.$pane.find("[data-new]").prop("disabled", !this.context.can_create);
			if (this.form) {
				window.cur_frm = this.form;
				this.form.hala_native_purchase.context = this.context;
				this.form.hala_native_purchase.refresh();
			}
			await this.history();
		}
		async open(name) {
			if (this.opening || this.form?.hala_native_purchase.busy || (!name && !this.context?.can_create)) return;
			this.opening = true;
			try {
				await frappe.model.with_doctype("Purchase Invoice");
				const access = name ? await call("get_invoice", {name}) : null;
				const doc = name
					? await frappe.model.with_doc("Purchase Invoice", name, null, () => {})
					: frappe.model.get_new_doc("Purchase Invoice", null, null, true);
				if (frappe.container.page !== this.wrapper) return;
				if (access?.can_write && !doc.custom_hala_quick_purchase && (doc.custom_hala_supplier_payment || doc.is_return)) {
					frappe.throw("هذه الفاتورة تحتاج شاشة ERPNext القياسية. افتحها من قائمة فواتير المشتريات.");
				}
				this.form ||= new PurchaseEntryForm(this.wrapper, this.$entry, async () => {
					this.start = 0;
					await this.history();
				});
				await this.form.open(doc, this.context, access?.can_write);
				return true;
			} finally {
				this.opening = false;
			}
		}
		async recover() {
			const key = `hala-purchase:${frappe.boot.sitename}:${frappe.session.user}`;
			const request_id = localStorage.getItem(key);
			if (!request_id) return frappe.msgprint("لا يوجد طلب حفظ سابق معلق.");
			const saved = await call("find_request", {request_id});
			if (saved) {if (await this.open(saved.name)) localStorage.removeItem(key);}
			else frappe.msgprint("لم يتم العثور على فاتورة محفوظة لهذا الطلب. راجع النموذج وأعد الحفظ بنفس معرف الطلب؛ لا تنشئ دفعة أو استلاماً إضافياً.");
		}
		async history() {
			const request = call("get_history", {start: this.start || 0});
			this.history_request = request;
			const rows = await request;
			if (this.history_request !== request) return;
			this.$pane.find("[data-history]").html(`<div class="hala-purchase-history-table" tabindex="0" role="region" aria-label="فواتير المشتريات الأخيرة"><table class="table table-bordered"><thead><tr><th>الفاتورة</th><th>المورد</th><th>التاريخ</th><th>الإجمالي</th><th>حالة الدفع</th><th>المتبقي</th><th>أنشئت بواسطة</th></tr></thead><tbody>${rows.map(row => `<tr><td><button type="button" class="btn btn-link" data-invoice="${escape(row.name)}">${escape(row.name)}</button></td><td>${escape(row.supplier_name || row.supplier)}</td><td>${escape(row.posting_date)}</td><td>${escape(format_currency(row.grand_total, row.currency))}</td><td>${row.docstatus === 0 ? "مسودة" : row.docstatus === 2 ? "ملغاة" : Number(row.outstanding_amount) === 0 ? "مسددة" : Number(row.paid_amount) > 0 ? "مسددة جزئياً" : "غير مسددة"}</td><td>${escape(format_currency(row.outstanding_amount, row.currency))}</td><td>${escape(row.owner)}</td></tr>`).join("")}</tbody></table></div><div class="hala-purchase-pagination"><button type="button" class="btn btn-default" data-prev>السابق</button><button type="button" class="btn btn-default" data-next ${rows.length < 20 ? "disabled" : ""}>التالي</button></div>`);
		}
	};
})();
