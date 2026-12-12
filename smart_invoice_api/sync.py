"""Background retry of requests that could not reach the VSDC (offline mode, T20A/T21A).

While the VSDC is unreachable, transactions are still saved in ERPNext and their
Sync Requests stay in "Connection Error". This job runs every few minutes, checks
that each company's VSDC is reachable again, and re-sends the queued requests
oldest first, so invoices reach ZRA in the order they were made.
"""

import frappe
import requests

from smart_invoice_api.api import get_settings

RETRY_ENDPOINTS = [
    "/trnsSales/saveSales",
    "/trnsPurchase/savePurchase",
    "/stock/saveStockItems",
    "/stockMaster/saveStockMaster",
    "/items/saveItem",
    "/items/updateItem",
    "/branches/saveBrancheCustomers",
]
BATCH_SIZE = 200


def vsdc_is_reachable(company):
    try:
        settings = get_settings(company)
        return requests.get(settings.base_url, timeout=5).status_code < 500
    except Exception:
        return False


def sync_failed_requests():
    from smart_invoice_api.smart_invoice_api.doctype.sync_request.sync_request import sync

    pending = frappe.get_all(
        "Sync Request",
        filters={"endpoint": ["in", RETRY_ENDPOINTS], "status": "Connection Error"},
        fields=["name", "company"],
        order_by="creation asc",
        limit=BATCH_SIZE,
    )
    reachable = {}
    for row in pending:
        if row.company not in reachable:
            reachable[row.company] = vsdc_is_reachable(row.company)
        if not reachable[row.company]:
            continue
        # Run in this job, one at a time and in order, rather than enqueueing in parallel.
        sync(row.name)
        status = frappe.db.get_value("Sync Request", row.name, "status")
        if status == "Connection Error":
            # Went offline again mid-batch: stop for this company, keep the order.
            reachable[row.company] = False
