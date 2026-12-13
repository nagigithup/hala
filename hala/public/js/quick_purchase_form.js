export const PurchaseEntryForm = (() => {
	"use strict";
	const api = "hala.api.quick_purchase.";
	const call = async (method, args) => (await frappe.call({method: api + method, args})).message;
	const settle = () => new Promise(resolve => setTimeout(() => frappe.after_ajax(resolve), 180));
	const groups = {
		header: ["company", "supplier", "bill_no", "bill_date", "posting_date", "due_date"],
		flags: ["update_stock", "is_paid"], stock: ["set_warehouse"],
		payment: ["mode_of_payment", "cash_bank_account", "paid_amount"],
		items: ["scan_barcode", "items"], tax: ["taxes_and_charges"],
		extra: ["currency", "conversion_rate", "buying_price_list", "apply_discount_on", "additional_discount_percentage", "discount_amount", "remarks"],
		advanced: ["set_posting_time", "posting_time", "credit_to", "project", "cost_center", "supplier_address", "billing_address", "shipping_address", "payment_terms_template", "letter_head", "apply_tds", "tax_withholding_category", "disable_rounded_total", "ignore_pricing_rule", "taxes", "payment_schedule"],
	};
	const labels = {
		company: "الشركة", supplier: "المورد", bill_no: "رقم فاتورة المورد", bill_date: "تاريخ فاتورة المورد",
		posting_date: "تاريخ الترحيل", due_date: "تاريخ الاستحقاق", scan_barcode: "بحث بالباركود",
		update_stock: "تحديث المخزون", is_paid: "مدفوعة", set_warehouse: "المستودع الافتراضي للأصناف المخزنية",
		mode_of_payment: "طريقة الدفع", cash_bank_account: "حساب النقد / البنك", paid_amount: "المبلغ المدفوع",
		taxes_and_charges: "قالب ضرائب ورسوم المشتريات", currency: "العملة", conversion_rate: "سعر التحويل",
		buying_price_list: "قائمة أسعار الشراء", apply_discount_on: "تطبيق الخصم على", discount_amount: "الخصم الإضافي",
		additional_discount_percentage: "نسبة الخصم الإضافي", items: "الأصناف", remarks: "البيان",
		item_code: "رمز الصنف / الاسم", item_name: "اسم الصنف", qty: "الكمية", uom: "الوحدة", rate: "سعر الوحدة",
		amount: "إجمالي السطر", warehouse: "المستودع", stock_qty: "كمية المخزون", stock_uom: "وحدة المخزون",
		discount_percentage: "نسبة الخصم", item_tax_template: "قالب ضريبة الصنف",
	};
	const escape = value => frappe.utils.escape_html(String(value ?? ""));

	class NativePurchasePane {
		constructor(frm, on_saved) {
			this.frm = frm;
			this.on_saved = on_saved;
			this.desired = new Map(); this.versions = new Map(); this.jobs = new Map(); this.uoms = new Map();
		}
		reset(context) {
			this.context = context;
			this.desired.clear(); this.versions.clear(); this.jobs.clear(); this.uoms.clear();
			this.$shell?.find("[data-advanced-fields]").prop("open", false);
		}
		build() {
			const frm = this.frm;
			this.$shell = $(`<div class="hala-native-purchase-pane" dir="rtl">
				<div class="hala-purchase-heading"><div><h2>فاتورة مشتريات</h2><div data-docname></div></div><div class="hala-purchase-tools">
				<button type="button" class="btn btn-primary" data-save>حفظ كمسودة</button>
				<button type="button" class="btn btn-primary" data-submit>اعتماد الفاتورة</button>
				<button type="button" class="btn btn-default" data-print>طباعة</button>
				<button type="button" class="btn btn-default" data-show-advanced>الإعدادات المتقدمة</button></div></div>
				<div class="hala-purchase-fields" data-header></div>
				<div class="hala-purchase-flags" data-flags></div>
				<div class="hala-purchase-fields" data-stock></div>
				<div class="hala-purchase-fields" data-payment></div>
				<div class="hala-purchase-items" data-items></div>
				<p class="text-muted hala-purchase-help">إجمالي السطر قبل ضرائب ورسوم المستند. تعديل الكمية أو الإجمالي يعيد حساب سعر الوحدة؛ تعديل السعر يعيد حساب الإجمالي. قد تتضمن الأسعار ضريبة حسب القالب.</p>
				<div class="hala-purchase-fields" data-tax></div>
				<div class="hala-purchase-totals" data-totals></div>
				<details class="hala-purchase-extra"><summary>العملة والخصومات وتفاصيل إضافية</summary><div class="hala-purchase-fields" data-extra></div></details>
				<details class="hala-purchase-extra" data-advanced-fields><summary>الإعدادات المتقدمة</summary><div class="hala-purchase-fields" data-advanced></div></details>
				<div class="text-muted" data-notice role="status"></div>
			</div>`).appendTo(frm.$entry);
			for (const [group, fields] of Object.entries(groups)) for (const fieldname of fields) {
				const field = frm.fields_dict[fieldname]; if (!field) continue;
				field.$wrapper.appendTo(this.$shell.find(`[data-${group}]`));
				if (labels[fieldname]) frm.set_df_property(fieldname, "label", labels[fieldname]);
			}
			// Native item link search matches codes and names; native scan_barcode handles barcodes.
			frm.set_query("uom", "items", (_doc, cdt, cdn) => {
				const row = locals[cdt][cdn];
				return {filters: {name: ["in", Object.keys(this.uoms.get(row.item_code)?.uoms || {})]}};
			});
			this.$shell.on("click", "[data-save]", () => this.save(false))
				.on("click", "[data-submit]", () => this.save(true))
				.on("click", "[data-print]", () => this.print())
				.on("click", "[data-show-advanced]", () => {
					const details = this.$shell.find("[data-advanced-fields]")[0];
					details.open = !details.open;
					if (details.open) details.scrollIntoView({block: "nearest"});
				});
			this.bind_input_intent();
		}
		configure_item_fields() {
			const grid = this.frm.fields_dict.items.grid;
			for (const [fieldname, label] of Object.entries(labels)) if (grid.get_docfield(fieldname)) grid.update_docfield_property(fieldname, "label", label);
			for (const fieldname of ["item_name", "uom", "warehouse", "discount_percentage"]) grid.update_docfield_property(fieldname, "in_list_view", 1);
			grid.update_docfield_property("amount", "read_only", 0);
			grid.reset_grid();
		}
		refresh() {
			if (!this.$shell) return;
			const frm = this.frm;
			const editable = frm.doc.docstatus === 0 && !frm.read_only && !frappe.boot.read_only
				&& (frm.is_new() ? this.context.can_create : frm.get_perm(0, "write"));
			frm.set_df_property("paid_amount", "description", "المبلغ المسدد ضمن فاتورة المشتريات.");
			frm.set_df_property("update_stock", "description", "يسجل استلام المخزون عند الاعتماد. إذا وُجد إيصال شراء، استخدم الفاتورة المرتبطة به دون تحديث مخزون جديد.");
			const grid = frm.fields_dict.items.grid;
			grid.wrapper.children(".control-label").first().text("الأصناف");
			grid.wrapper.find(".grid-heading-row .row-index span").text("م");
			for (const [selector, label] of Object.entries({".grid-add-row": "إضافة صف", ".grid-add-multiple-rows": "إضافة أصناف", ".grid-download": "تنزيل", ".grid-upload": "رفع", ".grid-remove-rows": "حذف الصفوف"})) grid.wrapper.find(selector).text(label);
			for (const name of Object.values(groups).flat()) if (labels[name] && frm.fields_dict[name]?.df.label !== labels[name]) frm.set_df_property(name, "label", labels[name]);
			this.$shell.find("[data-docname]").text(`${frm.is_new() ? "فاتورة جديدة" : frm.doc.name}${frm.doc.company ? " · " + frm.doc.company : ""}`);
			// Independent native flags: changing either one never sets the other.
			frm.toggle_display(["update_stock", "is_paid"], true);
			const linked_receipt = (frm.doc.items || []).some(row => row.purchase_receipt || row.pr_detail);
			frm.toggle_enable("update_stock", !linked_receipt);
			if (linked_receipt) frm.set_df_property("update_stock", "description", "الفاتورة مرتبطة بإيصال شراء؛ المخزون مسجل بإيصال الشراء.");
			frm.toggle_display("set_warehouse", !!Number(frm.doc.update_stock));
			for (const field of ["mode_of_payment", "cash_bank_account", "paid_amount"]) frm.toggle_display(field, !!Number(frm.doc.is_paid));
			for (const field of ["mode_of_payment", "cash_bank_account"]) frm.set_df_property(field, "reqd", !!Number(frm.doc.is_paid));
			this.warehouse_requirement();
			frm.fields_dict.items.grid.set_column_disp("warehouse", !!Number(frm.doc.update_stock));
			this.$shell.find("[data-save]").prop("disabled", !editable || this.busy);
			this.$shell.find("[data-submit]").prop("disabled", !editable || this.busy || (!this.context.workflow && !frm.get_perm(0, "submit")));
			this.$shell.find("[data-submit]").text(this.context.workflow ? "الموافقات" : "اعتماد الفاتورة");
			this.$shell.find("[data-print]").prop("disabled", frm.doc.docstatus !== 1);
			this.render_totals();
		}
		warehouse_requirement() {
			const doc = this.frm.doc;
			const missing = !!Number(doc.update_stock) && (doc.items || []).some(row => row.item_code && this.uoms.get(row.item_code)?.is_stock_item && !row.warehouse);
			// Per-row warehouses remain supported; the header fills missing ones.
			this.frm.set_df_property("set_warehouse", "reqd", missing);
		}
		render_totals() {
			if (!this.$shell) return;
			const doc = this.frm.doc;
			this.$shell.find("[data-totals]").html([
				["الصافي", doc.net_total], ["الضرائب والرسوم", doc.total_taxes_and_charges],
				["الإجمالي", doc.grand_total], ["الإجمالي المقرب", doc.rounded_total], ["المتبقي", doc.outstanding_amount],
			].map(([label, value]) => `<div><span>${label}</span><strong>${escape(format_currency(value || 0, doc.currency))}</strong></div>`).join(""));
			const inclusive = (doc.taxes || []).some(tax => Number(tax.included_in_print_rate));
			this.$shell.find("[data-notice]").text(inclusive ? "القالب يتضمن ضريبة داخل سعر الصنف. المجاميع محسوبة بواسطة ERPNext." : "إجمالي السطر قبل ضرائب ورسوم المستند. المجاميع محسوبة بواسطة ERPNext.");
		}
		async load_uoms(row) {
			if (!row.item_code) return;
			const code = row.item_code;
			const units = await call("get_item_uoms", {item_code: code});
			if (row.item_code === code && row.parent === this.frm.doc.name) {this.uoms.set(code, units); this.warehouse_requirement();}
		}
		bind_input_intent() {
			this.input_listener = event => {
				if (this.frm.doc.docstatus !== 0) return;
				const input = event.target;
				const $row = $(input).closest(".grid-row");
				const name = $row.attr("data-name"), row = locals["Purchase Invoice Item"]?.[name];
				const field = $(input).closest("[data-fieldname]").attr("data-fieldname");
				if (!row || !["qty", "amount", "rate", "uom"].includes(field)) return;
				const current = this.desired.get(name) ?? Number(row.amount || 0);
				const total = field === "amount" ? flt(input.value) : field === "rate" ? flt(flt(input.value) * row.qty, precision("amount", row)) : current;
				this.schedule(row, total, field !== "rate");
			};
			this.$shell[0].addEventListener("change", this.input_listener, true);
		}
		schedule(row, total, derive = true) {
			const name = row.name, version = (this.versions.get(name) || 0) + 1;
			this.versions.set(name, version); this.desired.set(name, total);
			const job = (async () => {
				await settle(); // Native qty/UOM/default/pricing handlers run first.
				if (version !== this.versions.get(name) || row.parent !== this.frm.doc.name || !locals["Purchase Invoice Item"]?.[name]) return;
				if (derive) {
					const result = await call("derive_rate", {qty: row.qty, amount: total, currency: this.frm.doc.currency});
					if (version !== this.versions.get(name)) return;
					await frappe.model.set_value(row.doctype, name, "rate", result.rate);
					await settle();
				}
				if (version === this.versions.get(name)) this.verify_row(row, total);
				this.render_totals();
			})();
			// Retain a failed intent until the user corrects it; saving rechecks it.
			this.jobs.set(name, job); job.catch(() => {});
		}
		verify_row(row, total) {
			if (flt(row.amount, precision("amount", row)) !== flt(total, precision("amount", row))) {
				frappe.throw("تغير إجمالي السطر بعد حسابات ERPNext أو قاعدة تسعير. راجع السعر والخصم؛ لم يتم حفظ الفاتورة.");
			}
		}
		async validate() {
			await Promise.all(this.jobs.values());
			for (const row of this.frm.doc.items || []) if (this.desired.has(row.name)) this.verify_row(row, this.desired.get(row.name));
		}
		async save(submit) {
			if (this.busy) return;
			if (submit && this.context.workflow) {
				if (this.frm.is_new() || this.frm.is_dirty()) return frappe.msgprint("احفظ المسودة أولاً لعرض إجراءات الموافقة.");
				this.frm.page.actions_btn_group.find("button").first().trigger("click");
				return;
			}
			this.busy = true; this.refresh();
			try {
				await this.validate();
				if (!frappe.ui.form.check_mandatory(this.frm)) return;
				if (!submit && !this.frm.is_dirty()) return;
				localStorage.setItem(this.storage_key(), this.frm.doc.custom_hala_purchase_request_id);
				if (submit) {
					const confirmed = await new Promise(resolve => frappe.confirm("اعتماد فاتورة المشتريات؟ سيستخدم ERPNext خياري المخزون والدفع المحددين.", () => resolve(true), () => resolve(false)));
					if (!confirmed) return;
					await this.save_native("Submit");
				} else await this.save_native("Save");
				if (!this.frm.is_new()) localStorage.removeItem(this.storage_key());
				await this.on_saved();
			} finally {this.busy = false; this.refresh();}
		}
		save_native(action) {
			return new Promise((resolve, reject) => {
				this.frm.save(action, response => response?.exc ? reject(new Error("لم يتم حفظ الفاتورة.")) : resolve(),
					null, () => reject(new Error("راجع رسالة التحقق قبل إعادة الحفظ.")));
			});
		}
		storage_key() {return `hala-purchase:${frappe.boot.sitename}:${frappe.session.user}`;}
		async print() {
			const options = await call("get_print_options", {name: this.frm.doc.name});
			await frappe.require(["/assets/hala/js/smart_print.js", "booking_pos_print.bundle.js"]);
			return window.halaNativePurchasePrint(options.name, options.print_format, options);
		}
	}

	function register_purchase_handlers() {
		frappe.ui.form.on("Purchase Invoice", {
			update_stock: frm => {setTimeout(() => frm.hala_native_purchase?.refresh(), 0);},
			is_paid: frm => {setTimeout(() => frm.hala_native_purchase?.refresh(), 0);},
			validate: frm => frm.hala_native_purchase?.validate(),
			before_save(frm) {
				const state = frm.hala_native_purchase;
				if (state) frm.doc.hala_expected_item_amounts = frm.doc.items.map(row => state.desired.get(row.name) ?? Number(row.amount || 0));
			},
			after_workflow_action: frm => frm.hala_native_purchase?.on_saved(),
		});
		const deferred_totals = frm => {setTimeout(async () => {await settle(); frm.hala_native_purchase?.render_totals();}, 0);};
		frappe.ui.form.on("Purchase Invoice", Object.fromEntries(["taxes_and_charges", "currency", "conversion_rate", "paid_amount", "discount_amount", "additional_discount_percentage", "apply_discount_on"].map(field => [field, deferred_totals])));
		frappe.ui.form.on("Purchase Invoice Item", {
			item_code(frm, cdt, cdn) {
				const state = frm.hala_native_purchase; if (!state) return;
				const row = locals[cdt][cdn], code = row.item_code;
				const version = (state.versions.get(cdn) || 0) + 1;
				state.versions.set(cdn, version); state.desired.delete(cdn);
				setTimeout(async () => {
					await settle();
					if (row.item_code) await state.load_uoms(row);
					if (row.item_code === code && state.versions.get(cdn) === version) state.desired.set(cdn, Number(row.amount || 0));
				}, 0);
			},
			warehouse(frm) {frm.hala_native_purchase?.warehouse_requirement();},
			items_remove(frm, cdt, cdn) {const state = frm.hala_native_purchase; if (state) {state.jobs.delete(cdn); state.desired.delete(cdn); state.versions.set(cdn, -1);}},
		});
	}

	class PurchaseScriptManager extends frappe.ui.form.ScriptManager {
		setup() {
			// Loading invoice scripts here must not register their events a second time on Desk's standard form.
			const desk_handlers = frappe.ui.form.handlers;
			this.handlers = {"*": desk_handlers["*"]};
			frappe.ui.form.handlers = this.handlers;
			try {
				register_purchase_handlers();
				super.setup();
			} finally {
				frappe.ui.form.handlers = desk_handlers;
			}
		}

		get_handlers(event, doctype) {
			const handlers = super.get_handlers(event, doctype);
			handlers.new_style = [...(this.handlers[doctype]?.[event] || []), ...(this.handlers["*"]?.[event] || [])];
			return handlers;
		}
	}

	return class PurchaseEntryForm extends frappe.ui.form.Form {
		constructor(wrapper, $entry, on_saved) {
			// The page owns the route when ERPNext assigns the saved invoice name.
			super("Purchase Invoice", wrapper, false);
			this.$entry = $entry;
			this.hala_native_purchase = new NativePurchasePane(this, on_saved);
			$(wrapper).on("hide.hala_purchase", () => {
				removeEventListener("beforeunload", this.beforeUnloadListener, {capture: true});
			});
		}

		async open(doc, context, can_write) {
			const pane = this.hala_native_purchase;
			pane.reset(context);
			if (doc.__islocal) {
				Object.assign(doc, {update_stock: 0, is_paid: 0, paid_amount: 0});
				doc.company ||= context.company;
			}
			if ((doc.__islocal || can_write) && !doc.custom_hala_quick_purchase) {
				doc.custom_hala_quick_purchase = 1;
				doc.custom_hala_purchase_request_id ||= crypto.randomUUID();
				doc.__unsaved = 1;
			}
			this.refresh(doc.name);
			await this.rendered;
			await Promise.all((this.doc.items || []).filter(row => row.item_code).map(row => pane.load_uoms(row)));
			pane.refresh();
			this.$entry[0].scrollIntoView({block: "nearest"});
		}

		setup() {
			this.wrapper = this.parent;
			this.$wrapper = $(this.wrapper);
			this.page = this.wrapper.page;
			this.body = this.$entry;
			this.state_fieldname = frappe.workflow.get_state_fieldname(this.doctype);
			// Build the controls used by ERPNext scripts without the standard form's sections or tabs.
			const structural_fields = ["Tab Break", "Section Break", "Column Break", "Page Break", "Fold"];
			const fields = this.meta.fields.filter(df => !structural_fields.includes(df.fieldtype));
			const $backing_controls = $("<div hidden></div>").appendTo(this.$entry);
			this.layout = new frappe.ui.form.Layout({parent: $backing_controls, doctype: this.doctype, frm: this, fields});
			this.layout.make();
			this.fields_dict = this.layout.fields_dict;
			this.fields = this.layout.fields_list;
			this.dashboard = new frappe.ui.form.Dashboard($("<div hidden></div>").appendTo(this.$entry), this);
			// Save and workflow actions are presented by the purchase page.
			this.toolbar = {set_primary_action() {}};
			this.script_manager = new PurchaseScriptManager({frm: this});
			this.script_manager.setup();
			this.watch_model_updates();
			this.states = new frappe.ui.form.States({frm: this});
			$(document).on("rename.hala_purchase", (_event, doctype, old_name, name) => {
				if (doctype === this.doctype) this.rename_notify(doctype, old_name, name);
			});
			this.hala_native_purchase.build();
			this.layout.message.prependTo(this.$entry);
			this.setup_done = true;
		}

		set_currency_labels(fields, currency, parentfield) {
			// ERPNext labels standard section headings as well as currency controls.
			const controls = parentfield ? fields : fields.filter(fieldname => this.fields_dict[fieldname]);
			super.set_currency_labels(controls, currency, parentfield);
		}

		trigger_onload() {
			this.rendered = this.render_purchase();
		}

		async render_purchase() {
			const first_load = !this.opendocs[this.docname];
			this.layout.doc = this.doc;
			this.layout.attach_doc_and_docfields();
			this.layout.show_message();
			this.clear_custom_buttons();
			this.dashboard.refresh();
			if (first_load) {
				this.cscript.is_onload = true;
				await this.script_manager.trigger("before_load");
				await this.script_manager.trigger("onload");
				this.opendocs[this.docname] = true;
				this.hala_native_purchase.configure_item_fields();
			}
			this.refresh_fields();
			await this.script_manager.trigger("refresh");
			if (first_load) {
				await this.script_manager.trigger("onload_post_render");
				frappe.after_ajax(() => this.trigger_link_fields());
			}
			this.cscript.is_onload = false;
			this.hala_native_purchase.refresh();
			this.$wrapper.trigger("render_complete");
		}
	};
})();
