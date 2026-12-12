"""仓库打包「原箱」带入领星外箱规格（中台 2026-12-12）：只读产品资料，同 SKU 唯一时才给。"""

from decimal import Decimal
from types import SimpleNamespace

from app.modules.pmc_domestic.warehouse_schemas import CartonSpec, WarehouseOrderRead
from app.modules.pmc_domestic.warehouse_service import carton_spec


def product(**values):
    base = {
        "box_length_cm": None,
        "box_width_cm": None,
        "box_height_cm": None,
        "box_pcs": None,
        "box_weight_kg": None,
    }
    return SimpleNamespace(**{**base, **values})


def test_one_product_row_gives_its_carton_spec():
    spec = carton_spec(
        [
            product(
                box_length_cm=Decimal("51.0000"),
                box_width_cm=Decimal("36.0000"),
                box_height_cm=Decimal("35.0000"),
                box_pcs=50,
                box_weight_kg=Decimal("11.9000"),
            )
        ]
    )
    assert spec == CartonSpec(
        length_cm=Decimal("51"),
        width_cm=Decimal("36"),
        height_cm=Decimal("35"),
        units_per_box=50,
        gross_weight_kg=Decimal("11.9"),
    )


def test_partial_spec_is_still_given():
    spec = carton_spec([product(box_pcs=40)])
    assert spec is not None and spec.units_per_box == 40 and spec.length_cm is None


def test_zero_means_not_filled_in_lingxing():
    """#434 审核 P2-1：领星没填时常是 0，当作没有，不带入表单。"""
    spec = carton_spec(
        [
            product(
                box_length_cm=Decimal("0.0000"),
                box_width_cm=Decimal("36"),
                box_height_cm=Decimal("0"),
                box_pcs=0,
                box_weight_kg=Decimal("0.00"),
            )
        ]
    )
    assert spec == CartonSpec(width_cm=Decimal("36"))
    zeros = product(
        box_length_cm=Decimal("0"),
        box_width_cm=Decimal("0"),
        box_height_cm=Decimal("0"),
        box_pcs=0,
        box_weight_kg=Decimal("0"),
    )
    assert carton_spec([zeros]) is None


def test_no_values_missing_or_ambiguous_product_gives_nothing():
    assert carton_spec([]) is None
    assert carton_spec([product()]) is None
    assert carton_spec([product(box_pcs=1), product(box_pcs=2)]) is None


def test_the_list_row_carries_the_optional_field():
    assert "lingxing_carton" in WarehouseOrderRead.model_fields
    assert WarehouseOrderRead.model_fields["lingxing_carton"].default is None
