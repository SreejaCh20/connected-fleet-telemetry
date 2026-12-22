document.addEventListener("DOMContentLoaded", () => {
    const page = document.body.dataset.page || "";
    if (page === "vehicle_add") {
        initAddVehiclePage();
    } else if (page === "vehicle_detail") {
        initVehicleDetailPage();
    } else if (page === "reports") {
        initReportsPage();
    } else if (page === "simulation") {
        initSimulationPage();
    }
});

/* ---------------------------------------------------------------------------
 * Add Vehicle Page (/vehicles/add)
 * ------------------------------------------------------------------------ */

function initAddVehiclePage() {
    const form = document.getElementById("add-vehicle-form");
    const notice = document.getElementById("add-vehicle-notice");
    const submitBtn = document.getElementById("av-submit-button");
    if (!form) {
        return;
    }

    form.addEventListener("submit", async (event) => {
        event.preventDefault();
        const payload = {
            vehicle_id: document.getElementById("av-vehicle-id").value.trim(),
            vehicle_model: document.getElementById("av-vehicle-model").value.trim(),
            manufacturer: document.getElementById("av-manufacturer").value.trim(),
            registration_number: document.getElementById("av-registration-number").value.trim(),
            vehicle_type: document.getElementById("av-vehicle-type").value,
            fuel_type: document.getElementById("av-fuel-type").value,
            manufacturing_year: document.getElementById("av-manufacturing-year").value.trim(),
            status: document.getElementById("av-status").value,
            description: document.getElementById("av-description").value.trim(),
        };

        if (!payload.vehicle_id || !payload.vehicle_model) {
            showNotice(notice, "Vehicle ID and Vehicle Name / Model are required.", "error");
            return;
        }

        submitBtn.disabled = true;
        submitBtn.textContent = "Registering…";
        try {
            const response = await fetch("/api/vehicles", {
                method: "POST",
                headers: {
                    "Content-Type": "application/json",
                    "X-CSRF-Token": getCsrfToken(),
                },
                body: JSON.stringify(payload),
            });
            if (handleUnauthorized(response)) {
                return;
            }
            const data = await readJson(response);
            if (!response.ok) {
                throw new Error(data.message || "Could not register vehicle.");
            }
            showNotice(notice, `Vehicle ${data.vehicle.vehicle_id} registered successfully! Redirecting…`, "success");
            form.reset();
            setTimeout(() => {
                window.location.href = `/vehicles/${encodeURIComponent(data.vehicle.vehicle_id)}`;
            }, 600);
        } catch (error) {
            showNotice(notice, error.message || "Registration failed.", "error");
        } finally {
            submitBtn.disabled = false;
            submitBtn.textContent = "Register Vehicle";
        }
    });
}

/* ---------------------------------------------------------------------------
 * Vehicle Details Page (/vehicles/<vehicle_id>)
 * ------------------------------------------------------------------------ */

function initVehicleDetailPage() {
    const vehicleId = document.body.dataset.vehicleId;
    if (!vehicleId) {
        return;
    }

    const notice = document.getElementById("vd-notice");
    const editForm = document.getElementById("vd-edit-form");
    const toggleBtn = document.getElementById("vd-toggle-status-button");
    const evaluateBtn = document.getElementById("vd-evaluate-button");
    const saveBtn = document.getElementById("vd-save-button");

    const MAX_HISTORY_POINTS = 30;
    let currentStatus = "Active";
    let isDetailLoading = false;
    let formDirty = false;
    let detailHistoryPoints = [];
    editForm?.addEventListener("input", () => {
        formDirty = true;
    });

    editForm?.addEventListener("submit", async (event) => {
        event.preventDefault();
        saveBtn.disabled = true;
        saveBtn.textContent = "Saving…";
        try {
            const response = await fetch(`/api/vehicles/${encodeURIComponent(vehicleId)}`, {
                method: "PUT",
                headers: {
                    "Content-Type": "application/json",
                    "X-CSRF-Token": getCsrfToken(),
                },
                body: JSON.stringify({
                    vehicle_model: document.getElementById("vd-model").value.trim(),
                    manufacturer: document.getElementById("vd-manufacturer").value.trim(),
                    registration_number: document.getElementById("vd-reg").value.trim(),
                    vehicle_type: document.getElementById("vd-type").value.trim(),
                    fuel_type: document.getElementById("vd-fuel").value.trim(),
                    manufacturing_year: document.getElementById("vd-year").value.trim(),
                    description: document.getElementById("vd-description").value.trim(),
                }),
            });
            if (handleUnauthorized(response)) {
                return;
            }
            const data = await readJson(response);
            if (!response.ok) {
                throw new Error(data.message || "Update failed.");
            }
            showNotice(notice, "Vehicle details updated successfully.", "success");
            formDirty = false;
            await loadVehicleDetails();
        } catch (error) {
            showNotice(notice, error.message || "Could not update vehicle.", "error");
        } finally {
            saveBtn.disabled = false;
            saveBtn.textContent = "Save Changes";
        }
    });

    toggleBtn?.addEventListener("click", async () => {
        const nextStatus = currentStatus === "Active" ? "Inactive" : "Active";
        toggleBtn.disabled = true;
        try {
            const response = await fetch(`/api/vehicles/${encodeURIComponent(vehicleId)}/status`, {
                method: "POST",
                headers: {
                    "Content-Type": "application/json",
                    "X-CSRF-Token": getCsrfToken(),
                },
                body: JSON.stringify({ status: nextStatus }),
            });
            if (handleUnauthorized(response)) {
                return;
            }
            const data = await readJson(response);
            if (!response.ok) {
                throw new Error(data.message || "Could not change status.");
            }
            showNotice(notice, data.message || `Vehicle status set to ${nextStatus}.`, "success");
            await loadVehicleDetails();
        } catch (error) {
            showNotice(notice, error.message || "Status update failed.", "error");
        } finally {
            toggleBtn.disabled = false;
        }
    });

    evaluateBtn?.addEventListener("click", async () => {
        evaluateBtn.disabled = true;
        evaluateBtn.textContent = "Evaluating…";
        try {
            const response = await fetch(`/api/vehicles/${encodeURIComponent(vehicleId)}/evaluate`, {
                method: "POST",
                headers: {
                    "Content-Type": "application/json",
                    "X-CSRF-Token": getCsrfToken(),
                },
                body: JSON.stringify({ save_health_score: true, generate_alerts: true }),
            });
            if (handleUnauthorized(response)) {
                return;
            }
            const data = await readJson(response);
            if (!response.ok) {
                throw new Error(data.message || "Evaluation failed.");
            }
            showNotice(
                notice,
                `Evaluation saved (score: ${data.health?.health_score ?? "—"}), ${data.alerts_created_count || 0} new alert(s) created.`,
                "success"
            );
            await loadVehicleDetails();
        } catch (error) {
            showNotice(notice, error.message || "Evaluation failed.", "error");
        } finally {
            evaluateBtn.disabled = false;
            evaluateBtn.textContent = "Evaluate & Sync Alerts";
        }
    });

    loadVehicleDetails();
    // Auto-refresh live telemetry, charts, health score, and alerts every 3 seconds.
    setInterval(loadVehicleDetails, 3000);

    async function loadVehicleDetails() {
        if (isDetailLoading) {
            return;
        }
        isDetailLoading = true;
        try {
            const [vehicleRes, healthRes, telemetryRes, alertsRes] = await Promise.all([
                fetch(`/api/vehicles/${encodeURIComponent(vehicleId)}`),
                fetch(`/api/vehicles/${encodeURIComponent(vehicleId)}/health`),
                fetch(`/api/vehicles/${encodeURIComponent(vehicleId)}/telemetry?limit=${MAX_HISTORY_POINTS}`),
                fetch(`/api/alerts?vehicle_id=${encodeURIComponent(vehicleId)}`),
            ]);

            if ([vehicleRes, healthRes, telemetryRes, alertsRes].some(handleUnauthorized)) {
                return;
            }
            if (vehicleRes.status === 404) {
                showNotice(notice, `Vehicle '${vehicleId}' was not found.`, "error");
                document.getElementById("vd-subheading").textContent = "Not found";
                return;
            }

            const [vehicleData, healthData, telemetryData, alertsData] = await Promise.all([
                readJson(vehicleRes),
                readJson(healthRes),
                readJson(telemetryRes),
                readJson(alertsRes),
            ]);

            const vehicle = vehicleData.vehicle || {};
            const health = healthData.health || {};
            const history = Array.isArray(telemetryData.telemetry) ? telemetryData.telemetry : [];
            const alerts = Array.isArray(alertsData.alerts) ? alertsData.alerts : [];

            currentStatus = vehicle.status || "Active";
            document.getElementById("vd-heading").textContent = `${vehicle.vehicle_id} · ${vehicle.vehicle_model || ""}`;
            document.getElementById("vd-subheading").textContent = [
                vehicle.manufacturer,
                vehicle.vehicle_type,
                vehicle.registration_number,
                vehicle.manufacturing_year,
            ].filter(Boolean).join(" · ") || "Registered fleet vehicle";

            const pill = document.getElementById("vd-active-pill");
            pill.textContent = currentStatus;
            pill.className = `status-pill ${currentStatus === "Active" ? "is-active" : "is-inactive"}`;

            if (toggleBtn) {
                toggleBtn.disabled = false;
                toggleBtn.textContent = currentStatus === "Active" ? "Deactivate Vehicle" : "Activate Vehicle";
                toggleBtn.className = `btn btn-sm ${currentStatus === "Active" ? "btn-deactivate" : "btn-resolve"}`;
            }
            if (evaluateBtn) {
                evaluateBtn.disabled = false;
            }

            if (!formDirty) {
                document.getElementById("vd-model").value = vehicle.vehicle_model || "";
                document.getElementById("vd-manufacturer").value = vehicle.manufacturer || "";
                document.getElementById("vd-reg").value = vehicle.registration_number || "";
                document.getElementById("vd-type").value = vehicle.vehicle_type || "";
                document.getElementById("vd-fuel").value = vehicle.fuel_type || "";
                document.getElementById("vd-year").value = vehicle.manufacturing_year || "";
                document.getElementById("vd-description").value = vehicle.description || "";
            }
            if (!canWriteFleet() && editForm) {
                editForm.querySelectorAll("input, textarea, select").forEach((el) => {
                    el.disabled = true;
                });
            }

            const t = health.telemetry || {};
            const hasScore = typeof health.health_score === "number" && Number.isFinite(health.health_score);
            document.getElementById("vd-score").textContent = hasScore ? health.health_score.toFixed(1) : "—";
            const scoreRing = document.getElementById("vd-score-ring");
            if (scoreRing) {
                scoreRing.style.setProperty("--ring-pct", hasScore ? String(Math.min(Math.max(health.health_score, 0), 100)) : "0");
                const ringColor = health.status === "Critical" ? "#E46B62" : health.status === "Warning" ? "#E5B45B" : hasScore ? "#56B88A" : "#666D67";
                scoreRing.style.setProperty("--ring-color", ringColor);
            }
            document.getElementById("vd-health-status").textContent = health.status === "Unknown" ? "No Telemetry" : (health.status || "No Telemetry");
            const lastReadEl = document.getElementById("vd-last-reading");
            if (lastReadEl) {
                lastReadEl.textContent = t.recorded_at ? `Latest telemetry: ${formatTimestamp(t.recorded_at)}` : "No telemetry recorded yet.";
            }
            document.getElementById("vd-temp").textContent = formatMetric(t.engine_temperature, "°C", 1);
            const engHealthEl = document.getElementById("vd-engine-health");
            if (engHealthEl) {
                engHealthEl.textContent = formatMetric(t.engine_health, "%", 2);
            }
            document.getElementById("vd-voltage").textContent = formatMetric(t.battery_voltage, "V", 2);
            document.getElementById("vd-usage").textContent = formatMetric(t.usage_hours, "h", 2);
            document.getElementById("vd-recommendation").textContent = health.recommendation || "No recommendation available.";

            const faults = Array.isArray(health.faults) ? health.faults : [];
            document.getElementById("vd-faults-list").innerHTML = faults.length > 0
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
                : `<div class="fault-item"><span class="status-pill is-healthy">Clear</span><div class="fault-text"><span class="fault-title">No active faults</span><span class="fault-desc">${escapeHtml(health.error || "All monitored sensors are within healthy ranges.")}</span></div></div>`;

            // Append unseen readings in chronological order (deduped by ID/timestamp).
            const incomingOrdered = [...history].reverse();
            detailHistoryPoints = window.FleetCharts?.mergeHistory(detailHistoryPoints, incomingOrdered, {
                maxPoints: MAX_HISTORY_POINTS,
            }) || incomingOrdered;
            const toLabel = (ts) => (window.FleetCharts?.shortTimestamp ? window.FleetCharts.shortTimestamp(ts) : (ts ? String(ts).slice(11, 16) : ""));
            window.FleetCharts?.renderLineChart(
                document.getElementById("vd-chart-temp"),
                detailHistoryPoints.map((r) => ({ value: r.engine_temperature, label: toLabel(r.recorded_at), ts: r.recorded_at })),
                { seriesName: `Temp · ${vehicleId}`, unit: "°C", color: "#E46B62", decimals: 1, ariaLabel: "Temperature history", emptyText: "Waiting for telemetry history." }
            );
            window.FleetCharts?.renderLineChart(
                document.getElementById("vd-chart-voltage"),
                detailHistoryPoints.map((r) => ({ value: r.battery_voltage, label: toLabel(r.recorded_at), ts: r.recorded_at })),
                { seriesName: `Voltage · ${vehicleId}`, unit: "V", color: "#E9D5B5", decimals: 2, ariaLabel: "Battery voltage history", emptyText: "Waiting for telemetry history." }
            );
            window.FleetCharts?.renderLineChart(
                document.getElementById("vd-chart-engine"),
                detailHistoryPoints.map((r) => ({ value: r.engine_health, label: toLabel(r.recorded_at), ts: r.recorded_at })),
                { seriesName: `Engine · ${vehicleId}`, unit: "%", color: "#C77D45", decimals: 1, minValue: 0, maxValue: 100, ariaLabel: "Engine health history", emptyText: "Waiting for telemetry history." }
            );

            document.getElementById("vd-telemetry-body").innerHTML = history.length > 0
                ? history.map((row) => `
                    <tr>
                        <td>${escapeHtml(formatTimestamp(row.recorded_at))}</td>
                        <td class="tabular">${escapeHtml(formatMetric(row.engine_temperature, "°C", 1))}</td>
                        <td class="tabular">${escapeHtml(formatMetric(row.engine_health, "%", 2))}</td>
                        <td class="tabular">${escapeHtml(formatMetric(row.battery_voltage, "V", 2))}</td>
                        <td class="tabular">${escapeHtml(formatMetric(row.usage_hours, "h", 3))}</td>
                    </tr>
                `).join("")
                : '<tr><td colspan="5" class="table-empty">No telemetry recorded yet.</td></tr>';

            document.getElementById("vd-alerts-body").innerHTML = alerts.length > 0
                ? alerts.map((a) => `
                    <tr>
                        <td class="fault-title">${escapeHtml(formatFaultType(a.alert_type))}</td>
                        <td><span class="status-pill is-${normalizeStatus(a.severity)}">${escapeHtml(a.severity)}</span></td>
                        <td><span class="status-pill is-${normalizeStatus(a.status)}">${escapeHtml(a.status)}</span></td>
                        <td>${escapeHtml(formatTimestamp(a.created_at))}</td>
                    </tr>
                `).join("")
                : '<tr><td colspan="4" class="table-empty">No alerts recorded for this vehicle.</td></tr>';
        } catch (_error) {
            showNotice(notice, "Failed to load vehicle details.", "error");
        } finally {
            isDetailLoading = false;
        }
    }
}

/* ---------------------------------------------------------------------------
 * Reports & Analytics Page (/reports)
 * ------------------------------------------------------------------------ */

function initReportsPage() {
    const notice = document.getElementById("reports-notice");
    loadReports();

    async function loadReports() {
        try {
            const response = await fetch("/api/reports");
            if (handleUnauthorized(response)) {
                return;
            }
            const data = await readJson(response);
            if (!response.ok) {
                throw new Error(data.message || "Could not load reports.");
            }

            document.getElementById("rp-total").textContent = formatCount(data.total_vehicles);
            document.getElementById("rp-active-hint").textContent = `Active: ${formatCount(data.active_vehicles)}`;
            document.getElementById("rp-healthy").textContent = formatCount(data.healthy_vehicles);
            document.getElementById("rp-warning").textContent = formatCount(data.warning_vehicles);
            document.getElementById("rp-critical").textContent = formatCount(data.critical_vehicles);

            const ts = data.telemetry_summary || {};
            const as = data.alert_summary || {};
            document.getElementById("rp-readings").textContent = formatCount(ts.total_readings);
            document.getElementById("rp-temp-stats").textContent = ts.avg_temperature != null
                ? `${ts.avg_temperature}° / ${ts.max_temperature}°C`
                : "—";
            document.getElementById("rp-volt-stats").textContent = ts.avg_voltage != null
                ? `${ts.avg_voltage}V / ${ts.min_voltage}V`
                : "—";
            document.getElementById("rp-alert-stats").textContent = `${formatCount(as.open)} / ${formatCount(as.resolved)}`;

            window.FleetCharts?.renderDonutChart(
                document.getElementById("rp-health-donut"),
                [
                    { label: "Healthy", value: data.healthy_vehicles || 0, color: "#56B88A" },
                    { label: "Warning", value: data.warning_vehicles || 0, color: "#E5B45B" },
                    { label: "Critical", value: data.critical_vehicles || 0, color: "#E46B62" },
                ],
                { centerLabel: "EVALUATED", ariaLabel: "Fleet health distribution" }
            );

            const allVehicles = Array.isArray(data.vehicles) ? data.vehicles : [];
            window.FleetCharts?.renderBarChart(
                document.getElementById("rp-vehicle-compare"),
                allVehicles.filter((v) => typeof v.health_score === "number").map((v) => ({
                    label: String(v.vehicle_id || "").replace(/^CF-/, ""),
                    tooltipTitle: `${v.vehicle_id} · ${v.vehicle_model || ""}`,
                    subtitle: v.health_status,
                    value: v.health_score,
                    color: v.health_status === "Critical" ? "#E46B62" : v.health_status === "Warning" ? "#E5B45B" : "#56B88A",
                })),
                { unit: "", minValue: 0, maxValue: 100, decimals: 0, emptyText: "No evaluated vehicles yet.", ariaLabel: "Vehicle health comparison" }
            );

            const faultEntries = Object.entries(data.fault_distribution || {}).map(([k, v]) => ({
                label: formatFaultType(k).split(" ")[0],
                tooltipTitle: formatFaultType(k),
                value: v,
                color: k === "thermal_fault" ? "#E46B62" : k === "battery_fault" ? "#E5B45B" : "#C77D45",
            }));
            window.FleetCharts?.renderBarChart(
                document.getElementById("rp-fault-chart"),
                faultEntries,
                { decimals: 0, emptyText: "No active faults detected across the fleet.", ariaLabel: "Fault distribution" }
            );

            renderIssueTable(document.getElementById("rp-critical-body"), data.critical_list || [], "No critical vehicles.");
            renderIssueTable(document.getElementById("rp-warning-body"), data.warning_list || [], "No warning vehicles.");
            hideNotice(notice);
        } catch (error) {
            showNotice(notice, error.message || "Failed to load reports.", "error");
        }
    }

    function renderIssueTable(tbody, list, emptyMsg) {
        tbody.innerHTML = list.length > 0
            ? list.map((v) => `
                <tr>
                    <td><a class="auth-link mono" href="/vehicles/${encodeURIComponent(v.vehicle_id)}">${escapeHtml(v.vehicle_id)}</a> · ${escapeHtml(v.vehicle_model)}</td>
                    <td class="tabular">${v.health_score != null ? v.health_score.toFixed(2) : "—"}</td>
                    <td class="tabular">${v.fault_count}</td>
                </tr>
            `).join("")
            : `<tr><td colspan="3" class="table-empty">${escapeHtml(emptyMsg)}</td></tr>`;
    }
}

/* ---------------------------------------------------------------------------
 * Simulation Management Page (/simulation)
 * ------------------------------------------------------------------------ */

function initSimulationPage() {
    const notice = document.getElementById("sim-notice");
    const statusPill = document.getElementById("sim-status-pill");
    const refreshBtn = document.getElementById("sim-refresh-button");
    const startBtn = document.getElementById("sim-start-button");
    const stopBtn = document.getElementById("sim-stop-button");
    const onceBtn = document.getElementById("sim-once-button");
    const intervalInput = document.getElementById("sim-interval-input");
    const readingsBody = document.getElementById("sim-readings-body");

    refreshBtn?.addEventListener("click", loadStatus);

    startBtn?.addEventListener("click", async () => {
        const interval = Number(intervalInput?.value || 10);
        startBtn.disabled = true;
        try {
            const response = await fetch("/api/simulation/start", {
                method: "POST",
                headers: {
                    "Content-Type": "application/json",
                    "X-CSRF-Token": getCsrfToken(),
                },
                body: JSON.stringify({ interval_seconds: interval }),
            });
            if (handleUnauthorized(response)) {
                return;
            }
            const data = await readJson(response);
            if (!response.ok) {
                throw new Error(data.message || "Could not start simulation.");
            }
            showNotice(notice, data.message || "Simulation started.", data.started === false ? "warning" : "success");
            await loadStatus();
        } catch (error) {
            showNotice(notice, error.message || "Start failed.", "error");
        } finally {
            startBtn.disabled = false;
        }
    });

    stopBtn?.addEventListener("click", async () => {
        stopBtn.disabled = true;
        try {
            const response = await fetch("/api/simulation/stop", {
                method: "POST",
                headers: { "X-CSRF-Token": getCsrfToken() },
            });
            if (handleUnauthorized(response)) {
                return;
            }
            const data = await readJson(response);
            if (!response.ok) {
                throw new Error(data.message || "Could not stop simulation.");
            }
            showNotice(notice, data.message || "Simulation stopped.", "info");
            await loadStatus();
        } catch (error) {
            showNotice(notice, error.message || "Stop failed.", "error");
        } finally {
            stopBtn.disabled = false;
        }
    });

    onceBtn?.addEventListener("click", async () => {
        onceBtn.disabled = true;
        onceBtn.textContent = "Running…";
        try {
            const response = await fetch("/api/simulation/run-once", {
                method: "POST",
                headers: { "X-CSRF-Token": getCsrfToken() },
            });
            if (handleUnauthorized(response)) {
                return;
            }
            const data = await readJson(response);
            if (!response.ok) {
                throw new Error(data.message || "Single cycle failed.");
            }
            showNotice(
                notice,
                `Cycle completed: ${data.stored_count} reading(s) saved, ${data.evaluated_count} vehicle(s) evaluated, ${data.alerts_created} new alert(s).`,
                "success"
            );
            await loadStatus();
        } catch (error) {
            showNotice(notice, error.message || "Single cycle failed.", "error");
        } finally {
            onceBtn.disabled = false;
            onceBtn.textContent = "Run Single Cycle";
        }
    });

    loadStatus();
    setInterval(loadStatus, 5000);

    async function loadStatus() {
        try {
            const response = await fetch("/api/simulation/status");
            if (handleUnauthorized(response)) {
                return;
            }
            const data = await readJson(response);
            if (!response.ok) {
                throw new Error(data.message || "Status unavailable.");
            }

            const running = Boolean(data.running);
            statusPill.textContent = running ? "Running" : "Stopped";
            statusPill.className = `status-pill ${running ? "is-healthy" : "is-inactive"}`;

            document.getElementById("sim-active-count").textContent = formatCount(data.active_vehicle_count);
            document.getElementById("sim-cycles").textContent = formatCount(data.cycles_completed);
            document.getElementById("sim-interval-display").textContent = formatCount(data.interval_seconds);
            document.getElementById("sim-last-stored").textContent = formatCount(data.last_stored_count);
            document.getElementById("sim-last-run").textContent = data.last_run_at ? `Last: ${formatTimestamp(data.last_run_at)}` : "Not run yet";

            if (startBtn) startBtn.disabled = running;
            if (stopBtn) stopBtn.disabled = !running;

            const readings = Array.isArray(data.latest_readings) ? data.latest_readings : [];
            readingsBody.innerHTML = readings.length > 0
                ? readings.map((r) => `
                    <tr>
                        <td><a class="auth-link mono" href="/vehicles/${encodeURIComponent(r.vehicle_id)}">${escapeHtml(r.vehicle_id)}</a></td>
                        <td>${escapeHtml(r.vehicle_model || "—")}</td>
                        <td><span class="status-pill is-cyan">${escapeHtml(r.profile || "—")}</span></td>
                        <td class="tabular">${escapeHtml(formatMetric(r.engine_temperature, "°C", 1))}</td>
                        <td class="tabular">${escapeHtml(formatMetric(r.engine_health, "%", 2))}</td>
                        <td class="tabular">${escapeHtml(formatMetric(r.battery_voltage, "V", 2))}</td>
                        <td class="tabular">${escapeHtml(formatMetric(r.usage_hours, "h", 3))}</td>
                        <td>${escapeHtml(formatTimestamp(r.recorded_at))}</td>
                    </tr>
                `).join("")
                : '<tr><td colspan="8" class="table-empty">No telemetry generated yet. Click Run Single Cycle or Start Simulation.</td></tr>';
        } catch (_error) {
            statusPill.textContent = "Error";
            statusPill.className = "status-pill is-critical";
        }
    }
}
