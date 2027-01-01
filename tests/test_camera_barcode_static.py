from hashlib import sha256
from pathlib import Path

STATIC = Path(__file__).resolve().parent.parent / "app" / "static"


def test_browser_camera_assets_are_local_pinned_and_licensed():
    asset = STATIC / "vendor" / "zxing-library-0.23.0.min.js"
    assert sha256(asset.read_bytes()).hexdigest() == "3ede94153fb0c5b67a12d7adff6decd827c2b22714fdc6faecf27a8f20937ea6"
    assert "Apache License" in (STATIC / "vendor" / "zxing-library-LICENSE.txt").read_text()
    assert "MIT License" in (STATIC / "vendor" / "ts-custom-error-LICENSE.txt").read_text()
    script = (STATIC / "camera-barcode.js").read_text()
    assert '"/static/vendor/zxing-library-0.23.0.min.js"' in script
    assert "getUserMedia" in script
    assert "facingMode: { ideal: \"environment\" }" in script
    assert "stopTracks" in script
    assert "form.requestSubmit()" in script
    assert "fetch(" not in script
    assert "XMLHttpRequest" not in script


def test_dashboard_primary_scan_and_optional_hardware():
    html = (STATIC / "index.html").read_text()
    assert html.count('id="quick-scan"') == 1
    assert 'id="open-camera-scan"' in html
    assert 'name="barcode"' in html
    assert '<details id="scanner-station" class="station-overview" hidden>' in html
    assert 'autoplay muted playsinline' in html
    assert '<script src="/static/camera-barcode.js"></script>' in html
    script = (STATIC / "app.js").read_text()
    assert "panel.hidden = devices.length === 0" in script
    assert "Reported: " in script
    assert "/scan-preview/" in script
