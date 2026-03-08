from app.routers.docs import _attachment_content_disposition


def test_attachment_content_disposition_supports_unicode_filename() -> None:
    header = _attachment_content_disposition("СПНФ-051559.xlsx")

    # Starlette encodes headers to latin-1: this must not raise.
    header.encode("latin-1")
    assert 'filename="051559.xlsx"' in header
    assert "filename*=UTF-8''" in header
