document.addEventListener("DOMContentLoaded", () => {
    if (document.body.dataset.page !== "alerts") {
        return;
    }

    const filterForm = document.getElementById("alerts-filter-form");
    const searchInput = document.getElementById("filter-search");
    const statusSelect = document.getElementById("filter-status");
    const severitySelect = document.getElementById("filter-severity");
    const vehicleSelect = document.getElementById("filter-vehicle");
    const resetButton = document.getElementById("reset-filters-button");
    const refreshButton = document.getElementById("alerts-refresh-button");
    const tableBody = document.getElementById("alerts-table-body");
    const alertsCount = document.getElementById("alerts-count");
    const notice = document.getElementById("alerts-notice");

    const kpiTotal = document.getElementById("alerts-kpi-total");
    const kpiCritical = document.getElementById("alerts-kpi-critical");
    const kpiWarning = document.getElementById("alerts-kpi-warning");
    const kpiResolved = document.getElementById("alerts-kpi-resolved");

    if (!tableBody || !filterForm) {
        return;
    }

    filterForm.addEventListener("submit", (event) => {
        event.preventDefault();
        loadAlerts();
    });

    statusSelect?.addEventListener("change", () => {
        loadAlerts();
    });

    severitySelect?.addEventListener("change", () => {
        loadAlerts();
    });

    vehicleSelect?.addEventListener("change", () => {
        loadAlerts();
    });

    resetButton?.addEventListener("click", () => {
        if (searchInput) {
            searchInput.value = "";
        }
        if (statusSelect) {
            statusSelect.value = "";
        }
        if (severitySelect) {
            severitySelect.value = "";
        }
        if (vehicleSelect) {
            vehicleSelect.value = "";
        }
        loadAlerts();
    });

    refreshButton?.addEventListener("click", () => {
        let isLoadingAlerts = false;
    loadVehicleOptions().then(() => loadAlerts(true));
    // Auto-refresh alerts every 4 seconds so newly detected faults appear live.
    setInterval(() => loadAlerts(false), 4000);
    });

    tableBody.addEventListener("click", async (event) => {
        const resolveBtn = event.target.closest("[data-action='resolve']");
        if (!resolveBtn) {
            return;
        }
        await resolveAlert(resolveBtn.dataset.alertId, resolveBtn);
    });

    let isLoadingAlerts = false;
    loadVehicleOptions().then(() => loadAlerts(true));
    // Auto-refresh alerts every 4 seconds so newly detected faults appear live.
    setInterval(() => loadAlerts(false), 4000);

    async function loadVehicleOptions() {
        if (!vehicleSelect) {
            return;
        }
        // Drivers only see their own assigned vehicle alerts; skip fleet roster lookup.
        if (document.body.dataset.userRole === "driver") {
            const label = vehicleSelect.closest("label");
            if (label) {
                label.style.display = "none";
            }
            return;
        }
        const selected = vehicleSelect.value;
        try {
            const response = await fetch("/api/vehicles");
            const payload = await readJson(response);
            if (!response.ok || !Array.isArray(payload.vehicles)) {
                return;
            }
            const options = payload.vehicles.map((vehicle) => {
                const id = escapeHtml(vehicle.vehicle_id);
                const model = escapeHtml(vehicle.vehicle_model || "");
                return `<option value="${id}">${id}${model ? ` · ${model}` : ""}</option>`;
            });
            vehicleSelect.innerHTML = '<option value="">All vehicles</option>' + options.join("");
            if (selected) {
                vehicleSelect.value = selected;
            }
        } catch (_error) {
            // Keep existing dropdown options if vehicle list request temporarily fails.
        }
    }

    async function loadAlerts(showBusy = true) {
        if (isLoadingAlerts) {
            return;
        }
        isLoadingAlerts = true;
        if (showBusy && refreshButton) {
            refreshButton.disabled = true;
            refreshButton.textContent = "Refreshing…";
        }

        const params = new URLSearchParams();
        const searchValue = searchInput?.value.trim() || "";
        const statusValue = statusSelect?.value.trim() || "";
        const severityValue = severitySelect?.value.trim() || "";
        const vehicleValue = document.body.dataset.userRole === "driver"
            ? ""
            : (vehicleSelect?.value.trim() || "");
        if (searchValue) {
            params.set("search", searchValue);
        }
        if (statusValue) {
            params.set("status", statusValue);
        }
        if (severityValue) {
            params.set("severity", severityValue);
        }
        if (vehicleValue) {
            params.set("vehicle_id", vehicleValue);
        }

        const url = params.toString() ? `/api/alerts?${params.toString()}` : "/api/alerts";

        try {
            const response = await fetch(url);
            if (handleUnauthorized(response)) {
                return;
            }
            const payload = await readJson(response);
            if (!response.ok || !Array.isArray(payload.alerts)) {
                throw new Error(payload.message || "Could not load alerts.");
            }
            renderSummary(payload.alerts);
            renderAlerts(payload.alerts);
            hideNotice(notice);
        } catch (error) {
            alertsCount.textContent = "Could not load alerts.";
            tableBody.innerHTML = '<tr><td colspan="7" class="table-empty">Failed to load alerts. Click Refresh Alerts to retry.</td></tr>';
            showNotice(notice, error.message || "Could not retrieve alerts from the server.", "error");
        } finally {
            isLoadingAlerts = false;
            if (showBusy && refreshButton) {
                refreshButton.disabled = false;
                refreshButton.textContent = "Refresh Alerts";
            }
        }
    }

    function renderSummary(alerts) {
        let openCritical = 0;
        let openWarning = 0;
        let resolvedCount = 0;

        for (const alert of alerts) {
            const status = String(alert.status || "").trim().toLowerCase();
            const severity = String(alert.severity || "").trim().toLowerCase();
            if (status === "resolved") {
                resolvedCount += 1;
            } else if (severity === "critical") {
                openCritical += 1;
            } else {
                openWarning += 1;
            }
        }

        kpiTotal.textContent = String(alerts.length);
        kpiCritical.textContent = String(openCritical);
        kpiWarning.textContent = String(openWarning);
        kpiResolved.textContent = String(resolvedCount);
    }

    function renderAlerts(alerts) {
        const count = alerts.length;
        alertsCount.textContent = count === 1 ? "1 alert found." : `${count} alerts found.`;

        if (count === 0) {
            tableBody.innerHTML = '<tr><td colspan="7" class="table-empty">No alerts match the selected filters.</td></tr>';
            return;
        }

        tableBody.innerHTML = alerts.map((alert) => {
            const statusText = alert.status || "Open";
            const statusKey = statusText.toLowerCase() === "resolved" ? "resolved" : "open";
            const severityText = alert.severity || "Warning";
            const sevLower = severityText.toLowerCase();
            const severityKey = sevLower === "critical" ? "critical" : sevLower === "info" ? "cyan" : "warning";
            const actionHtml = statusKey === "open"
                ? (canWriteFleet()
                    ? `<button class="btn btn-resolve btn-sm" type="button" data-action="resolve" data-alert-id="${escapeHtml(alert.id)}">Resolve</button>`
                    : '<span class="muted">View only</span>')
                : '<span class="resolved-label">Closed</span>';

            return `
                <tr>
                    <td>
                        <a class="auth-link mono" href="/vehicles/${encodeURIComponent(alert.vehicle_id)}"><strong>${escapeHtml(alert.vehicle_id)}</strong></a>
                        ${alert.vehicle_model ? `<div class="muted" style="font-size:0.78rem;">${escapeHtml(alert.vehicle_model)}</div>` : ""}
                    </td>
                    <td class="fault-title">${escapeHtml(formatFaultType(alert.alert_type))}</td>
                    <td><span class="status-pill is-${severityKey}">${escapeHtml(severityText)}</span></td>
                    <td>${escapeHtml(alert.message || "—")}</td>
                    <td>${escapeHtml(formatTimestamp(alert.created_at))}</td>
                    <td><span class="status-pill is-${statusKey}">${escapeHtml(statusText)}</span></td>
                    <td>${actionHtml}</td>
                </tr>
            `;
        }).join("");
    }

    async function resolveAlert(alertId, button) {
        if (!alertId) {
            return;
        }
        button.disabled = true;
        button.textContent = "Resolving…";

        try {
            const response = await fetch(`/api/alerts/${encodeURIComponent(alertId)}/resolve`, {
                method: "POST",
                headers: {
                    "X-CSRF-Token": getCsrfToken(),
                },
            });
            if (handleUnauthorized(response)) {
                return;
            }
            const payload = await readJson(response);
            if (!response.ok) {
                throw new Error(payload.message || "Could not resolve alert.");
            }
            showNotice(notice, payload.message || `Alert #${alertId} resolved.`, "success");
            await loadAlerts();
        } catch (error) {
            showNotice(notice, error.message || "Failed to resolve alert.", "error");
            button.disabled = false;
            button.textContent = "Resolve";
        }
    }
});
