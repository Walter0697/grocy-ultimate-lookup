import asyncio
from io import BytesIO

import httpx
from fastapi import HTTPException
from starlette.datastructures import Headers, UploadFile

from app.config import settings
from app.main import (
    app,
    create_device_scan,
    dashboard_attach_photo_review,
    dashboard_edit_product,
    dashboard_products,
    dashboard_options,
    delete_scan_event,
    external_attach_scan_event_image,
    external_dashboard_products,
    external_dashboard_request_image_review,
    external_get_scan_event,
    external_list_scan_events,
    list_scan_events,
    list_scanner_devices,
    preview_scan,
    product_edit_history_barcodes,
    product_edit_history_detail,
    product_edit_history,
    seed_grocy_units,
    scanner,
    scanner_heartbeat,
    static_path,
    get_app_version,
    attach_scan_event_image,
    dashboard_request_image_review,
    upload_product_image,
    uploaded_images_path,
    versioned_index_html,
    versioned_logs_html,
)
from app.grocy import GrocyError
from app.models import (
    DashboardProductEditProductSummary,
    DashboardProductEditResult,
    DashboardProductUpdate,
    DeviceHeartbeatRequest,
    DeviceScanRequest,
    ProductEditHistoryBarcodeListResponse,
    ProductEditHistoryBarcodeSummary,
    ProductEditHistoryDetailResponse,
    ProductEditHistoryDiffField,
    ProductEditHistoryEntry,
    ProductEditHistoryListResponse,
    ScanEventListResponse,
    ScanEventRequest,
)


def run(coro):
    return asyncio.run(coro)


def applied_response(request):
    return {
        "event_id": "kitchen-pi-event",
        "status": "applied",
        "barcode": request.barcode,
        "mode": request.mode,
        "quantity": request.quantity,
        "product_name": "Known Product",
        "stock_before": 1,
        "stock_after": 2,
        "needs_review": False,
        "message": "Known Product: stock is now 2",
    }


def test_scanner_scan_endpoint_uses_device_friendly_payload(monkeypatch) -> None:
    async def fake_process_device_scan(request):
        assert request.device_id == "kitchen-pi"
        assert request.barcode == "123456"
        assert request.mode == "add"
        assert request.quantity == 1
        return applied_response(request)

    monkeypatch.setattr(settings, "scanner_device_tokens", "")
    monkeypatch.setattr(scanner, "process_device_scan", fake_process_device_scan)

    response = run(create_device_scan(DeviceScanRequest(device_id="kitchen-pi", barcode="123456")))

    assert response["event_id"] == "kitchen-pi-event"
    assert response["needs_review"] is False


def test_scanner_scan_rejects_missing_token_when_device_auth_is_configured(monkeypatch) -> None:
    monkeypatch.setattr(settings, "scanner_device_tokens", "kitchen-pi:secret-token")

    try:
        run(create_device_scan(DeviceScanRequest(device_id="kitchen-pi", barcode="123456"), x_scanner_token=None))
    except HTTPException as exc:
        assert exc.status_code == 401
    else:
        raise AssertionError("missing scanner token was accepted")


def test_scanner_scan_accepts_matching_device_token(monkeypatch) -> None:
    async def fake_process_device_scan(request):
        return applied_response(request)

    monkeypatch.setattr(settings, "scanner_device_tokens", "kitchen-pi:secret-token")
    monkeypatch.setattr(scanner, "process_device_scan", fake_process_device_scan)

    response = run(
        create_device_scan(
            DeviceScanRequest(device_id="kitchen-pi", barcode="123456"),
            x_scanner_token="secret-token",
        )
    )

    assert response["event_id"] == "kitchen-pi-event"


def test_scanner_heartbeat_records_device_status(monkeypatch) -> None:
    monkeypatch.setattr(settings, "scanner_device_tokens", "kitchen-pi:secret-token")

    response = run(
        scanner_heartbeat(
            DeviceHeartbeatRequest(
                device_id="kitchen-pi",
                mode="add",
                quantity=2,
                location_id=3,
                location_name="Pantry",
                version="pi-script",
            ),
            x_scanner_token="secret-token",
        )
    )

    assert response.device_id == "kitchen-pi"
    assert response.online is True
    assert response.mode == "add"
    assert response.quantity == 2


def test_scanner_devices_lists_last_heartbeat(monkeypatch) -> None:
    monkeypatch.setattr(settings, "scanner_device_tokens", "")

    run(scanner_heartbeat(DeviceHeartbeatRequest(device_id="list-pi", mode="remove", quantity=1)))
    response = run(list_scanner_devices())

    device = next(item for item in response if item.device_id == "list-pi")
    assert device.online is True
    assert device.mode == "remove"


def test_external_endpoint_rejects_missing_api_key_when_configured(monkeypatch) -> None:
    monkeypatch.setattr(settings, "gul_api_key", "gul-secret")

    try:
        run(external_list_scan_events(x_gul_api_key=None))
    except HTTPException as exc:
        assert exc.status_code == 401
    else:
        raise AssertionError("missing GUL API key was accepted")


def test_external_endpoint_rejects_wrong_api_key_when_configured(monkeypatch) -> None:
    monkeypatch.setattr(settings, "gul_api_key", "gul-secret")

    try:
        run(external_dashboard_products(x_gul_api_key="wrong-key"))
    except HTTPException as exc:
        assert exc.status_code == 403
    else:
        raise AssertionError("wrong GUL API key was accepted")


def test_external_dashboard_products_accepts_matching_api_key(monkeypatch) -> None:
    monkeypatch.setattr(settings, "gul_api_key", "gul-secret")

    async def fake_dashboard_products():
        return [{"product_id": 7, "name": "Test Product"}]

    monkeypatch.setattr("app.main.dashboard_products", fake_dashboard_products)

    response = run(external_dashboard_products(x_gul_api_key="gul-secret"))

    assert response[0]["product_id"] == 7


def test_external_request_image_review_accepts_matching_api_key(monkeypatch) -> None:
    monkeypatch.setattr(settings, "gul_api_key", "gul-secret")

    async def fake_dashboard_request_image_review(product_id: int):
        assert product_id == 7
        return {"event_id": "review-image-1"}

    monkeypatch.setattr("app.main.dashboard_request_image_review", fake_dashboard_request_image_review)

    response = run(external_dashboard_request_image_review(7, x_gul_api_key="gul-secret"))

    assert response["event_id"] == "review-image-1"


def test_external_get_scan_event_accepts_matching_api_key(monkeypatch) -> None:
    monkeypatch.setattr(settings, "gul_api_key", "gul-secret")
    monkeypatch.setattr(scanner.store, "get", lambda event_id: {"event_id": event_id, "status": "pending"})

    response = run(external_get_scan_event("event-1", x_gul_api_key="gul-secret"))

    assert response["event_id"] == "event-1"


def test_dashboard_uses_versioned_local_assets() -> None:
    response = versioned_index_html()

    assert "/static/app.js?v=" in response
    assert "/static/styles.css?v=" in response


def test_logs_page_uses_versioned_local_assets() -> None:
    response = versioned_logs_html()

    assert "/static/logs.js?v=" in response
    assert "/static/styles.css?v=" in response
    assert 'id="log-table-body"' in response
    assert 'id="log-prev"' in response
    assert 'id="log-filter-input"' in response
    assert 'data-log-view="entries"' in response
    assert 'data-log-view="barcodes"' in response
    assert 'id="log-detail-dialog"' in response


def test_dashboard_renders_subtle_app_version_badge() -> None:
    response = versioned_index_html()

    assert 'class="app-version-badge"' in response
    assert f">v{get_app_version()}<" in response


def test_dashboard_static_includes_scanner_device_status_panel() -> None:
    index = (static_path / "index.html").read_text()
    script = (static_path / "app.js").read_text()

    assert 'id="scanner-status"' in index
    assert 'id="dashboard-prev"' in index
    assert 'id="dashboard-page-status"' in index
    assert "renderScannerStatus" in script
    assert "scanner_devices" in script
    assert 'event.target.matches("#dashboard-next")' in script


def test_scan_events_route_forwards_dashboard_filter_and_pagination(monkeypatch) -> None:
    response_value = ScanEventListResponse(
        items=[],
        total=0,
        limit=24,
        offset=24,
        filter="review",
        counts={"all": 10, "review": 2, "applied": 7, "failed": 1},
    )
    calls = []

    def fake_dashboard_page(*, event_filter, limit, offset):
        calls.append((event_filter, limit, offset))
        return response_value

    monkeypatch.setattr(scanner.store, "dashboard_page", fake_dashboard_page)

    response = run(list_scan_events(event_filter="review", limit=24, offset=24))

    assert calls == [("review", 24, 24)]
    assert response == response_value


def test_request_image_review_endpoint_delegates_to_scanner(monkeypatch) -> None:
    async def fake_request_image_review(product_id):
        assert product_id == 7
        return {"event_id": "review-image-1", "status": "pending", "review_kind": "image_update"}

    monkeypatch.setattr(scanner, "request_image_review", fake_request_image_review)

    response = run(dashboard_request_image_review(7))

    assert response["event_id"] == "review-image-1"


def test_attach_scan_event_image_endpoint_uploads_and_delegates(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(settings, "uploaded_images_path", str(tmp_path))
    monkeypatch.setattr(settings, "uploaded_images_base_url", "http://lookup.test/uploaded-images")
    from app import main as app_main
    monkeypatch.setattr(app_main, "uploaded_images_path", tmp_path)

    async def fake_attach_image(event_id, image_url):
        assert event_id == "event-1"
        assert image_url.startswith("http://lookup.test/uploaded-images/")
        return {"event_id": event_id, "image_url": image_url}

    monkeypatch.setattr(scanner, "attach_image_to_event", fake_attach_image)

    upload = UploadFile(filename="product.jpg", file=BytesIO(b"\xff\xd8\xfffake-image"), headers=Headers({"content-type": "image/jpeg"}))
    response = run(attach_scan_event_image("event-1", upload))

    assert response["event_id"] == "event-1"
    assert response["image_url"].startswith("http://lookup.test/uploaded-images/")


def test_external_attach_scan_event_image_uploads_and_delegates(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(settings, "gul_api_key", "gul-secret")
    monkeypatch.setattr(settings, "uploaded_images_path", str(tmp_path))
    monkeypatch.setattr(settings, "uploaded_images_base_url", "http://lookup.test/uploaded-images")
    from app import main as app_main
    monkeypatch.setattr(app_main, "uploaded_images_path", tmp_path)

    async def fake_attach_scan_event_image(event_id, file):
        assert event_id == "event-1"
        return {"event_id": event_id, "image_url": "http://lookup.test/uploaded-images/uploaded.jpg"}

    monkeypatch.setattr("app.main.attach_scan_event_image", fake_attach_scan_event_image)

    upload = UploadFile(filename="product.jpg", file=BytesIO(b"\xff\xd8\xfffake-image"), headers=Headers({"content-type": "image/jpeg"}))
    response = run(external_attach_scan_event_image("event-1", upload, x_gul_api_key="gul-secret"))

    assert response["event_id"] == "event-1"


def test_web_photo_review_endpoint_checks_pending_and_uses_web_source(monkeypatch, tmp_path) -> None:
    from app import main as app_main
    monkeypatch.setattr(app_main, "uploaded_images_path", tmp_path)
    monkeypatch.setattr(settings, "uploaded_images_base_url", "http://lookup.test/uploaded-images")
    monkeypatch.setattr(scanner, "require_pending_photo_review", lambda event_id: {"event_id": event_id})

    async def fake_attach_image(event_id, image_url, *, source, pending_photo_only):
        assert source == "web_review_upload"
        assert pending_photo_only is True
        return {"event_id": event_id, "image_url": image_url}

    monkeypatch.setattr(scanner, "attach_image_to_event", fake_attach_image)
    upload = UploadFile(filename="photo.jpg", file=BytesIO(b"\xff\xd8\xfftest"), headers=Headers({"content-type": "image/jpeg"}))
    response = run(dashboard_attach_photo_review("review-1", upload))
    assert response["event_id"] == "review-1"
    assert len(list(tmp_path.iterdir())) == 1


def test_web_photo_review_rejects_stale_before_writing(monkeypatch, tmp_path) -> None:
    from app import main as app_main
    from app.scanner_service import PhotoReviewConflict
    monkeypatch.setattr(app_main, "uploaded_images_path", tmp_path)

    def stale_review(event_id):
        raise PhotoReviewConflict(event_id)

    monkeypatch.setattr(scanner, "require_pending_photo_review", stale_review)
    upload = UploadFile(filename="photo.jpg", file=BytesIO(b"\xff\xd8\xfftest"), headers=Headers({"content-type": "image/jpeg"}))
    try:
        run(dashboard_attach_photo_review("review-1", upload))
    except HTTPException as exc:
        assert exc.status_code == 409
    else:
        raise AssertionError("stale photo review was accepted")
    assert not list(tmp_path.iterdir())


def test_image_upload_rejects_spoofed_content_and_over_limit(monkeypatch, tmp_path) -> None:
    from app import main as app_main
    monkeypatch.setattr(app_main, "uploaded_images_path", tmp_path)
    for content, expected in [(b"not an image", 400), (b"\xff\xd8\xff" + bytes(8 * 1024 * 1024), 413)]:
        upload = UploadFile(filename="photo.jpg", file=BytesIO(content), headers=Headers({"content-type": "image/jpeg"}))
        try:
            run(upload_product_image(upload))
        except HTTPException as exc:
            assert exc.status_code == expected
        else:
            raise AssertionError("invalid image upload was accepted")
    assert not list(tmp_path.iterdir())


def test_dashboard_static_includes_product_editor_controls() -> None:
    index = (static_path / "index.html").read_text()
    script = (static_path / "app.js").read_text()
    styles = (static_path / "scan-dialog.css").read_text()

    assert 'id="products-panel"' not in index
    assert 'id="product-grid"' not in index
    assert 'id="product-edit-dialog"' in index
    assert 'id="product-edit-content"' in index
    assert 'id="review-dialog"' in index
    assert 'id="review-dialog-content"' in index
    assert 'id="review-drawer"' not in index
    assert 'id="drawer-backdrop"' not in index
    assert "openProductEditDialog" in script
    assert "openReviewDialog" in script
    assert 'id="product-edit-form"' in script
    assert "Save product" in script
    assert "Request photo review" in script
    assert "request-image-review" in script
    assert "/dashboard/products" in script
    assert ".polaroid.applied" in script
    assert "Scan context" in script
    assert "bindBackdropClose" in script
    assert 'event.target === dialog' in script
    assert "closeDrawer" not in script
    assert 'showModal()' in script
    assert "review-dialog-actions" in script
    assert "dialog-delete-action" in script
    assert ".review-dialog-actions" in styles
    assert "resolveEventId(" in script
    assert 'closest("[data-event]")' in script


def test_dashboard_script_submits_product_edits_to_dashboard_endpoint() -> None:
    script = (static_path / "app.js").read_text()

    assert "/dashboard/products/${activeProduct.product_id}" in script or "/dashboard/products/" in script
    assert "product-edit-form" in script
    assert "Product updated." in script
    assert "updated_event_count" in script
    assert "dashboard record(s)." in script
    assert 'method: "PUT"' in script or "method: 'PUT'" in script


def test_dashboard_scan_confirm_uses_preview_lookup_source_without_self_reference() -> None:
    script = (static_path / "app.js").read_text()

    assert "lookup_source: activePreview.product?.source || null" in script
    assert "lookup_source: product.source || null" not in script


def test_dashboard_hides_catalog_image_review_events() -> None:
    script = (static_path / "app.js").read_text()

    assert "isCatalogImageReview" in script
    assert "showOnDashboard" in script
    assert "isCatalogImageReview(event) && !needsReview(event)" in script


def test_dashboard_links_to_settings_page() -> None:
    index = (static_path / "index.html").read_text()
    settings_html = (static_path / "settings.html").read_text()
    settings_script = (static_path / "settings.js").read_text()

    assert '<a href="/logs">Logs</a>' in index
    assert '<a href="/settings">Settings</a>' in index
    assert 'id="community-catalog-form"' in settings_html
    assert "/settings/community-catalog" in settings_script


def test_logs_script_uses_server_side_query_for_history_fetch() -> None:
    script = (static_path / "logs.js").read_text()

    assert 'query: String(historyState.query || "")' in script
    assert "searchText(" not in script
    assert "No matching edits on this page." not in script


def test_dashboard_scan_filters_expose_soft_pill_hook() -> None:
    index = (static_path / "index.html").read_text()
    styles = (static_path / "styles.css").read_text()

    assert 'class="filters scan-filters"' in index
    assert ".scan-filters{" in styles or ".scan-filters {" in styles
    assert "border-radius:999px" in styles


def test_logs_script_renders_readable_diff_panel() -> None:
    script = (static_path / "logs.js").read_text()
    styles = (static_path / "styles.css").read_text()

    assert "log-detail-meta" in script
    assert "log-detail-card" in script
    assert ".log-detail-card" in styles


def test_logs_page_includes_detail_drawer_controls() -> None:
    html = (static_path / "logs.html").read_text()
    script = (static_path / "logs.js").read_text()

    assert 'id="log-detail-dialog"' in html
    assert "/product-edit-history/" in script
    assert "openLogDetail" in script
    assert "bindBackdropClose" in script
    assert 'event.target === dialog' in script


def test_logs_page_includes_barcode_summary_view_toggle() -> None:
    html = (static_path / "logs.html").read_text()
    script = (static_path / "logs.js").read_text()

    assert 'data-log-view="entries"' in html
    assert 'data-log-view="barcodes"' in html
    assert "/product-edit-history/barcodes" in script
    assert "loadBarcodeSummary" in script


def test_settings_page_uses_pending_product_review_dialog() -> None:
    settings_html = (static_path / "settings.html").read_text()
    settings_script = (static_path / "settings.js").read_text()

    assert 'id="review-community-catalog"' in settings_html
    assert 'id="pending-products-dialog"' in settings_html
    assert 'id="pending-review-section"' in settings_html
    assert 'id="pending-review-list"' in settings_html
    assert 'id="push-community-catalog"' not in settings_html
    assert 'id="discard-community-catalog"' not in settings_html
    assert "/settings/community-catalog/pending-products" in settings_script
    assert "/settings/community-catalog/push-products" in settings_script
    assert "/settings/community-catalog/discard-products" in settings_script
    assert "/scan-events?limit=200" in settings_script
    assert "dismissPendingReview" in settings_script
    assert "bindBackdropClose" in settings_script
    assert 'event.target === dialog' in settings_script


def test_settings_page_includes_inline_community_catalog_source_list() -> None:
    settings_html = (static_path / "settings.html").read_text()
    settings_script = (static_path / "settings.js").read_text()

    assert 'id="catalog-source-list"' in settings_html
    assert 'id="catalog-sources-dialog"' not in settings_html
    assert 'id="add-catalog-source-dialog"' in settings_html
    assert 'id="open-add-catalog-source"' in settings_html
    assert "/settings/community-catalog-sources" in settings_script
    assert "initCatalogSourceSortable" in settings_script
    assert "catalog-source-grip" in settings_script
    assert "source-toggle" in settings_script
    assert "source-remove" in settings_script
    assert "source-up" not in settings_script
    assert "source-down" not in settings_script
    assert "updateCatalogSourceButtonLabel" not in settings_script


def test_settings_page_has_shared_github_access_section() -> None:
    settings_html = (static_path / "settings.html").read_text()
    settings_script = (static_path / "settings.js").read_text()

    assert 'id="github-access-form"' in settings_html
    assert "Catalog credentials" in settings_html
    assert "githubAccessFormData" in settings_script


def test_settings_page_uses_sortable_search_provider_rows() -> None:
    settings_html = (static_path / "settings.html").read_text()
    settings_script = (static_path / "settings.js").read_text()

    assert "/static/vendor/sortable.min.js" in settings_html
    assert "Sortable.create" in settings_script
    assert "Grocy current data" in settings_script
    assert "Recommend first" in settings_script
    assert "Ultimate Lookup cache" in settings_script
    assert "Recommend second" in settings_script
    assert "Community catalogs" in settings_script
    assert "Recommend third" in settings_script
    assert "Codex based final fallback" in settings_script
    assert "Recommend last" in settings_script
    assert "Set an LLM API key and model first" in settings_script
    assert "Set up Codex auth/runtime first" in settings_script
    assert ".search-provider-card:not(.is-unavailable)" in settings_script
    assert 'filter: ".is-unavailable"' in settings_script
    assert 'draggable="true"' not in settings_script
    assert 'addEventListener("dragstart"' not in settings_script


def test_settings_page_includes_grocy_units_seed_section() -> None:
    settings_html = (static_path / "settings.html").read_text()
    settings_script = (static_path / "settings.js").read_text()
    settings_css = (static_path / "settings.css").read_text()

    assert "Grocy Units" in settings_html
    assert 'id="seed-grocy-units"' in settings_html
    assert 'id="grocy-units-result"' in settings_html
    assert 'class="settings-status"' in settings_html
    assert "/settings/grocy-units/seed" in settings_script
    assert "renderGrocyUnitsList(result.added" in settings_script
    assert "renderGrocyUnitsList(result.already_exists" in settings_script
    assert "renderGrocyUnitsList(result.failed" in settings_script
    assert "item.name" in settings_script
    assert "item.error" in settings_script
    assert 'const seedGrocyUnitsButton = $("#seed-grocy-units")' in settings_script
    assert "setButtonBusy(button, true, \"Seeding...\")" in settings_script
    assert ".settings-status-card" not in settings_css


def test_seed_grocy_units_returns_added_existing_and_failed(monkeypatch) -> None:
    async def fake_get_objects(entity):
        assert entity == "quantity_units"
        return [{"name": "piece"}]

    created = []

    async def fake_create_quantity_unit(name):
        created.append(name)
        if name == "bag":
            raise RuntimeError("boom")
        return {"created_object_id": 1}

    monkeypatch.setattr(scanner.grocy, "get_objects", fake_get_objects)
    monkeypatch.setattr(scanner.grocy, "create_quantity_unit", fake_create_quantity_unit)
    monkeypatch.setattr("app.grocy_units.COMMON_GROCY_UNITS", ["piece", "box", "bag"])

    result = run(seed_grocy_units())

    assert result["added"] == ["box"]
    assert result["already_exists"] == ["piece"]
    assert result["failed"] == [{"name": "bag", "error": "boom"}]


def test_delete_scan_event_removes_dashboard_review_item() -> None:
    scanner.store.delete("delete-endpoint-event")
    event, created = scanner.store.create(
        ScanEventRequest(
            event_id="delete-endpoint-event",
            device_id="dashboard-manual",
            barcode="123456",
            mode="add",
            quantity=1,
        )
    )
    assert created is True
    assert event["event_id"] == "delete-endpoint-event"

    run(delete_scan_event("delete-endpoint-event"))

    assert scanner.store.get("delete-endpoint-event") is None


def test_delete_scan_event_returns_404_for_missing_event() -> None:
    try:
        run(delete_scan_event("missing-delete-event"))
    except HTTPException as exc:
        assert exc.status_code == 404
    else:
        raise AssertionError("missing scan event delete did not return 404")


def test_product_image_upload_returns_fetchable_image_url() -> None:
    upload = UploadFile(
        filename="product.jpg",
        file=BytesIO(b"\xff\xd8\xfffake-jpeg"),
        headers=Headers({"content-type": "image/jpeg"}),
    )

    response = run(upload_product_image(upload))

    assert response["image_url"].startswith("http://lookup.test/uploaded-images/")
    assert response["preview_url"].startswith("/uploaded-images/")
    assert (uploaded_images_path / response["preview_url"].rsplit("/", 1)[1]).read_bytes() == b"\xff\xd8\xfffake-jpeg"


def test_product_image_upload_rejects_non_images() -> None:
    upload = UploadFile(
        filename="product.txt",
        file=BytesIO(b"not an image"),
        headers=Headers({"content-type": "text/plain"}),
    )

    try:
        run(upload_product_image(upload))
    except HTTPException as exc:
        assert exc.status_code == 400
    else:
        raise AssertionError("non-image upload was accepted")


def test_dashboard_options_maps_grocy_errors_to_json_api_error(monkeypatch) -> None:
    async def fake_options():
        raise GrocyError("Grocy returned non-JSON response: setup is missing")

    monkeypatch.setattr(scanner, "options", fake_options)

    try:
        run(dashboard_options())
    except HTTPException as exc:
        assert exc.status_code == 502
        assert "setup is missing" in exc.detail
    else:
        raise AssertionError("GrocyError was not converted to an API error")


def test_dashboard_edit_product_route_exposes_richer_response_model() -> None:
    route = next(route for route in app.routes if getattr(route, "path", None) == "/dashboard/products/{product_id}" and "PUT" in route.methods)

    assert route.response_model is DashboardProductEditResult


def test_product_edit_history_route_exposes_history_entries() -> None:
    route = next(route for route in app.routes if getattr(route, "path", None) == "/product-edit-history" and "GET" in route.methods)

    assert route.response_model is ProductEditHistoryListResponse


def test_product_edit_history_routes_expose_detail_and_barcode_models() -> None:
    detail_route = next(
        route for route in app.routes
        if getattr(route, "path", None) == "/product-edit-history/{history_id}" and "GET" in route.methods
    )
    barcode_route = next(
        route for route in app.routes
        if getattr(route, "path", None) == "/product-edit-history/barcodes" and "GET" in route.methods
    )

    assert detail_route.response_model is ProductEditHistoryDetailResponse
    assert barcode_route.response_model is ProductEditHistoryBarcodeListResponse


def test_scan_preview_maps_grocy_errors_to_json_api_error(monkeypatch) -> None:
    async def fake_preview(barcode):
        raise GrocyError("Grocy returned non-JSON response: setup is missing")

    monkeypatch.setattr(scanner, "preview", fake_preview)

    try:
        run(preview_scan("123456"))
    except HTTPException as exc:
        assert exc.status_code == 502
        assert "setup is missing" in exc.detail
    else:
        raise AssertionError("GrocyError was not converted to an API error")


def test_dashboard_edit_product_forwards_success(monkeypatch) -> None:
    product = DashboardProductUpdate(
        name="Corrected Product",
        location_id=4,
        qu_id_stock=7,
        qu_id_purchase=7,
        qu_factor_purchase_to_stock=1,
    )
    response_value = DashboardProductEditResult(
        product=DashboardProductEditProductSummary(
            product_id=7,
            name="Corrected Product",
            image_url=None,
            stock_amount=2,
            editable=True,
        ),
        updated_event_count=3,
        history_entry=ProductEditHistoryEntry(
            id=11,
            product_id=7,
            barcode="123456",
            source="dashboard",
            changed_fields=["name"],
            before={"name": "Old Product"},
            after={"name": "Corrected Product"},
            related_event_id=None,
            created_at="2026-07-01T00:00:00Z",
        ),
    )
    model_validate_calls = []

    async def fake_update_dashboard_product(product_id, payload):
        assert product_id == 7
        assert payload == product
        return response_value

    monkeypatch.setattr(scanner, "update_dashboard_product", fake_update_dashboard_product)

    original_model_validate = DashboardProductEditResult.model_validate

    def fake_model_validate(cls, value, *args, **kwargs):
        model_validate_calls.append(value)
        assert value is response_value
        return original_model_validate(value, *args, **kwargs)

    monkeypatch.setattr(DashboardProductEditResult, "model_validate", classmethod(fake_model_validate))

    async def request():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            return await client.put(
                "/dashboard/products/7",
                json={
                    "name": "Corrected Product",
                    "location_id": 4,
                    "qu_id_stock": 7,
                    "qu_id_purchase": 7,
                    "qu_factor_purchase_to_stock": 1,
                },
            )

    response = run(request())

    assert response.status_code == 200
    assert model_validate_calls == [response_value]
    assert response.json() == response_value.model_dump(mode="json")


def test_dashboard_edit_product_maps_unowned_product_to_403(monkeypatch) -> None:
    async def fake_update_dashboard_product(product_id, payload):
        raise PermissionError("Only auto-created products can be edited from this dashboard")

    monkeypatch.setattr(scanner, "update_dashboard_product", fake_update_dashboard_product)

    async def request():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            return await client.put(
                "/dashboard/products/7",
                json={
                    "name": "Corrected Product",
                    "location_id": 4,
                    "qu_id_stock": 7,
                    "qu_id_purchase": 7,
                    "qu_factor_purchase_to_stock": 1,
                },
            )

    response = run(request())

    assert response.status_code == 403
    assert response.json() == {"detail": "Only auto-created products can be edited from this dashboard"}


def test_product_edit_history_forwards_store_results(monkeypatch) -> None:
    result = ProductEditHistoryListResponse(
        items=[
            ProductEditHistoryEntry(
                id=11,
                product_id=7,
                barcode="123456",
                source="dashboard",
                changed_fields=["name", "brand"],
                before={"name": "Old Product", "brand": "Old Brand"},
                after={"name": "Corrected Product", "brand": "New Brand"},
                related_event_id=None,
                created_at="2026-07-01T00:00:00Z",
            )
        ],
        total=1,
        limit=25,
        offset=50,
        sort="barcode",
        order="asc",
    )
    list_calls = []

    def fake_list(*, limit, offset, sort, order, query):
        list_calls.append((limit, offset, sort, order, query))
        return result

    monkeypatch.setattr(scanner.history_store, "list", fake_list)

    response = run(product_edit_history(limit=25, offset=50, sort="barcode", order="asc", query=""))

    assert list_calls == [(25, 50, "barcode", "asc", "")]
    assert response == result


def test_product_edit_history_route_forwards_query_and_pagination(monkeypatch) -> None:
    calls = []
    result = ProductEditHistoryListResponse(
        items=[],
        total=0,
        limit=25,
        offset=10,
        sort="barcode",
        order="asc",
        query="milk",
    )

    def fake_list(*, limit, offset, sort, order, query):
        calls.append((limit, offset, sort, order, query))
        return result

    monkeypatch.setattr(scanner.history_store, "list", fake_list)

    response = run(product_edit_history(limit=25, offset=10, sort="barcode", order="asc", query="milk"))

    assert calls == [(25, 10, "barcode", "asc", "milk")]
    assert response == result


def test_product_edit_history_detail_route_maps_missing_row_to_404(monkeypatch) -> None:
    monkeypatch.setattr(scanner.history_store, "detail", lambda history_id: None)

    try:
        run(product_edit_history_detail(99))
    except HTTPException as exc:
        assert exc.status_code == 404
    else:
        raise AssertionError("missing detail row was not converted to 404")


def test_product_edit_history_detail_route_forwards_store_result(monkeypatch) -> None:
    response_value = ProductEditHistoryDetailResponse(
        entry=ProductEditHistoryEntry(
            id=11,
            product_id=7,
            barcode="123456",
            source="dashboard",
            changed_fields=["name"],
            before={"name": "Old Product"},
            after={"name": "Corrected Product"},
            related_event_id=None,
            created_at="2026-07-01T00:00:00Z",
        ),
        diffs=[
            ProductEditHistoryDiffField(
                field="name",
                before="Old Product",
                after="Corrected Product",
            )
        ],
    )
    detail_calls = []

    def fake_detail(history_id):
        detail_calls.append(history_id)
        return response_value

    monkeypatch.setattr(scanner.history_store, "detail", fake_detail)

    response = run(product_edit_history_detail(11))

    assert detail_calls == [11]
    assert response == response_value


def test_product_edit_history_barcodes_forwards_store_results(monkeypatch) -> None:
    response_value = ProductEditHistoryBarcodeListResponse(
        items=[
            ProductEditHistoryBarcodeSummary(
                barcode="123456",
                product_name="Corrected Product",
                latest_product_id=7,
                edit_count=2,
                last_edited_at="2026-07-01T00:00:00Z",
            )
        ],
        total=1,
        limit=25,
        offset=0,
        sort="edit_count",
        order="desc",
        query="123",
    )
    calls = []

    def fake_barcode_summary(*, limit, offset, sort, order, query):
        calls.append((limit, offset, sort, order, query))
        return response_value

    monkeypatch.setattr(scanner.history_store, "barcode_summary", fake_barcode_summary)

    response = run(product_edit_history_barcodes(limit=25, offset=0, sort="edit_count", order="desc", query="123"))

    assert calls == [(25, 0, "edit_count", "desc", "123")]
    assert response == response_value


def test_dashboard_edit_product_maps_missing_product_to_404(monkeypatch) -> None:
    async def fake_update_dashboard_product(product_id, payload):
        raise KeyError(product_id)

    monkeypatch.setattr(scanner, "update_dashboard_product", fake_update_dashboard_product)

    async def request():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            return await client.put(
                "/dashboard/products/7",
                json={
                    "name": "Corrected Product",
                    "location_id": 4,
                    "qu_id_stock": 7,
                    "qu_id_purchase": 7,
                    "qu_factor_purchase_to_stock": 1,
                },
            )

    response = run(request())

    assert response.status_code == 404
    assert response.json() == {"detail": "Dashboard product not found"}


def test_dashboard_edit_product_route_returns_404(monkeypatch) -> None:
    async def fake_update_dashboard_product(product_id, payload):
        raise KeyError(product_id)

    monkeypatch.setattr(scanner, "update_dashboard_product", fake_update_dashboard_product)

    async def request():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            return await client.put(
                "/dashboard/products/7",
                json={
                    "name": "Corrected Product",
                    "location_id": 4,
                    "qu_id_stock": 7,
                    "qu_id_purchase": 7,
                    "qu_factor_purchase_to_stock": 1,
                },
            )

    response = run(request())

    assert response.status_code == 404
    assert response.json() == {"detail": "Dashboard product not found"}


def test_dashboard_edit_product_maps_grocy_errors_to_502(monkeypatch) -> None:
    async def fake_update_dashboard_product(product_id, payload):
        raise GrocyError("Grocy returned non-JSON response: setup is missing")

    monkeypatch.setattr(scanner, "update_dashboard_product", fake_update_dashboard_product)

    async def request():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            return await client.put(
                "/dashboard/products/7",
                json={
                    "name": "Corrected Product",
                    "location_id": 4,
                    "qu_id_stock": 7,
                    "qu_id_purchase": 7,
                    "qu_factor_purchase_to_stock": 1,
                },
            )

    response = run(request())

    assert response.status_code == 502
    assert "setup is missing" in response.json()["detail"]
