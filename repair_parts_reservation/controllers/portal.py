"""Customer portal: view a repair quote and accept it.

Acceptance triggers the temporary parts reservation. Access is checked
with the portal.mixin access token, the same mechanism Odoo uses for
sales orders. NOT yet run inside a real Odoo (prototype).
"""
from odoo import http
from odoo.exceptions import AccessError, MissingError
from odoo.http import request


class RepairPortal(http.Controller):
    def _get_repair(self, repair_id, access_token=None):
        repair = request.env["repair.order"].browse(repair_id)
        try:
            repair.check_access_rights("read")
            repair.check_access_rule("read")
        except (AccessError, MissingError):
            if not access_token or not repair._portal_ensure_token(access_token):
                raise
        return repair

    @http.route(["/my/repair/<int:repair_id>"], type="http",
                auth="public", website=True)
    def portal_repair(self, repair_id, access_token=None, **kw):
        try:
            repair = self._get_repair(repair_id, access_token)
        except (AccessError, MissingError):
            return request.redirect("/my")
        return request.render(
            "repair_parts_reservation.portal_repair_page",
            {"repair": repair, "access_token": access_token})

    @http.route(["/my/repair/<int:repair_id>/accept"], type="http",
                auth="public", website=True, methods=["POST"], csrf=True)
    def portal_repair_accept(self, repair_id, access_token=None, **kw):
        try:
            repair = self._get_repair(repair_id, access_token)
        except (AccessError, MissingError):
            return request.redirect("/my")
        repair.sudo().action_portal_accept()
        return request.redirect(
            "/my/repair/%s?access_token=%s" % (repair_id, access_token or ""))
