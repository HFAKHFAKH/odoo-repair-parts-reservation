/** @odoo-module **/
// Small OWL banner shown on the repair list when orders are late/at risk.
// PROTOTYPE: written from the Odoo 17 OWL docs, not run in a real Odoo.
import { Component, useState, onWillStart } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";

export class RepairAlertBanner extends Component {
    static template = "repair_parts_reservation.AlertBanner";
    static props = {};

    setup() {
        this.orm = useService("orm");
        this.state = useState({ lateCount: 0, atRiskCount: 0 });
        onWillStart(async () => {
            this.state.lateCount = await this.orm.searchCount(
                "repair.order",
                [["alert_level", "in", ["late", "critical"]]]
            );
            this.state.atRiskCount = await this.orm.searchCount(
                "repair.order",
                [["alert_level", "=", "at_risk"]]
            );
        });
    }
}

registry.category("view_widgets").add("repair_alert_banner", {
    component: RepairAlertBanner,
});
