# Copyright (c) 2024, Bantoo and contributors
# For license information, please see license.txt

import json

import frappe
from frappe.model.document import Document

from smart_invoice_api.api import call_vsdc, get_settings


def vsdc_queue():
    """Dedicated "vsdc" queue when the bench defines one (common_site_config
    "workers": {"vsdc": {...}}), else the default queue. Enqueueing to an
    undefined queue raises, which used to break every sync on such benches."""
    return "vsdc" if "vsdc" in (frappe.conf.get("workers") or {}) else "default"


class SyncRequest(Document):
    def after_insert(self):
        """Triggered whenever the document is saved."""
        if self.flags.in_vsdc_sync:
            return

        if self.status in ["New", "Error", "Connection Error"] and self.request:
            self.queue_sync()

    def queue_sync(self):
        """Enqueues the sync process to run in the background."""

        if frappe.flags.in_test and frappe.flags.sync_after_commit:
            # Tests that need production ordering (the sync runs only after the
            # triggering save is committed) set this flag; there is no worker in tests.
            frappe.db.after_commit.add(lambda name=self.name: sync(name))
            return

        frappe.enqueue(
            "smart_invoice_api.smart_invoice_api.doctype.sync_request.sync_request.sync",
            queue=vsdc_queue(),
            timeout=300,
            doc_name=self.name,
            now=frappe.flags.in_test,
            enqueue_after_commit=True,
        )

    def get_status_from_response(self, response):
        """Maps VSDC response codes to DocType status."""
        if not response or "error" in response:
            return "Connection Error"

        result_cd = response.get("resultCd")
        if result_cd in ["000", "001", "902"]:
            return "Success"
        return "Error"

    def get_invoice_name(self):
        """Extracts the invoice number from the JSON request data."""
        try:
            req_data = (
                json.loads(self.request)
                if isinstance(self.request, str)
                else self.request
            )
            return req_data.get("cisInvcNo")
        except (ValueError, TypeError):
            return None


# --- Background Tasks ---


def sync(doc_name):
    """Send one Sync Request to the VSDC and store the result.

    Connection errors (VSDC unreachable, offline mode) are not retried here and
    don't count towards max_retries: the request stays in "Connection Error" and
    smart_invoice_api.sync.sync_failed_requests re-sends it once the VSDC is back.
    max_retries only stops requests that keep crashing locally.
    """
    try:
        doc = frappe.get_doc("Sync Request", doc_name)
    except frappe.DoesNotExistError:
        return

    if doc.status == "Success":
        return

    doc.flags.in_vsdc_sync = True

    settings = get_settings(doc.company)
    max_retries = int(settings.max_retries or 5)
    attempts = int(doc.attempts or 0) + 1
    doc.db_set("attempts", attempts, update_modified=False)

    status, vsdc_response = "Connection Error", None
    try:
        request_data = json.loads(doc.request)
        vsdc_response = call_vsdc(doc, request_data)
        status = doc.get_status_from_response(vsdc_response)

        doc.status = status
        doc.response = json.dumps(vsdc_response)
        doc.flags.ignore_validate = True
        doc.save(ignore_permissions=True)  # on_update runs after_sync_process
        frappe.db.commit()

    except Exception as e:
        frappe.db.rollback()
        frappe.log_error(frappe.get_traceback(), f"VSDC Sync Crash: {doc.name}")
        crashed_status = "Do not Retry" if attempts >= max_retries else "Error"
        doc.db_set(
            {
                "status": crashed_status,
                "response": json.dumps(vsdc_response) if vsdc_response else str(e),
            }
        )
        frappe.db.commit()
        notify_user(doc, str(e), "red")


def notify_user(doc, message, indicator):
    """Pushes a final completion event to trigger form reload on the frontend."""
    frappe.publish_realtime(
        event="sync_progress",
        message={
            "status": doc.status,
            "message": message,
            "indicator": indicator,
            "name": doc.name,
        },
        user=doc.modifier,
    )
