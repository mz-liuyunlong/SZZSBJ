"""Pure display-field tests; no upstream requests or DB writes."""

from app.modules.woocommerce_products.description_fields import (
    bullets,
    description_payload,
    product_descriptions,
)


def test_explicit_html_list_and_inline_format():
    assert bullets("<ul><li><b>First</b> item</li><li>Second &amp; third</li></ul>") == [
        "First item",
        "Second & third",
    ]


def test_numbered_and_plain_short_description():
    assert bullets("1. First\n2. Second\n3. Third\n4. Fourth\n5. Fifth") == [
        "First",
        "Second",
        "Third",
        "Fourth",
        "Fifth",
    ]
    assert bullets("<p>One</p><p>Two</p><p>Three</p><p>Four</p><p>Five</p>") == [
        "One",
        "Two",
        "Three",
        "Four",
        "Five",
    ]
    assert bullets("<p>A single prose paragraph.</p>") == []


def test_long_feature_block_stops_before_specs():
    value = (
        "<h2>Key Features</h2><ul>"
        + "".join(f"<li>Feature {i}</li>" for i in range(5))
        + "</ul><h2>Specifications</h2><ul><li>Length</li><li>Weight</li></ul>"
    )
    points, _, long = product_descriptions(None, value)
    assert points == [f"Feature {i}" for i in range(5)]
    assert "Specifications" in long and "Weight" in long


def test_unrelated_long_list_not_five_points():
    value = (
        "<h2>Specifications</h2><ul>" + "".join(f"<li>Spec {i}</li>" for i in range(5)) + "</ul>"
    )
    assert product_descriptions(None, value)[0] == []


def test_complete_long_feature_block_can_fill_partial_short():
    short = "<ul><li>Partial</li></ul>"
    long = "<h2>Features</h2>" + "".join(f"<p>Feature {i}</p>" for i in range(5))
    assert len(product_descriptions(short, long)[0]) == 5


def test_visible_text_and_entities_only():
    result = description_payload(
        "<p>Alpha &amp; Beta</p><script>alert(1)</script>",
        "<style>hidden</style><p>Visible</p><br><p>Next</p>",
    )
    assert result["shortDescription"] == "Alpha & Beta"
    assert result["longDescription"] == "Visible\nNext"
    assert result["descriptionLength"] == 12
    assert result["pointCount"] == 0


def test_empty_html_not_reported_as_content():
    result = description_payload("<p>&nbsp;</p>", "<div><br></div>")
    assert result["descriptionLength"] == 0
    assert result["shortDescription"] == ""
    assert result["pointCount"] == 0


def test_bounded_list_and_full_detail():
    text = "a" * 5000
    result = description_payload(None, text)
    assert result["descriptionTruncated"] is True
    assert len(result["longDescription"]) == 1800
    assert result["descriptionLength"] == 5000
    assert description_payload(None, text, preview=False)["longDescription"] == text
