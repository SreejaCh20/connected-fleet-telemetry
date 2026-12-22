document.addEventListener("DOMContentLoaded", () => {
    if (document.body.dataset.page !== "driver_dashboard") {
        return;
    }

    const refreshBtn = document.getElementById("drv-refresh-btn");
    const notice = document.getElementById("drv-notice");
    const subtitle = document.getElementById("drv-subtitle");
    const updatedLabel = document.getElementById("drv-updated");
    const liveBadge = document.getElementById("drv-live-badge");
    const liveText = document.getElementById("drv-live-text");

    const unassignedCard = document.getElementById("drv-unassigned-card");
    const unassignedMsg = document.getElementById("drv-unassigned-msg");
    const contentWrap = document.getElementById("drv-content");

    const STALE_AFTER_MS = 45000;
    const MAX_HISTORY_POINTS = 30;
    let isFetching = false;
    let lastSeenId = null;
    let lastNewWallTime = 0;
    let driverHistoryPoints = [];

    refreshBtn?.addEventListener("click", () => loadDriverVehicle(true));

    loadDriverVehicle(true);
    // Automatically refresh Driver telemetry every 3 seconds without manual reload.
    setInterval(() => loadDriverVehicle(false), 3000);

    async function loadDriverVehicle(isManual) {
        if (isFetching) {
            return;
        }
        isFetching = true;
        if (isManual && refreshBtn) {
            refreshBtn.disabled = true;
            refreshBtn.textContent = "Refreshing…";
        }

        try {
            const response = await fetch("/api/driver/my-vehicle");
            if (handleUnauthorized(response)) {
                return;
            }
            const data = await readJson(response);
            if (!response.ok) {
                throw new Error(data.message || "Could not load your vehicle data.");
            }

            if (!data.assigned) {
                contentWrap.hidden = true;
                unassignedCard.hidden = false;
                unassignedMsg.textContent =
                    data.message || "Your vehicle has not been assigned yet. Please contact your administrator.";
                subtitle.textContent = "Waiting for an administrator to assign your vehicle.";
                setBadge("is-nodata", "UNASSIGNED");
                updatedLabel.textContent = `Checked ${new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" })}`;
                hideNotice(notice);
                return;
            }

            unassignedCard.hidden = true;
            contentWrap.hidden = false;

            const vehicle = data.vehicle || {};
            const health = data.health || {};
            const history = Array.isArray(data.telemetry_history) ? data.telemetry_history : [];
            const alerts = Array.isArray(data.alerts) ? data.alerts : [];
            const t = health.telemetry || {};

            updateLiveBadge(data.latest_telemetry_id, data.latest_telemetry_at);
            subtitle.textContent = `Live telemetry and maintenance status for ${vehicle.vehicle_id}.`;
            updatedLabel.textContent = `Polled ${new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" })}`;

            document.getElementById("drv-vehicle-id").textContent = vehicle.vehicle_id || "—";
            document.getElementById("drv-vehicle-model").textContent = vehicle.vehicle_model || "Assigned Vehicle";
            document.getElementById("drv-vehicle-meta").textContent = [
                vehicle.manufacturer,
                vehicle.vehicle_type,
                vehicle.registration_number,
                vehicle.fuel_type,
            ].filter(Boolean).join(" · ") || "Active fleet vehicle";
            document.getElementById("drv-last-reading").textContent = t.recorded_at
                ? `Latest telemetry: ${formatTimestamp(t.recorded_at)}`
                : "No telemetry recorded yet.";

            const hasScore = typeof health.health_score === "number" && Number.isFinite(health.health_score);
            const scoreRing = document.getElementById("drv-score-ring");
            document.getElementById("drv-score").textContent = hasScore ? health.health_score.toFixed(1) : "—";
            scoreRing.style.setProperty("--ring-pct", hasScore ? String(Math.min(Math.max(health.health_score, 0), 100)) : "0");
            const ringColor = health.status === "Critical" ? "#E46B62" : health.status === "Warning" ? "#E5B45B" : hasScore ? "#56B88A" : "#666D67";
            scoreRing.style.setProperty("--ring-color", ringColor);

            const statusKey = normalizeStatus(health.status);
            const pill = document.getElementById("drv-health-pill");
            pill.textContent = statusKey === "unknown" ? "No Telemetry" : health.status;
            pill.className = `status-pill is-${statusKey}`;

            document.getElementById("drv-temp").textContent = formatMetric(t.engine_temperature, "°C", 1);
            document.getElementById("drv-engine-health").textContent = formatMetric(t.engine_health, "%", 2);
            document.getElementById("drv-voltage").textContent = formatMetric(t.battery_voltage, "V", 2);
            document.getElementById("drv-usage").textContent = formatMetric(t.usage_hours, "h", 3);

            const incomingOrdered = [...history].reverse();
            driverHistoryPoints = window.FleetCharts?.mergeHistory(driverHistoryPoints, incomingOrdered, {
                maxPoints: MAX_HISTORY_POINTS,
            }) || incomingOrdered;
            const vehicleTag = vehicle.vehicle_id || "My Vehicle";
            const labelFn = (ts) => (window.FleetCharts?.shortTimestamp ? window.FleetCharts.shortTimestamp(ts) : "");
            window.FleetCharts?.renderLineChart(
                document.getElementById("drv-chart-temp"),
                driverHistoryPoints.map((r) => ({ value: r.engine_temperature, label: labelFn(r.recorded_at), ts: r.recorded_at })),
                { seriesName: `Temp · ${vehicleTag}`, unit: "°C", color: "#E46B62", decimals: 1, emptyText: "Waiting for telemetry history." }
            );
            window.FleetCharts?.renderLineChart(
                document.getElementById("drv-chart-voltage"),
                driverHistoryPoints.map((r) => ({ value: r.battery_voltage, label: labelFn(r.recorded_at), ts: r.recorded_at })),
                { seriesName: `Voltage · ${vehicleTag}`, unit: "V", color: "#E9D5B5", decimals: 2, emptyText: "Waiting for telemetry history." }
            );
            window.FleetCharts?.renderLineChart(
                document.getElementById("drv-chart-engine"),
                driverHistoryPoints.map((r) => ({ value: r.engine_health, label: labelFn(r.recorded_at), ts: r.recorded_at })),
                { seriesName: `Engine · ${vehicleTag}`, unit: "%", color: "#C77D45", decimals: 1, minValue: 0, maxValue: 100, emptyText: "Waiting for telemetry history." }
            );

            const faults = Array.isArray(health.faults) ? health.faults : [];
            document.getElementById("drv-faults").innerHTML = faults.length > 0
                ? faults.map((f) => {
                    const sev = normalizeStatus(f.severity);
                    return `
                        <div class="fault-item is-${sev}">
                            <span class="status-pill is-${sev}">${escapeHtml(f.severity)}</span>
                            <div class="fault-text">
                                <span class="fault-title">${escapeHtml(formatFaultType(f.fault_type))}</span>
                                <span class="fault-desc">${escapeHtml(f.message)}</span>
                            </div>
                        </div>
                    `;
                }).join("")
                : `<div class="fault-item"><span class="status-pill is-healthy">Clear</span><div class="fault-text"><span class="fault-title">No active faults</span><span class="fault-desc">${escapeHtml(health.error || "Your assigned vehicle is operating normally.")}</span></div></div>`;

            document.getElementById("drv-recommendation").textContent =
                health.recommendation || "Continue safe driving and routine monitoring.";

            document.getElementById("drv-alerts-body").innerHTML = alerts.length > 0
                ? alerts.map((a) => `
                    <tr>
                        <td class="fault-title">${escapeHtml(formatFaultType(a.alert_type))}</td>
                        <td><span class="status-pill is-${normalizeStatus(a.severity)}">${escapeHtml(a.severity)}</span></td>
                        <td>${escapeHtml(a.message)}</td>
                        <td><span class="status-pill is-${normalizeStatus(a.status)}">${escapeHtml(a.status)}</span></td>
                        <td>${escapeHtml(formatTimestamp(a.created_at))}</td>
                    </tr>
                `).join("")
                : '<tr><td colspan="5" class="table-empty">No alerts for your vehicle.</td></tr>';

            hideNotice(notice);
        } catch (error) {
            setBadge("is-nodata", "OFFLINE");
            showNotice(notice, error.message || "Failed to refresh vehicle data.", "error");
        } finally {
            isFetching = false;
            if (isManual && refreshBtn) {
                refreshBtn.disabled = false;
                refreshBtn.textContent = "Refresh";
            }
        }
    }

    function updateLiveBadge(latestId, latestAt) {
        if (latestId == null) {
            setBadge("is-nodata", "NO DATA");
            return;
        }
        const now = Date.now();
        const normalized = latestAt ? (String(latestAt).includes("T") ? String(latestAt) : `${String(latestAt).replace(" ", "T")}Z`) : "";
        const ageMs = normalized ? Math.max(now - Date.parse(normalized), 0) : Infinity;

        if (lastSeenId === null) {
            lastSeenId = latestId;
            if (ageMs < STALE_AFTER_MS) {
                lastNewWallTime = now;
                setBadge("is-live", "LIVE");
            } else {
                setBadge("is-paused", "PAUSED");
            }
            return;
        }
        if (latestId > lastSeenId) {
            lastSeenId = latestId;
            lastNewWallTime = now;
            setBadge("is-live", "LIVE");
            return;
        }
        setBadge(now - lastNewWallTime < STALE_AFTER_MS || ageMs < STALE_AFTER_MS ? "is-live" : "is-paused",
            now - lastNewWallTime < STALE_AFTER_MS || ageMs < STALE_AFTER_MS ? "LIVE" : "PAUSED");
    }

    function setBadge(cls, text) {
        if (liveBadge) liveBadge.className = `live-badge ${cls}`;
        if (liveText) liveText.textContent = text;
    }
});
