"""Odoo models. Business rules live in ``..logic`` (pure Python, unit
tested without Odoo); these classes only adapt records to that logic.

PROTOTYPE STATUS: written against the Odoo 17 API from documentation,
NOT yet installed or run inside a real Odoo. Field names of core models
(product.template standard_price, qty_available, ...) and the portal
mixin behaviour must be verified on a real instance before selling.
"""
import logging
from datetime import datetime

from odoo import _, api, fields, models
from odoo.exceptions import UserError

from .. import logic

_logger = logging.getLogger(__name__)


class RepairOrder(models.Model):
    _name = "repair.order"
    _description = "Repair Order"
    _inherit = ["mail.thread", "mail.activity.mixin", "portal.mixin"]
    _order = "promised_date asc, id desc"

    name = fields.Char(default=lambda self: _("New"), copy=False, readonly=True)
    partner_id = fields.Many2one("res.partner", required=True, tracking=True)
    equipment_id = fields.Many2one(
        "product.product", string="Equipment",
        help="Product being repaired, if it exists in the catalogue.")
    serial_number = fields.Char(index=True, tracking=True)
    state = fields.Selection(
        [
            ("draft", "Intake"),
            ("diagnostic", "Diagnostic"),
            ("quoted", "Quote Sent"),
            ("accepted", "Accepted by Customer"),
            ("parts_reserved", "Parts Reserved"),
            ("in_repair", "In Repair"),
            ("done", "Done"),
            ("cancelled", "Cancelled"),
        ],
        default="draft", tracking=True, required=True)
    technician_id = fields.Many2one("res.users", string="Technician")
    estimated_hours = fields.Float(string="Estimated Repair Hours", default=2.0)
    diagnostic_notes = fields.Text()
    photo_ids = fields.Many2many(
        "ir.attachment", string="Diagnostic Photos",
        help="Photos taken at intake / during diagnostic.")
    checklist_line_ids = fields.One2many(
        "repair.checklist.line", "repair_id", string="Diagnostic Checklist")
    quote_line_ids = fields.One2many(
        "repair.quote.line", "repair_id", string="Quote Lines")
    reservation_ids = fields.One2many(
        "repair.parts.reservation", "repair_id", string="Parts Reservations")
    sale_order_id = fields.Many2one(
        "sale.order", string="Sales Order", readonly=True,
        help="Created from the quote once the customer accepts.")
    accepted_at = fields.Datetime(readonly=True)
    promised_date = fields.Date(
        string="Promised Date", tracking=True,
        help="Recalculated from parts availability and workshop load. "
             "Empty means availability is unknown: do not promise a date.")
    parts_ready_date = fields.Date(readonly=True)
    alert_level = fields.Selection(
        [("ok", "On Track"), ("at_risk", "At Risk"),
         ("late", "Late"), ("critical", "Critical")],
        default="ok", readonly=True)
    # Quote totals / margin (visible before sending)
    amount_parts = fields.Monetary(compute="_compute_quote_totals", store=True)
    amount_labour = fields.Monetary(compute="_compute_quote_totals", store=True)
    amount_total = fields.Monetary(compute="_compute_quote_totals", store=True)
    margin_eur = fields.Monetary(
        string="Margin", compute="_compute_quote_totals", store=True)
    margin_percent = fields.Float(
        string="Margin %", compute="_compute_quote_totals", store=True)
    low_margin = fields.Boolean(compute="_compute_quote_totals", store=True)
    currency_id = fields.Many2one(
        "res.currency", default=lambda self: self.env.company.currency_id)
    previous_repair_count = fields.Integer(
        compute="_compute_previous_repairs",
        help="Earlier repair orders with the same serial number.")

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get("name", _("New")) == _("New"):
                vals["name"] = self.env["ir.sequence"].next_by_code(
                    "repair.order") or _("New")
        return super().create(vals_list)

    # ------------------------------------------------------------------
    # Quote / margin
    # ------------------------------------------------------------------
    @api.depends("quote_line_ids.quantity", "quote_line_ids.unit_price",
                 "quote_line_ids.unit_cost", "quote_line_ids.discount_percent",
                 "quote_line_ids.kind")
    def _compute_quote_totals(self):
        threshold = float(self.env["ir.config_parameter"].sudo().get_param(
            "repair_parts_reservation.low_margin_threshold", 20.0))
        for order in self:
            summary = logic.summarise_quote(
                [logic.QuoteLine(l.kind, l.quantity, l.unit_price,
                                 l.unit_cost, l.discount_percent)
                 for l in order.quote_line_ids],
                low_margin_threshold_percent=threshold)
            order.amount_parts = summary.revenue_parts
            order.amount_labour = summary.revenue_labour
            order.amount_total = summary.revenue_total
            order.margin_eur = summary.margin_eur
            order.margin_percent = summary.margin_percent
            order.low_margin = summary.low_margin

    # ------------------------------------------------------------------
    # Serial history
    # ------------------------------------------------------------------
    def _compute_previous_repairs(self):
        for order in self:
            if not order.serial_number:
                order.previous_repair_count = 0
                continue
            order.previous_repair_count = self.search_count([
                ("serial_number", "=ilike", order.serial_number.strip()),
                ("id", "!=", order.id),
                ("create_date", "<", order.create_date or fields.Datetime.now()),
            ])

    def action_view_serial_history(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": _("History for serial %s") % (self.serial_number or ""),
            "res_model": "repair.order",
            "view_mode": "list,form",
            "domain": [("serial_number", "=ilike",
                        (self.serial_number or "").strip())],
        }

    # ------------------------------------------------------------------
    # Promised date: stock + workshop load
    # ------------------------------------------------------------------
    def _part_needs(self):
        """Build logic.PartNeed objects from the part quote lines."""
        needs = []
        for line in self.quote_line_ids.filtered(lambda l: l.kind == "part"):
            product = line.product_id
            if not product:
                continue
            reserved_elsewhere = sum(self.env["repair.parts.reservation"].search([
                ("product_id", "=", product.id),
                ("state", "=", "active"),
                ("repair_id", "!=", self.id),
            ]).mapped("quantity"))
            incoming = self.env["stock.move"].search([
                ("product_id", "=", product.id),
                ("state", "in", ("assigned", "confirmed", "waiting")),
                ("location_dest_id.usage", "=", "internal"),
            ], order="date asc", limit=1)
            needs.append(logic.PartNeed(
                product=product.display_name,
                quantity_needed=line.quantity,
                quantity_on_hand=product.qty_available,
                quantity_reserved_elsewhere=reserved_elsewhere,
                incoming_date=incoming.date.date() if incoming else None,
                supplier_lead_days=(
                    product.seller_ids[:1].delay if product.seller_ids else None),
            ))
        return needs

    def _queue_hours_ahead(self):
        """Estimated hours of accepted/reserved jobs promised before this one."""
        domain = [
            ("state", "in", ("accepted", "parts_reserved", "in_repair")),
            ("id", "!=", self.id),
        ]
        if self.promised_date:
            domain.append(("promised_date", "<=", self.promised_date))
        return sum(self.search(domain).mapped("estimated_hours"))

    def action_recalculate_promise(self):
        capacity = float(self.env["ir.config_parameter"].sudo().get_param(
            "repair_parts_reservation.workshop_hours_per_day", 7.0))
        for order in self:
            result = logic.promised_date(
                order._part_needs(), fields.Date.context_today(order),
                queue_hours_ahead=order._queue_hours_ahead(),
                repair_hours=order.estimated_hours,
                workshop_hours_per_day=capacity)
            order.promised_date = result.promised_date
            order.parts_ready_date = result.parts_ready
            if result.unknown_parts:
                order.message_post(body=_(
                    "Promised date unknown: no stock, incoming move or "
                    "supplier lead time for: %s")
                    % ", ".join(result.unknown_parts))
        return True

    # ------------------------------------------------------------------
    # Workflow
    # ------------------------------------------------------------------
    def action_start_diagnostic(self):
        self.write({"state": "diagnostic"})

    def action_send_quote(self):
        for order in self:
            if not order.quote_line_ids:
                raise UserError(_("Add at least one quote line first."))
            order.action_recalculate_promise()
            if order.low_margin:
                order.message_post(body=_(
                    "Warning: quote margin is %.1f%%, below the configured "
                    "threshold.") % order.margin_percent)
            order.state = "quoted"
            # Portal link is exposed via portal.mixin (access_token).
            order.message_post(
                body=_("Quote sent. Customer accepts on the portal: %s")
                % order.get_portal_url(),
                partner_ids=[order.partner_id.id])

    def action_portal_accept(self):
        """Called by the portal controller after token verification."""
        self.ensure_one()
        if self.state != "quoted":
            raise UserError(_("This quote can no longer be accepted."))
        self.write({"state": "accepted", "accepted_at": fields.Datetime.now()})
        self._reserve_parts()
        self.action_recalculate_promise()
        return True

    def _reserve_parts(self):
        """Temporarily reserve every part line (TTL from configuration).

        Prototype: reservations are tracked in repair.parts.reservation
        and counted against availability by this module. Wiring them to
        native stock.quant reservation (stock.move._action_assign) is
        the first hardening step on a real Odoo and is NOT done here.
        """
        ttl = int(self.env["ir.config_parameter"].sudo().get_param(
            "repair_parts_reservation.reservation_ttl_hours", 72))
        expires = logic.reservation_expiry(
            self.accepted_at or fields.Datetime.now(), ttl_hours=ttl)
        Reservation = self.env["repair.parts.reservation"]
        all_reserved = True
        for line in self.quote_line_ids.filtered(lambda l: l.kind == "part"):
            if not line.product_id:
                continue
            reserved_elsewhere = sum(Reservation.search([
                ("product_id", "=", line.product_id.id),
                ("state", "=", "active"),
                ("repair_id", "!=", self.id),
            ]).mapped("quantity"))
            if logic.can_reserve(line.quantity, line.product_id.qty_available,
                                 reserved_elsewhere):
                Reservation.create({
                    "repair_id": self.id,
                    "product_id": line.product_id.id,
                    "quantity": line.quantity,
                    "expires_at": expires,
                    "state": "active",
                })
            else:
                all_reserved = False
                self.message_post(body=_(
                    "Could not reserve %s: not enough free stock.")
                    % line.product_id.display_name)
        if all_reserved:
            self.state = "parts_reserved"

    def action_start_repair(self):
        self.write({"state": "in_repair"})

    def action_done(self):
        for order in self:
            order.reservation_ids.filtered(
                lambda r: r.state == "active").write({"state": "consumed"})
            order.state = "done"

    def action_cancel(self):
        for order in self:
            order.reservation_ids.filtered(
                lambda r: r.state == "active").write({"state": "released"})
            order.state = "cancelled"

    # ------------------------------------------------------------------
    # Daily alert scan (ir.cron)
    # ------------------------------------------------------------------
    @api.model
    def _cron_late_alerts(self):
        today = fields.Date.context_today(self)
        now = datetime.now()
        orders = self.search([("state", "not in", ("done", "cancelled"))])
        for order in orders:
            # Expire stale reservations first.
            for reservation in order.reservation_ids.filtered(
                    lambda r: r.state == "active"):
                if logic.reservation_status(
                        reservation.expires_at, now) == "expired":
                    reservation.state = "expired"
            expiry = min(order.reservation_ids.filtered(
                lambda r: r.state == "active").mapped("expires_at"),
                default=None)
            alert = logic.late_alert(
                today, order.promised_date, order.state,
                parts_ready=order.parts_ready_date,
                reservation_expires_at=expiry, now=now)
            if alert.level != order.alert_level:
                order.alert_level = alert.level
                if alert.level in ("at_risk", "late", "critical"):
                    order.activity_schedule(
                        "mail.mail_activity_data_warning",
                        summary=_("Repair %s: %s") % (order.name, alert.level),
                        note="; ".join(alert.reasons),
                        user_id=(order.technician_id or self.env.user).id)
        _logger.info("Repair late-alert scan done for %s orders", len(orders))


class RepairChecklistLine(models.Model):
    _name = "repair.checklist.line"
    _description = "Diagnostic Checklist Line"
    _order = "sequence, id"

    repair_id = fields.Many2one(
        "repair.order", required=True, ondelete="cascade")
    sequence = fields.Integer(default=10)
    name = fields.Char(required=True)
    checked = fields.Boolean()
    note = fields.Char()


class RepairQuoteLine(models.Model):
    _name = "repair.quote.line"
    _description = "Repair Quote Line"

    repair_id = fields.Many2one(
        "repair.order", required=True, ondelete="cascade")
    kind = fields.Selection(
        [("part", "Part"), ("labour", "Labour")], required=True, default="part")
    product_id = fields.Many2one("product.product", string="Part / Service")
    name = fields.Char(required=True)
    quantity = fields.Float(default=1.0)
    unit_price = fields.Float(string="Unit Price (excl. tax)")
    unit_cost = fields.Float(
        string="Unit Cost",
        help="Purchase cost for a part, internal hourly cost for labour.")
    discount_percent = fields.Float(string="Discount %")
    subtotal = fields.Monetary(
        compute="_compute_subtotal", store=True,
        currency_field="currency_id")
    currency_id = fields.Many2one(
        related="repair_id.currency_id", store=True)

    @api.onchange("product_id")
    def _onchange_product(self):
        if self.product_id:
            self.name = self.product_id.display_name
            self.unit_price = self.product_id.lst_price
            self.unit_cost = self.product_id.standard_price

    @api.depends("quantity", "unit_price", "discount_percent")
    def _compute_subtotal(self):
        for line in self:
            line.subtotal = logic.QuoteLine(
                line.kind, line.quantity, line.unit_price,
                line.unit_cost, line.discount_percent).revenue


class RepairPartsReservation(models.Model):
    _name = "repair.parts.reservation"
    _description = "Temporary Parts Reservation"
    _order = "expires_at asc"

    repair_id = fields.Many2one(
        "repair.order", required=True, ondelete="cascade")
    product_id = fields.Many2one("product.product", required=True)
    quantity = fields.Float(required=True)
    expires_at = fields.Datetime(required=True)
    state = fields.Selection(
        [("active", "Active"), ("released", "Released"),
         ("consumed", "Consumed"), ("expired", "Expired")],
        default="active", required=True)

    def action_release(self):
        self.write({"state": "released"})
