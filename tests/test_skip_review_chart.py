from scripts import skip_review_chart as ui


def test_diagram():
    text = ui.render()
    assert (
        ui.TAG not in text
        and text.count("</script>") == 1
        and "default-src 'none'" in text
    )
    assert text == ui.DOC.read_text(encoding="utf8")
    doc = ui.frames()
    assert len(doc["cases"]) == 19
    assert doc["cases"]["318-H01"]["arm"] is None
    assert doc["cases"]["313-FL08"]["take"][0] is False
    assert doc["cases"]["318-H02"]["send"]["C"] is False
    assert doc["cases"]["318-H03"]["send"]["C"] is True
