"""Helpers for moving doctypes off "format:...{####}" autonames.

Frappe keys the counter of a "format:" autoname by the text inside the braces only, so
"format:SYNC-{YY}{MM}-{####}" and the Sales Invoice "format:{######}" used by clients
both count on the same empty-named series. Every sync request then took a number from
the invoice sequence and left gaps in invoice numbers (ZRA UAT Part A, check 2).
Naming-series style autonames ("SYNC-.YY..MM.-.####") keep their own counter.
"""

import re

import frappe


def seed_series_from_existing(doctype, digits):
    """Set each new series counter to the highest number already used with that prefix,
    so names made under the old autoname are not handed out again."""
    pattern = re.compile(rf"^(.*?)(\d{{{digits}}})$")
    highest = {}
    for name in frappe.get_all(doctype, pluck="name"):
        m = pattern.match(name)
        if m:
            prefix, number = m.group(1), int(m.group(2))
            highest[prefix] = max(highest.get(prefix, 0), number)
    for prefix, number in highest.items():
        current = frappe.db.sql("select current from `tabSeries` where name=%s", prefix)
        if not current:
            frappe.db.sql("insert into `tabSeries` (name, current) values (%s, %s)", (prefix, number))
        elif current[0][0] < number:
            frappe.db.sql("update `tabSeries` set current=%s where name=%s", (number, prefix))
