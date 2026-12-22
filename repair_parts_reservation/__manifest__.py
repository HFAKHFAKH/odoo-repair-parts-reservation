{
    "name": "Repair Orders with Parts Reservation",
    "version": "17.0.1.0.0",
    "category": "Services/Repair",
    "summary": "Diagnostic checklist, parts + labour quote with visible margin, "
               "temporary parts reservation on portal acceptance, promised "
               "date from stock + workshop load, late alerts, serial history.",
    "description": """
Repair workshops running Odoo Sales + Inventory: diagnostic sheet with
photos and checklist, quote (parts + labour) with margin shown before
sending, parts temporarily reserved when the customer accepts on the
portal, promised date recalculated from stock and workshop load, daily
late alerts, and full history per serial number.
""",
    "author": "Houssem FAKHFAKH",
    "website": "",
    "license": "OPL-1", "price": 149, "currency": "EUR",
    "depends": ["sale", "stock", "portal", "mail"],
    "data": [
        "security/repair_security.xml",
        "security/ir.model.access.csv",
        "data/repair_data.xml",
        "views/repair_views.xml",
        "views/portal_templates.xml",
    ],
    "assets": {
        "web.assets_backend": [
            "repair_parts_reservation/static/src/js/repair_alert_banner.js",
            "repair_parts_reservation/static/src/xml/repair_alert_banner.xml",
        ],
    },
    "installable": True,
    "application": True,
    "auto_install": False,
}
