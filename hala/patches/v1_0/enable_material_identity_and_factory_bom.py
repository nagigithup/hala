from hala.setup import ensure_factory_bom_fields, ensure_material_fields


def execute():
	ensure_material_fields()
	ensure_factory_bom_fields()
