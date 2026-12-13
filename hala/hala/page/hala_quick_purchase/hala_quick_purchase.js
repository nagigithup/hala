frappe.pages["hala-quick-purchase"].on_page_load = function (wrapper) {
	frappe.ui.make_app_page({
		parent: wrapper,
		title: __("Customized Purchase Invoice"),
		single_column: true,
	}).set_secondary_action(__("POSNext"), () => frappe.set_route("posnext"));
};

frappe.pages["hala-quick-purchase"].on_page_show = async function (wrapper) {
	await frappe.require(["quick_purchase.bundle.js", "quick_purchase.bundle.css"]);
	if (frappe.container.page !== wrapper) return;
	wrapper.hala_quick_purchase ||= new window.HalaQuickPurchase(wrapper);
	return wrapper.hala_quick_purchase.show();
};
