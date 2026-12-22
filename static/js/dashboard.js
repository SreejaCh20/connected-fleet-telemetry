document.addEventListener("DOMContentLoaded", () => {
    initSidebarToggle();
    const page = document.body.dataset.page || "";
    if (page === "dashboard") {
        initDashboardPage();
        return;
    }
    if (page === "vehicles" || document.getElementById("vehicle-table-body")) {
        initVehiclesPage();
    }
});

function initSidebarToggle() {
    const toggleBtn = document.getElementById("sidebar-toggle");
    const backdrop = document.getElementById("sidebar-backdrop");
    if (!toggleBtn) {
        return;
    }
    const close = () => {
        document.body.classList.remove("sidebar-open");
        toggleBtn.setAttribute("aria-expanded", "false");
    };
    toggleBtn.addEventListener("click", () => {
        const isOpen = document.body.classList.toggle("sidebar-open");
        toggleBtn.setAttribute("aria-expanded", isOpen ? "true" : "false");
    });
    backdrop?.addEventListener("click", close);
    document.addEventListener("keydown", (event) => {
        if (event.key === "Escape" && document.body.classList.contains("sidebar-open")) {
            close();
        }
    });
}

/* ---------------------------------------------------------------------------
 * Fleet Dashboard Page (/)
 * ------------------------------------------------------------------------ */

function initDashboardPage() {
    const refreshButton = document.getElementById("dashboard-refresh-button");
    const notice = document.getElementById("dashboard-notice");
    const updatedLabel = document.getElementById("dashboard-updated");
    const liveBadge = document.getElementById("live-status-badge");
    const liveStatusText = document.getElementById("live-status-text");
    const simIndicator = document.getElementById("sim-indicator-pill");
    const latestTelemetryTime = document.getElementById("latest-telemetry-time");
    const trendVehicleSelect = document.getElementById("trend-vehicle-select");

    const STALE_AFTER_MS = 45000;
    const MAX_TREND_POINTS = 30;
    let isFetching = false;
    let pendingTrendReload = false;
    let lastSeenTelemetryId = null;
    let lastNewDataWallTime = 0;
    let trendHistoryKey = null;
    let trendHistoryPoints = [];
    let previousMetricsByVehicle = new Map();
    const evaluatingVehicles = new Set();
    const evaluationFeedbackByVehicle = new Map();
    let activeModalVehicleId = null;
    let activeModalVehicleModel = "";
    let activeModalRequestSeq = 0;

    // Recent Telemetry modal elements (outside #vehicle-health-grid so 3s polling never destroys them)
    const tmModal = document.getElementById("telemetry-modal");
    const tmTitle = document.getElementById("tm-title");
    const tmSubtitle = document.getElementById("tm-subtitle");
    const tmCountBadge = document.getElementById("tm-count-badge");
    const tmLoading = document.getElementById("tm-loading");
    const tmError = document.getElementById("tm-error");
    const tmErrorText = document.getElementById("tm-error-text");
    const tmEmpty = document.getElementById("tm-empty");
    const tmContent = document.getElementById("tm-content");
    const tmTableBody = document.getElementById("tm-table-body");
    const tmUpdatedLabel = document.getElementById("tm-updated-label");
    const tmRefreshBtn = document.getElementById("tm-refresh-btn");
    const tmRetryBtn = document.getElementById("tm-retry-btn");
    const tmCloseBtn = document.getElementById("tm-close-btn");
    const tmCloseIcon = document.getElementById("tm-close-icon");

    tmCloseBtn?.addEventListener("click", closeTelemetryModal);
    tmCloseIcon?.addEventListener("click", closeTelemetryModal);
    // Close when clicking the dark backdrop outside the dialog, never when clicking inside.
    tmModal?.addEventListener("click", (event) => {
        if (event.target === tmModal) {
            closeTelemetryModal();
        }
    });
    tmModal?.querySelector(".modal-dialog")?.addEventListener("click", (event) => {
        event.stopPropagation();
    });
    tmRefreshBtn?.addEventListener("click", () => {
        if (activeModalVehicleId) {
            fetchModalTelemetry(activeModalVehicleId, activeModalVehicleModel);
        }
    });
    tmRetryBtn?.addEventListener("click", () => {
        if (activeModalVehicleId) {
            fetchModalTelemetry(activeModalVehicleId, activeModalVehicleModel);
        }
    });
    document.addEventListener("keydown", (event) => {
        if (event.key === "Escape" && activeModalVehicleId) {
            closeTelemetryModal();
        }
    });

    trendVehicleSelect?.addEventListener("change", () => {
        // Reset client-side history buffer whenever the selected series changes.
        trendHistoryKey = null;
        trendHistoryPoints = [];
        if (isFetching) {
            pendingTrendReload = true;
            return;
        }
        loadDashboard(false);
    });

    const kpiTotal = document.getElementById("kpi-total");
    const kpiActive = document.getElementById("kpi-active");
    const kpiHealthy = document.getElementById("kpi-healthy");
    const kpiWarning = document.getElementById("kpi-warning");
    const kpiCritical = document.getElementById("kpi-critical");
    const kpiOpenAlerts = document.getElementById("kpi-open-alerts");
    const kpiAvgHealth = document.getElementById("kpi-avg-health");
    const dashboardDateEl = document.getElementById("dashboard-date");
    const awsModePill = document.getElementById("aws-mode-pill");
    const recentAlertsBody = document.getElementById("dashboard-recent-alerts");

    if (dashboardDateEl) {
        dashboardDateEl.textContent = new Date().toLocaleDateString(undefined, {
            weekday: "long",
            year: "numeric",
            month: "long",
            day: "numeric",
        });
    }

    const scoreRing = document.getElementById("fleet-score-ring");
    const avgScoreEl = document.getElementById("fleet-avg-score");
    const statusLabelEl = document.getElementById("fleet-status-label");
    const summarySubtitle = document.getElementById("fleet-summary-subtitle");

    const distHealthy = document.getElementById("dist-healthy");
    const distWarning = document.getElementById("dist-warning");
    const distCritical = document.getElementById("dist-critical");
    const distUnknown = document.getElementById("dist-unknown");

    const liveHealthy = document.getElementById("live-healthy");
    const liveWarning = document.getElementById("live-warning");
    const liveCritical = document.getElementById("live-critical");
    const liveUnknown = document.getElementById("live-unknown");
    const openAlertsCount = document.getElementById("open-alerts-count");

    const cardsSubtitle = document.getElementById("vehicle-cards-subtitle");
    const healthGrid = document.getElementById("vehicle-health-grid");

    if (!healthGrid) {
        return;
    }

    refreshButton?.addEventListener("click", () => {
        loadDashboard(true);
    });

    healthGrid.addEventListener("click", async (event) => {
        const evalBtn = event.target.closest("[data-action='evaluate']");
        if (evalBtn) {
            event.preventDefault();
            event.stopPropagation();
            await evaluateVehicle(evalBtn.dataset.vehicleId, evalBtn);
            return;
        }
        const telemetryBtn = event.target.closest("[data-action='telemetry']");
        if (telemetryBtn) {
            event.preventDefault();
            event.stopPropagation();
            openTelemetryModal(telemetryBtn.dataset.vehicleId, telemetryBtn.dataset.vehicleModel || "");
        }
    });

    loadDashboard(true);
    // Poll SQLite via Flask API every 3 seconds to display simulator updates live.
    setInterval(() => loadDashboard(false), 3000);

    async function loadDashboard(isManual) {
        if (isFetching) {
            return;
        }
        isFetching = true;
        if (isManual && refreshButton) {
            refreshButton.disabled = true;
            refreshButton.textContent = "Refreshing…";
        }

        try {
            const selectedTrendVehicle = trendVehicleSelect?.value || "";
            const requestedSeriesKey = selectedTrendVehicle || "fleet";
            const trendsUrl = selectedTrendVehicle
                ? `/api/telemetry/trends?limit=${MAX_TREND_POINTS}&vehicle_id=${encodeURIComponent(selectedTrendVehicle)}`
                : `/api/telemetry/trends?limit=${MAX_TREND_POINTS}`;

            const [dashboardRes, healthRes, alertsRes, trendsRes] = await Promise.all([
                fetch("/api/dashboard", { credentials: "same-origin" }),
                fetch("/api/health", { credentials: "same-origin" }),
                fetch("/api/alerts?status=Open", { credentials: "same-origin" }),
                fetch(trendsUrl, { credentials: "same-origin" }),
            ]);

            if (
                handleUnauthorized(dashboardRes)
                || handleUnauthorized(healthRes)
                || handleUnauthorized(alertsRes)
                || handleUnauthorized(trendsRes)
            ) {
                return;
            }
            const failedApis = [
                ["/api/dashboard", dashboardRes],
                ["/api/health", healthRes],
                ["/api/alerts", alertsRes],
                [trendsUrl.split("?")[0], trendsRes],
            ].filter(([, res]) => !res.ok);
            if (failedApis.length > 0) {
                const details = failedApis.map(([path, res]) => `${path} (HTTP ${res.status})`).join(", ");
                throw new Error(`Dashboard API error: ${details}`);
            }

            const [dashboardData, healthData, alertsData, trendsData] = await Promise.all([
                readJson(dashboardRes),
                readJson(healthRes),
                readJson(alertsRes),
                readJson(trendsRes),
            ]);

            const vehicles = Array.isArray(healthData.vehicles) ? healthData.vehicles : [];
            const openAlerts = Number.isFinite(alertsData.count) ? alertsData.count : 0;

            populateTrendVehicleOptions(vehicles);
            const currentSeriesKey = (trendVehicleSelect?.value || "") || "fleet";
            if (requestedSeriesKey === currentSeriesKey) {
                const incomingPoints = Array.isArray(trendsData?.points) ? trendsData.points : [];
                if (trendHistoryKey !== requestedSeriesKey) {
                    trendHistoryKey = requestedSeriesKey;
                    trendHistoryPoints = window.FleetCharts?.mergeHistory([], incomingPoints, {
                        maxPoints: MAX_TREND_POINTS,
                        updateSameTimestamp: requestedSeriesKey === "fleet",
                    }) || incomingPoints;
                } else {
                    trendHistoryPoints = window.FleetCharts?.mergeHistory(trendHistoryPoints, incomingPoints, {
                        maxPoints: MAX_TREND_POINTS,
                        updateSameTimestamp: requestedSeriesKey === "fleet",
                    }) || incomingPoints;
                }
            }

            const isLive = updateLiveIndicator(
                dashboardData.latest_telemetry_id,
                dashboardData.latest_telemetry_at,
                Boolean(trendsData.simulator_thread_running)
            );
            renderKpis(dashboardData, openAlerts);
            renderFleetSummary(vehicles, openAlerts);
            renderCharts(vehicles, trendsData, trendHistoryPoints, currentSeriesKey);
            renderRecentAlerts(dashboardData.recent_alerts || []);
            renderVehicleCards(vehicles);

            if (updatedLabel) {
                updatedLabel.textContent = `Polled ${new Date().toLocaleTimeString([], {
                    hour: "2-digit",
                    minute: "2-digit",
                    second: "2-digit",
                })}`;
            }
            hideNotice(notice);
        } catch (error) {
            console.error("Dashboard update failed:", error);
            setLiveBadge("is-nodata", "OFFLINE");
            if (updatedLabel) {
                updatedLabel.textContent = "Update failed";
            }
            const detail = error && error.message ? ` (${error.message})` : "";
            showNotice(
                notice,
                `Could not load fleet dashboard data${detail}. Ensure the Flask server and database are running.`,
                "error"
            );
            if (isManual) {
                cardsSubtitle.textContent = "Unable to retrieve live telemetry.";
                healthGrid.innerHTML = '<div class="card empty-state">Dashboard data could not be loaded. Click Refresh Data to retry.</div>';
            }
        } finally {
            isFetching = false;
            if (isManual && refreshButton) {
                refreshButton.disabled = false;
                refreshButton.textContent = "Refresh Data";
            }
            if (pendingTrendReload) {
                pendingTrendReload = false;
                loadDashboard(false);
            }
        }
    }

    function populateTrendVehicleOptions(vehicles) {
        if (!trendVehicleSelect) {
            return;
        }
        const current = trendVehicleSelect.value;
        const expectedCount = vehicles.length + 1;
        if (trendVehicleSelect.options.length === expectedCount) {
            return;
        }
        const options = ['<option value="">All Vehicles (Fleet Avg)</option>'];
        for (const v of vehicles) {
            const id = escapeHtml(v.vehicle_id);
            options.push(`<option value="${id}">${id} · ${escapeHtml(v.vehicle_model || "")}</option>`);
        }
        trendVehicleSelect.innerHTML = options.join("");
        trendVehicleSelect.value = current;
    }

    function updateLiveIndicator(latestId, latestAt, threadRunning) {
        if (latestTelemetryTime) {
            latestTelemetryTime.textContent = latestAt ? formatTimestamp(latestAt) : "No readings";
        }

        let isLive = false;
        if (latestId == null) {
            lastSeenTelemetryId = null;
            setLiveBadge("is-nodata", "NO DATA");
        } else {
            const now = Date.now();
            const parsedMs = parseUtcMillis(latestAt);
            const ageMs = parsedMs != null ? Math.max(now - parsedMs, 0) : Infinity;

            if (lastSeenTelemetryId === null) {
                lastSeenTelemetryId = latestId;
                if (ageMs < STALE_AFTER_MS) {
                    lastNewDataWallTime = now;
                    isLive = true;
                }
            } else if (latestId > lastSeenTelemetryId) {
                lastSeenTelemetryId = latestId;
                lastNewDataWallTime = now;
                isLive = true;
            } else if (now - lastNewDataWallTime < STALE_AFTER_MS || ageMs < STALE_AFTER_MS) {
                isLive = true;
            }

            setLiveBadge(isLive ? "is-live" : "is-paused", isLive ? "LIVE" : "PAUSED");
        }

        if (simIndicator) {
            if (threadRunning) {
                simIndicator.textContent = "Simulator: Running";
                simIndicator.className = "sim-indicator is-running";
            } else if (isLive) {
                simIndicator.textContent = "Simulator: Active";
                simIndicator.className = "sim-indicator is-running";
            } else {
                simIndicator.textContent = "Simulator: Stopped";
                simIndicator.className = "sim-indicator";
            }
        }
        return isLive;
    }

    function setLiveBadge(stateClass, text) {
        if (liveBadge) {
            liveBadge.className = `live-badge ${stateClass}`;
        }
        if (liveStatusText) {
            liveStatusText.textContent = text;
        }
    }

    function parseUtcMillis(value) {
        if (!value || typeof value !== "string") {
            return null;
        }
        const normalized = value.includes("T") ? value : `${value.replace(" ", "T")}Z`;
        const ms = Date.parse(normalized);
        return Number.isNaN(ms) ? null : ms;
    }

    function renderKpis(stats, openAlerts) {
        kpiTotal.textContent = formatCount(stats.total_vehicles);
        if (kpiActive) {
            kpiActive.textContent = formatCount(stats.active_vehicles ?? stats.total_vehicles);
        }
        kpiHealthy.textContent = formatCount(stats.healthy_vehicles);
        kpiWarning.textContent = formatCount(stats.vehicles_requiring_maintenance);
        kpiCritical.textContent = formatCount(stats.critical_vehicles);
        if (kpiOpenAlerts) {
            kpiOpenAlerts.textContent = formatCount(stats.open_alerts ?? openAlerts);
        }
        if (kpiAvgHealth) {
            const avg = stats.average_health_score;
            kpiAvgHealth.textContent = typeof avg === "number" && Number.isFinite(avg)
                ? `${avg.toFixed(1)}%`
                : "—";
        }
        if (awsModePill) {
            const isAws = String(stats.aws_mode || "local").toLowerCase() === "aws";
            awsModePill.textContent = isAws ? "AWS MODE" : "LOCAL MODE";
            awsModePill.className = `status-pill ${isAws ? "is-healthy" : "is-cyan"}`;
        }
    }

    function renderCharts(vehicles, trendsData, historyPoints, seriesKey) {
        if (!window.FleetCharts) {
            return;
        }
        const points = Array.isArray(historyPoints) ? historyPoints : [];
        const seriesSuffix = seriesKey && seriesKey !== "fleet" ? seriesKey : "Fleet Avg";

        // 1. Engine Temperature live line chart
        window.FleetCharts.renderLineChart(
            document.getElementById("chart-live-temp"),
            points.map((p) => ({ value: p.avg_temp, ts: p.ts })),
            {
                seriesName: `Temp · ${seriesSuffix}`,
                unit: "°C",
                color: "#E46B62",
                decimals: 1,
                emptyText: "Waiting for telemetry history.",
            }
        );

        // 2. Battery Voltage live line chart
        window.FleetCharts.renderLineChart(
            document.getElementById("chart-live-voltage"),
            points.map((p) => ({ value: p.avg_voltage, ts: p.ts })),
            {
                seriesName: `Voltage · ${seriesSuffix}`,
                unit: "V",
                color: "#E9D5B5",
                decimals: 2,
                emptyText: "Waiting for telemetry history.",
            }
        );

        // 3. Engine Health live line chart
        window.FleetCharts.renderLineChart(
            document.getElementById("chart-live-engine"),
            points.map((p) => ({ value: p.avg_engine_health, ts: p.ts })),
            {
                seriesName: `Engine · ${seriesSuffix}`,
                unit: "%",
                color: "#C77D45",
                decimals: 1,
                minValue: 0,
                maxValue: 100,
                emptyText: "Waiting for telemetry history.",
            }
        );

        const isSingleVehicle = Boolean(seriesKey && seriesKey !== "fleet");
        const scopedVehicles = isSingleVehicle
            ? vehicles.filter((v) => v.vehicle_id === seriesKey)
            : vehicles;

        // Update chart titles so users clearly see Fleet vs Single-Vehicle scope.
        const donutTitle = document.getElementById("title-health-donut");
        const compareTitle = document.getElementById("title-fleet-overall");
        const alertTitle = document.getElementById("title-alert-dist");
        if (donutTitle) {
            donutTitle.textContent = isSingleVehicle ? `${seriesKey} Health Status` : "Fleet Health Distribution";
        }
        if (compareTitle) {
            compareTitle.textContent = isSingleVehicle ? `${seriesKey} Health Score` : "Vehicle Health Comparison";
        }
        if (alertTitle) {
            alertTitle.textContent = isSingleVehicle ? `Alert Distribution · ${seriesKey}` : "Alert Distribution · Fleet";
        }

        // 4. Fleet Health Distribution doughnut chart (actual active vehicles)
        const counts = { Healthy: 0, Warning: 0, Critical: 0, Unknown: 0 };
        for (const v of scopedVehicles) {
            const key = v.status in counts ? v.status : "Unknown";
            counts[key] += 1;
        }
        window.FleetCharts.renderDonutChart(
            document.getElementById("chart-health-donut"),
            [
                { label: "Healthy", value: counts.Healthy, color: "#56B88A" },
                { label: "Warning", value: counts.Warning, color: "#E5B45B" },
                { label: "Critical", value: counts.Critical, color: "#E46B62" },
                { label: "No Telemetry", value: counts.Unknown, color: "#666D67" },
            ],
            {
                centerLabel: isSingleVehicle ? "VEHICLE" : "ACTIVE",
                ariaLabel: isSingleVehicle ? `${seriesKey} health status` : "Fleet health distribution",
                emptyText: isSingleVehicle ? `No health record for ${seriesKey}.` : "No active vehicles registered.",
            }
        );

        // 5. Vehicle Health Comparison bar chart (full vehicle IDs + 1-decimal bars + 2-decimal tooltips)
        window.FleetCharts.renderBarChart(
            document.getElementById("chart-fleet-overall"),
            scopedVehicles
                .filter((v) => typeof v.health_score === "number" && Number.isFinite(v.health_score))
                .map((v) => ({
                    label: v.vehicle_id,
                    tooltipTitle: `${v.vehicle_id} · ${v.vehicle_model || "Vehicle"}`,
                    tooltipValue: `Health Score: ${v.health_score.toFixed(2)} / 100`,
                    subtitle: `Status: ${v.status || "Unknown"}`,
                    value: v.health_score,
                    color: v.status === "Critical" ? "#E46B62" : v.status === "Warning" ? "#E5B45B" : "#56B88A",
                })),
            {
                unit: "",
                minValue: 0,
                maxValue: 100,
                decimals: 1,
                legend: [
                    { label: "Healthy", color: "#56B88A" },
                    { label: "Warning", color: "#E5B45B" },
                    { label: "Critical", color: "#E46B62" },
                ],
                emptyText: isSingleVehicle ? `No evaluated health score for ${seriesKey} yet.` : "No evaluated health scores yet.",
                ariaLabel: isSingleVehicle ? `${seriesKey} health score` : "Vehicle health comparison",
            }
        );

        // 6. Alert Distribution bar chart (Open alert counts by Thermal / Battery / Engine category)
        const alertDist = trendsData?.alert_distribution || {};
        const categoryMeta = {
            thermal: { label: "Thermal", color: "#E46B62" },
            battery: { label: "Battery", color: "#E5B45B" },
            engine: { label: "Engine", color: "#C77D45" },
        };
        const orderedKeys = ["thermal", "battery", "engine"];
        for (const key of Object.keys(alertDist)) {
            if (!orderedKeys.includes(key)) {
                orderedKeys.push(key);
            }
        }
        const totalAlertsAcrossScope = orderedKeys.reduce((sum, key) => {
            const b = alertDist[key];
            return sum + (b ? (b.total ?? ((b.open || 0) + (b.resolved || 0))) : 0);
        }, 0);
        const alertItems = totalAlertsAcrossScope === 0
            ? []
            : orderedKeys.map((key) => {
                const buckets = alertDist[key] || { open: 0, resolved: 0, total: 0 };
                const openCount = buckets.open || 0;
                const resolvedCount = buckets.resolved || 0;
                const totalCount = buckets.total ?? (openCount + resolvedCount);
                const meta = categoryMeta[key] || { label: formatFaultType(key), color: "#E9D5B5" };
                return {
                    label: meta.label,
                    tooltipTitle: `${meta.label} Alerts${isSingleVehicle ? ` · ${seriesKey}` : ""}`,
                    tooltipValue: `Open: ${openCount}`,
                    subtitle: `Resolved: ${resolvedCount} · Total: ${totalCount}`,
                    value: openCount,
                    color: meta.color,
                    zeroColor: "rgba(148, 163, 184, 0.32)",
                };
            });
        const totalOpenAcrossScope = alertItems.reduce((sum, item) => sum + item.value, 0);
        window.FleetCharts.renderBarChart(
            document.getElementById("chart-alert-dist"),
            alertItems,
            {
                decimals: 0,
                legend: alertItems.length > 0
                    ? [
                        { label: `Open (${totalOpenAcrossScope})`, color: "#E46B62" },
                        { label: `All Records (${totalAlertsAcrossScope})`, color: "#666D67" },
                    ]
                    : undefined,
                emptyText: isSingleVehicle ? `No alerts recorded for ${seriesKey}.` : "No alerts recorded yet.",
                ariaLabel: isSingleVehicle ? `Alert distribution for ${seriesKey}` : "Fleet alert distribution",
            }
        );
    }

    function renderRecentAlerts(alerts) {
        if (!recentAlertsBody) {
            return;
        }
        if (!Array.isArray(alerts) || alerts.length === 0) {
            recentAlertsBody.innerHTML = '<tr><td colspan="6" class="table-empty">No alerts generated yet.</td></tr>';
            return;
        }
        recentAlertsBody.innerHTML = alerts.map((alert) => `
            <tr>
                <td><a class="auth-link mono" href="/vehicles/${encodeURIComponent(alert.vehicle_id)}">${escapeHtml(alert.vehicle_id)}</a>${alert.vehicle_model ? ` <span class="muted">· ${escapeHtml(alert.vehicle_model)}</span>` : ""}</td>
                <td class="fault-title">${escapeHtml(formatFaultType(alert.alert_type))}</td>
                <td><span class="status-pill is-${normalizeStatus(alert.severity)}">${escapeHtml(alert.severity)}</span></td>
                <td>${escapeHtml(alert.message)}</td>
                <td><span class="status-pill is-${normalizeStatus(alert.status)}">${escapeHtml(alert.status)}</span></td>
                <td>${escapeHtml(formatTimestamp(alert.created_at))}</td>
            </tr>
        `).join("");
    }

    function renderFleetSummary(vehicles, openAlerts) {
        const counts = { healthy: 0, warning: 0, critical: 0, unknown: 0 };
        const numericScores = [];

        for (const vehicle of vehicles) {
            const statusKey = normalizeStatus(vehicle.status);
            if (statusKey in counts) {
                counts[statusKey] += 1;
            } else {
                counts.unknown += 1;
            }
            if (typeof vehicle.health_score === "number" && Number.isFinite(vehicle.health_score)) {
                numericScores.push(vehicle.health_score);
            }
        }

        liveHealthy.textContent = String(counts.healthy);
        liveWarning.textContent = String(counts.warning);
        liveCritical.textContent = String(counts.critical);
        liveUnknown.textContent = String(counts.unknown);
        openAlertsCount.textContent = String(openAlerts);

        const total = vehicles.length || 1;
        distHealthy.style.width = `${(counts.healthy / total) * 100}%`;
        distWarning.style.width = `${(counts.warning / total) * 100}%`;
        distCritical.style.width = `${(counts.critical / total) * 100}%`;
        distUnknown.style.width = `${(counts.unknown / total) * 100}%`;

        if (numericScores.length === 0) {
            avgScoreEl.textContent = "—";
            scoreRing.style.setProperty("--ring-pct", "0");
            scoreRing.style.setProperty("--ring-color", "#666D67");
            statusLabelEl.textContent = "No valid telemetry yet";
            summarySubtitle.textContent = "Run the sensor simulator to generate live vehicle readings.";
            return;
        }

        const avg = numericScores.reduce((sum, score) => sum + score, 0) / numericScores.length;
        avgScoreEl.textContent = avg.toFixed(1);
        scoreRing.style.setProperty("--ring-pct", String(Math.min(Math.max(avg, 0), 100)));

        let overallText = "Healthy";
        let ringColor = "#56B88A";
        if (counts.critical > 0 || avg < 55) {
            overallText = "Critical Attention";
            ringColor = "#E46B62";
        } else if (counts.warning > 0 || avg < 80) {
            overallText = "Warning";
            ringColor = "#E5B45B";
        }

        scoreRing.style.setProperty("--ring-color", ringColor);
        statusLabelEl.textContent = overallText;
        summarySubtitle.textContent =
            `Live evaluation across ${numericScores.length} active vehicle${numericScores.length === 1 ? "" : "s"} with telemetry.`;
    }

    function renderVehicleCards(vehicles) {
        if (vehicles.length === 0) {
            cardsSubtitle.textContent = "No active vehicles registered.";
            healthGrid.innerHTML = '<div class="card empty-state">No active vehicles found. Register a vehicle to begin monitoring.</div>';
            return;
        }

        cardsSubtitle.textContent = `Showing ${vehicles.length} active vehicle${vehicles.length === 1 ? "" : "s"} evaluated from latest SQLite telemetry.`;

        const nextMetricsMap = new Map();
        healthGrid.innerHTML = vehicles.map((vehicle) => {
            const statusKey = normalizeStatus(vehicle.status);
            const hasScore = typeof vehicle.health_score === "number" && Number.isFinite(vehicle.health_score);
            const scoreText = hasScore ? `${vehicle.health_score.toFixed(2)} / 100` : "No score";
            const scoreWidth = hasScore ? Math.min(Math.max(vehicle.health_score, 0), 100) : 0;

            const telemetry = vehicle.telemetry || {};
            const tempText = formatMetric(telemetry.engine_temperature, "°C", 1);
            const engineHealthText = formatMetric(telemetry.engine_health, "%", 2);
            const voltageText = formatMetric(telemetry.battery_voltage, "V", 2);
            const usageText = formatMetric(telemetry.usage_hours, "h", 3);

            const fingerprint = `${telemetry.engine_temperature}|${telemetry.engine_health}|${telemetry.battery_voltage}|${telemetry.usage_hours}`;
            const prevFingerprint = previousMetricsByVehicle.get(vehicle.vehicle_id);
            const changed = prevFingerprint !== undefined && prevFingerprint !== fingerprint;
            nextMetricsMap.set(vehicle.vehicle_id, fingerprint);
            const flashClass = changed ? " is-updated" : "";

            const faults = Array.isArray(vehicle.faults) ? vehicle.faults : [];
            const faultsHtml = faults.length > 0
                ? faults.map((fault) => {
                    const severityKey = normalizeStatus(fault.severity);
                    return `
                        <div class="fault-item is-${severityKey}">
                            <span class="status-pill is-${severityKey}">${escapeHtml(fault.severity || "Warning")}</span>
                            <div class="fault-text">
                                <span class="fault-title">${escapeHtml(formatFaultType(fault.fault_type))}</span>
                                <span class="fault-desc">${escapeHtml(fault.message || "Fault detected.")}</span>
                            </div>
                        </div>
                    `;
                }).join("")
                : `<div class="fault-item"><span class="status-pill is-healthy">Clear</span><div class="fault-text"><span class="fault-title">No active faults</span><span class="fault-desc">${escapeHtml(vehicle.error || "All monitored sensors are within normal operating limits.")}</span></div></div>`;

            const safeId = escapeHtml(vehicle.vehicle_id);
            const rawModel = vehicle.vehicle_model || "Registered Vehicle";
            const modelText = escapeHtml(rawModel);
            const recordedAt = telemetry.recorded_at ? `Last reading: ${formatTimestamp(telemetry.recorded_at)}` : "No telemetry recorded";
            const isEvaluating = evaluatingVehicles.has(vehicle.vehicle_id);
            const evalFeedback = evaluationFeedbackByVehicle.get(vehicle.vehicle_id);
            const showEvalFeedback = evalFeedback && (Date.now() - evalFeedback.timestamp < 15000);
            const evalFeedbackHtml = showEvalFeedback
                ? `<div class="card-eval-feedback is-${evalFeedback.tone}" role="status">${escapeHtml(evalFeedback.message)}</div>`
                : "";

            return `
                <article class="vehicle-card is-${statusKey}${flashClass}" data-vehicle-card="${safeId}">
                    <div class="vehicle-card-top">
                        <div class="vehicle-id-row">
                            <span class="vehicle-icon-badge is-${statusKey}" aria-hidden="true">
                                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M14 18V6a2 2 0 0 0-2-2H4a2 2 0 0 0-2 2v11a1 1 0 0 0 1 1h2"></path><path d="M15 18H9"></path><path d="M19 18h2a1 1 0 0 0 1-1v-3.65a1 1 0 0 0-.22-.624l-3.48-4.35A1 1 0 0 0 17.52 8H14"></path><circle cx="17" cy="18" r="2"></circle><circle cx="7" cy="18" r="2"></circle></svg>
                            </span>
                            <div>
                                <h3 class="vehicle-title">${safeId}</h3>
                                <p class="vehicle-model">${modelText}</p>
                            </div>
                        </div>
                        <span class="status-pill is-${statusKey}">${escapeHtml(statusKey === "unknown" ? "No Telemetry" : (vehicle.status || "No Telemetry"))}</span>
                    </div>

                    <div>
                        <div class="score-header">
                            <span class="score-label">Overall Health Score</span>
                            <span class="score-number is-${statusKey} tabular">${escapeHtml(scoreText)}</span>
                        </div>
                        <div class="progress-track">
                            <div class="progress-fill is-${statusKey}" style="width: ${scoreWidth}%;"></div>
                        </div>
                    </div>

                    <div class="metrics-grid">
                        <div class="metric-tile">
                            <span class="metric-label">Engine Temperature</span>
                            <span class="metric-value tabular${flashClass}">${escapeHtml(tempText)}</span>
                        </div>
                        <div class="metric-tile">
                            <span class="metric-label">Engine Health</span>
                            <span class="metric-value tabular${flashClass}">${escapeHtml(engineHealthText)}</span>
                        </div>
                        <div class="metric-tile">
                            <span class="metric-label">Battery Voltage</span>
                            <span class="metric-value tabular${flashClass}">${escapeHtml(voltageText)}</span>
                        </div>
                        <div class="metric-tile">
                            <span class="metric-label">Usage Hours</span>
                            <span class="metric-value tabular${flashClass}">${escapeHtml(usageText)}</span>
                        </div>
                    </div>

                    <div class="faults-box">
                        ${faultsHtml}
                    </div>

                    <div class="recommendation-box">
                        <strong>Maintenance Recommendation</strong>
                        <span>${escapeHtml(vehicle.recommendation || "Continue monitoring vehicle telemetry.")}</span>
                    </div>

                    ${evalFeedbackHtml}

                    <div class="vehicle-card-footer">
                        <span class="last-updated">${escapeHtml(recordedAt)}</span>
                        <div class="header-actions">
                            <a class="btn btn-secondary btn-sm" href="/vehicles/${encodeURIComponent(vehicle.vehicle_id)}">Details</a>
                            <button class="btn btn-secondary btn-sm" type="button" data-action="telemetry" data-vehicle-id="${safeId}" data-vehicle-model="${modelText}">Recent Telemetry</button>
                            ${canWriteFleet()
                                ? `<button class="btn btn-primary btn-sm" type="button" data-action="evaluate" data-vehicle-id="${safeId}" ${isEvaluating ? "disabled" : ""}>${isEvaluating ? '<span class="btn-spinner" aria-hidden="true"></span>Evaluating…' : "Evaluate &amp; Save"}</button>`
                                : ""}
                        </div>
                    </div>
                </article>
            `;
        }).join("");
        previousMetricsByVehicle = nextMetricsMap;
    }

    async function evaluateVehicle(vehicleId, button) {
        if (!vehicleId || evaluatingVehicles.has(vehicleId)) {
            return;
        }
        evaluatingVehicles.add(vehicleId);
        button.disabled = true;
        button.innerHTML = '<span class="btn-spinner" aria-hidden="true"></span>Evaluating…';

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
            const payload = await readJson(response);
            if (!response.ok) {
                throw new Error(payload.message || payload.error || `Evaluation failed (HTTP ${response.status}).`);
            }

            const health = payload.health || {};
            const hasScore = typeof health.health_score === "number" && Number.isFinite(health.health_score);
            const scoreLabel = hasScore ? `${health.health_score.toFixed(2)}/100` : "N/A";
            const statusLabel = health.status || "Unknown";
            const createdCount = Number(payload.alerts_created_count || 0);
            const alertNote = createdCount > 0 ? ` ${createdCount} new alert${createdCount === 1 ? "" : "s"} created.` : "";
            const message = `Vehicle ${vehicleId} evaluated successfully. Health score: ${scoreLabel}. Status: ${statusLabel}.${alertNote}`;

            evaluationFeedbackByVehicle.set(vehicleId, {
                tone: "success",
                message,
                timestamp: Date.now(),
            });
            showNotice(notice, message, "success");
            showToast(message, "success");

            // Guarantee a fresh reload even if a 3-second poll is currently in flight.
            if (isFetching) {
                pendingTrendReload = true;
            } else {
                await loadDashboard(false);
            }
        } catch (error) {
            const errMsg = error?.message || `Could not evaluate ${vehicleId}.`;
            evaluationFeedbackByVehicle.set(vehicleId, {
                tone: "error",
                message: errMsg,
                timestamp: Date.now(),
            });
            showNotice(notice, errMsg, "error");
            showToast(errMsg, "error");
            // Update the card banner immediately without losing the message.
            const card = healthGrid.querySelector(`[data-vehicle-card="${CSS.escape ? CSS.escape(vehicleId) : vehicleId}"]`);
            if (card) {
                const existing = card.querySelector(".card-eval-feedback");
                const html = `<div class="card-eval-feedback is-error" role="alert">${escapeHtml(errMsg)}</div>`;
                if (existing) {
                    existing.outerHTML = html;
                } else {
                    const footer = card.querySelector(".vehicle-card-footer");
                    if (footer) footer.insertAdjacentHTML("beforebegin", html);
                }
            }
        } finally {
            evaluatingVehicles.delete(vehicleId);
            const liveBtn = healthGrid.querySelector(`[data-action="evaluate"][data-vehicle-id="${CSS.escape ? CSS.escape(vehicleId) : vehicleId}"]`);
            if (liveBtn) {
                liveBtn.disabled = false;
                liveBtn.textContent = "Evaluate & Save";
            }
        }
    }

    function openTelemetryModal(vehicleId, vehicleModel) {
        if (!tmModal || !vehicleId) {
            return;
        }
        activeModalVehicleId = vehicleId;
        activeModalVehicleModel = vehicleModel || "Registered Vehicle";
        if (tmTitle) {
            tmTitle.textContent = `${vehicleId} · ${activeModalVehicleModel}`;
        }
        if (tmSubtitle) {
            tmSubtitle.textContent = "Latest 20 SQLite sensor readings, newest first. Stays open until you click Close.";
        }
        tmModal.hidden = false;
        // Trigger smooth fade/scale transition on next frame.
        requestAnimationFrame(() => {
            tmModal.classList.add("is-open");
        });
        document.body.classList.add("modal-open");
        tmCloseBtn?.focus();
        fetchModalTelemetry(vehicleId, activeModalVehicleModel);
    }

    function closeTelemetryModal() {
        if (!tmModal) {
            return;
        }
        activeModalVehicleId = null;
        activeModalVehicleModel = "";
        activeModalRequestSeq += 1;
        tmModal.classList.remove("is-open");
        document.body.classList.remove("modal-open");
        setTimeout(() => {
            if (!activeModalVehicleId) {
                tmModal.hidden = true;
            }
        }, 200);
    }

    async function fetchModalTelemetry(vehicleId, vehicleModel) {
        const requestSeq = ++activeModalRequestSeq;
        if (tmLoading) tmLoading.hidden = false;
        if (tmError) tmError.hidden = true;
        if (tmEmpty) tmEmpty.hidden = true;
        if (tmContent) tmContent.hidden = true;
        if (tmRefreshBtn) tmRefreshBtn.disabled = true;
        if (tmCountBadge) tmCountBadge.textContent = "Loading…";

        try {
            const response = await fetch(`/api/vehicles/${encodeURIComponent(vehicleId)}/telemetry?limit=20`);
            if (handleUnauthorized(response)) {
                return;
            }
            const payload = await readJson(response);
            // Ignore stale response if user closed modal or switched vehicles.
            if (requestSeq !== activeModalRequestSeq || activeModalVehicleId !== vehicleId) {
                return;
            }
            if (!response.ok) {
                throw new Error(payload.message || payload.error || `HTTP ${response.status}`);
            }

            const rows = Array.isArray(payload.telemetry) ? payload.telemetry : [];
            if (tmCountBadge) {
                tmCountBadge.textContent = rows.length === 1 ? "1 reading" : `${rows.length} readings`;
            }
            if (tmUpdatedLabel) {
                tmUpdatedLabel.textContent = `Loaded ${new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" })}`;
            }

            if (rows.length === 0) {
                if (tmEmpty) tmEmpty.hidden = false;
                return;
            }

            // Render chronological trend charts (oldest -> newest).
            const ordered = [...rows].reverse();
            window.FleetCharts?.renderLineChart(
                document.getElementById("tm-chart-temp"),
                ordered.map((r) => ({ value: r.engine_temperature, ts: r.recorded_at })),
                { seriesName: `Temp · ${vehicleId}`, unit: "°C", color: "#E46B62", decimals: 1, height: 170, emptyText: "Waiting for telemetry history." }
            );
            window.FleetCharts?.renderLineChart(
                document.getElementById("tm-chart-voltage"),
                ordered.map((r) => ({ value: r.battery_voltage, ts: r.recorded_at })),
                { seriesName: `Voltage · ${vehicleId}`, unit: "V", color: "#E9D5B5", decimals: 2, height: 170, emptyText: "Waiting for telemetry history." }
            );
            window.FleetCharts?.renderLineChart(
                document.getElementById("tm-chart-engine"),
                ordered.map((r) => ({ value: r.engine_health, ts: r.recorded_at })),
                { seriesName: `Engine · ${vehicleId}`, unit: "%", color: "#C77D45", decimals: 1, minValue: 0, maxValue: 100, height: 170, emptyText: "Waiting for telemetry history." }
            );

            // Render table newest first (API already returns newest first).
            if (tmTableBody) {
                tmTableBody.innerHTML = rows.map((row) => `
                    <tr>
                        <td>${escapeHtml(formatTimestamp(row.recorded_at))}</td>
                        <td class="tabular">${escapeHtml(formatMetric(row.engine_temperature, "°C", 1))}</td>
                        <td class="tabular">${escapeHtml(formatMetric(row.engine_health, "%", 2))}</td>
                        <td class="tabular">${escapeHtml(formatMetric(row.battery_voltage, "V", 2))}</td>
                        <td class="tabular">${escapeHtml(formatMetric(row.usage_hours, "h", 3))}</td>
                    </tr>
                `).join("");
            }

            if (tmContent) tmContent.hidden = false;
        } catch (error) {
            if (requestSeq !== activeModalRequestSeq || activeModalVehicleId !== vehicleId) {
                return;
            }
            if (tmCountBadge) tmCountBadge.textContent = "Error";
            if (tmErrorText) {
                tmErrorText.textContent = `Could not load telemetry for ${vehicleId}: ${error?.message || "API error"}`;
            }
            if (tmError) tmError.hidden = false;
        } finally {
            if (requestSeq === activeModalRequestSeq) {
                if (tmLoading) tmLoading.hidden = true;
                if (tmRefreshBtn) tmRefreshBtn.disabled = false;
            }
        }
    }
}

/* ---------------------------------------------------------------------------
 * Vehicle Registration Page (/vehicles)
 * ------------------------------------------------------------------------ */

function initVehiclesPage() {
    const form = document.getElementById("vehicle-form");
    const tableBody = document.getElementById("vehicle-table-body");
    if (!tableBody) {
        return;
    }

    const vehicleIdInput = document.getElementById("vehicle-id");
    const vehicleModelInput = document.getElementById("vehicle-model");
    const registrationInput = document.getElementById("registration-number");
    const registerButton = document.getElementById("register-button");
    const refreshButton = document.getElementById("refresh-button");
    const formNotice = document.getElementById("form-notice");
    const listNotice = document.getElementById("list-notice");
    const vehicleCount = document.getElementById("vehicle-count");
    const filterForm = document.getElementById("vehicle-filter-form");
    const searchInput = document.getElementById("vehicle-search");
    const statusFilter = document.getElementById("vehicle-filter-status");
    const typeFilter = document.getElementById("vehicle-filter-type");
    const resetFilterBtn = document.getElementById("vehicle-filter-reset");

    form?.addEventListener("submit", async (event) => {
        event.preventDefault();
        await registerVehicle();
    });

    filterForm?.addEventListener("submit", (event) => {
        event.preventDefault();
        loadVehicles();
    });
    searchInput?.addEventListener("search", loadVehicles);
    statusFilter?.addEventListener("change", loadVehicles);
    typeFilter?.addEventListener("change", loadVehicles);
    resetFilterBtn?.addEventListener("click", () => {
        if (searchInput) searchInput.value = "";
        if (statusFilter) statusFilter.value = "";
        if (typeFilter) typeFilter.value = "";
        loadVehicles();
    });

    tableBody.addEventListener("click", async (event) => {
        const toggleBtn = event.target.closest("[data-action='toggle-vehicle']");
        if (!toggleBtn) {
            return;
        }
        await toggleVehicleStatus(toggleBtn.dataset.vehicleId, toggleBtn.dataset.nextStatus, toggleBtn);
    });

    refreshButton?.addEventListener("click", () => {
        loadVehicles();
    });

    loadVehicles();

    async function registerVehicle() {
        const vehicleId = vehicleIdInput.value.trim();
        const vehicleModel = vehicleModelInput.value.trim();
        const registrationNumber = registrationInput.value.trim();

        if (!vehicleId || !vehicleModel) {
            showNotice(formNotice, "Required fields are missing.", "error");
            return;
        }

        setBusy(true);
        try {
            const response = await fetch("/api/vehicles", {
                method: "POST",
                headers: {
                    "Content-Type": "application/json",
                    "X-CSRF-Token": getCsrfToken(),
                },
                body: JSON.stringify({
                    vehicle_id: vehicleId,
                    vehicle_model: vehicleModel,
                    registration_number: registrationNumber,
                }),
            });
            if (handleUnauthorized(response)) {
                return;
            }
            const payload = await readJson(response);

            if (response.status === 201) {
                showNotice(formNotice, "Vehicle registered successfully.", "success");
                form.reset();
                await loadVehicles();
                return;
            }

            if (response.status === 409) {
                showNotice(formNotice, "Vehicle ID already exists.", "warning");
                return;
            }

            if (response.status === 400 && isMissingFields(payload)) {
                showNotice(formNotice, "Required fields are missing.", "error");
                return;
            }

            showNotice(formNotice, "Registration failed.", "error");
        } catch (_error) {
            showNotice(formNotice, "Registration failed.", "error");
        } finally {
            setBusy(false);
        }
    }

    async function loadVehicles() {
        if (refreshButton) {
            refreshButton.disabled = true;
        }
        const params = new URLSearchParams();
        if (searchInput?.value.trim()) params.set("search", searchInput.value.trim());
        if (statusFilter?.value) params.set("status", statusFilter.value);
        if (typeFilter?.value) params.set("vehicle_type", typeFilter.value);
        const url = params.toString() ? `/api/vehicles?${params.toString()}` : "/api/vehicles";

        try {
            const response = await fetch(url);
            if (handleUnauthorized(response)) {
                return;
            }
            const payload = await readJson(response);
            if (!response.ok) {
                throw new Error(payload.message || payload.error || `HTTP ${response.status}`);
            }
            if (!Array.isArray(payload.vehicles)) {
                throw new Error("Unexpected response format from /api/vehicles.");
            }
            renderVehicles(payload.vehicles);
            hideNotice(listNotice);
        } catch (error) {
            console.error("Failed to load vehicles:", error);
            const message = error?.message
                ? `Could not load vehicles: ${error.message}`
                : "The vehicle list could not be loaded.";
            vehicleCount.textContent = message;
            tableBody.innerHTML = '<tr><td colspan="7" class="table-empty">Refresh to try loading the roster again.</td></tr>';
            showNotice(listNotice, message, "error");
        } finally {
            if (refreshButton) {
                refreshButton.disabled = false;
            }
        }
    }

    async function toggleVehicleStatus(vehicleId, nextStatus, button) {
        button.disabled = true;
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
            const payload = await readJson(response);
            if (!response.ok) {
                throw new Error(payload.message || "Could not update vehicle status.");
            }
            showNotice(listNotice, payload.message, "success");
            await loadVehicles();
        } catch (error) {
            showNotice(listNotice, error.message || "Could not update status.", "error");
            button.disabled = false;
        }
    }

    function renderVehicles(vehicles) {
        const count = vehicles.length;
        vehicleCount.textContent = count === 1 ? "1 vehicle registered." : `${count} vehicles registered.`;

        if (count === 0) {
            tableBody.innerHTML = '<tr><td colspan="7" class="table-empty">No vehicles match the selected filters.</td></tr>';
            return;
        }

        tableBody.innerHTML = vehicles.map((vehicle) => {
            const statusText = vehicle.status || "Active";
            const isActive = statusText.toLowerCase() === "active";
            const statusKey = isActive ? "active" : "inactive";
            const nextStatus = isActive ? "Inactive" : "Active";
            const metaText = [vehicle.vehicle_type, vehicle.fuel_type].filter(Boolean).join(" / ") || "—";
            return `
                <tr>
                    <td class="mono"><a class="auth-link" href="/vehicles/${encodeURIComponent(vehicle.vehicle_id)}"><strong>${escapeHtml(vehicle.vehicle_id)}</strong></a></td>
                    <td>${escapeHtml(vehicle.vehicle_model)}${vehicle.manufacturer ? `<div class="muted" style="font-size:0.78rem;">${escapeHtml(vehicle.manufacturer)}</div>` : ""}</td>
                    <td class="mono">${escapeHtml(vehicle.registration_number || "—")}</td>
                    <td>${escapeHtml(metaText)}</td>
                    <td><span class="status-pill is-${statusKey}">${escapeHtml(statusText)}</span></td>
                    <td>${escapeHtml(formatTimestamp(vehicle.created_at))}</td>
                    <td>
                        <div class="header-actions">
                            <a class="btn btn-secondary btn-sm" href="/vehicles/${encodeURIComponent(vehicle.vehicle_id)}">View</a>
                            ${canWriteFleet() ? `<button class="btn ${isActive ? "btn-deactivate" : "btn-resolve"} btn-sm" type="button" data-action="toggle-vehicle" data-vehicle-id="${escapeHtml(vehicle.vehicle_id)}" data-next-status="${nextStatus}">${isActive ? "Deactivate" : "Activate"}</button>` : ""}
                        </div>
                    </td>
                </tr>
            `;
        }).join("");
    }

    function setBusy(isBusy) {
        registerButton.disabled = isBusy;
        registerButton.textContent = isBusy ? "Registering…" : "Register Vehicle";
    }

    function isMissingFields(payload) {
        const message = String(payload.message || payload.error || "").toLowerCase();
        return message.includes("required") || message.includes("missing");
    }
}

/* ---------------------------------------------------------------------------
 * Shared UI Helpers
 * ------------------------------------------------------------------------ */

function canWriteFleet() {
    const role = document.body.dataset.userRole || "";
    return role === "admin" || role === "fleet_manager";
}

function getCsrfToken() {
    const meta = document.querySelector('meta[name="csrf-token"]');
    return meta ? meta.getAttribute("content") || "" : "";
}

function handleUnauthorized(response) {
    if (response && response.status === 401) {
        window.location.href = "/login";
        return true;
    }
    return false;
}

function showNotice(element, message, tone) {
    if (!element) {
        return;
    }
    element.hidden = false;
    element.className = `notice is-${tone}`;
    element.textContent = message;
}

function showToast(message, tone = "info", durationMs = 6500) {
    const container = document.getElementById("toast-container");
    if (!container) {
        return;
    }
    const toast = document.createElement("div");
    toast.className = `toast is-${tone}`;
    toast.setAttribute("role", tone === "error" ? "alert" : "status");

    const text = document.createElement("span");
    text.textContent = message;

    const closeBtn = document.createElement("button");
    closeBtn.type = "button";
    closeBtn.className = "toast-close";
    closeBtn.setAttribute("aria-label", "Dismiss notification");
    closeBtn.innerHTML = "&times;";

    const dismiss = () => {
        toast.classList.remove("is-visible");
        setTimeout(() => toast.remove(), 220);
    };
    closeBtn.addEventListener("click", dismiss);

    toast.appendChild(text);
    toast.appendChild(closeBtn);
    container.appendChild(toast);

    requestAnimationFrame(() => toast.classList.add("is-visible"));
    if (durationMs > 0) {
        setTimeout(dismiss, durationMs);
    }
}

function hideNotice(element) {
    if (!element) {
        return;
    }
    element.hidden = true;
    element.textContent = "";
    element.className = "notice";
}

async function readJson(response) {
    try {
        return await response.json();
    } catch (_error) {
        return {};
    }
}

function formatTimestamp(value) {
    if (!value) {
        return "—";
    }
    const normalized = value.includes("T") ? value : `${value.replace(" ", "T")}Z`;
    const date = new Date(normalized);
    if (Number.isNaN(date.getTime())) {
        return value;
    }
    return date.toLocaleString(undefined, {
        year: "numeric",
        month: "short",
        day: "numeric",
        hour: "2-digit",
        minute: "2-digit",
    });
}

function formatMetric(value, unit, decimals) {
    if (typeof value !== "number" || !Number.isFinite(value)) {
        return "—";
    }
    return `${value.toFixed(decimals)} ${unit}`;
}

function formatCount(value) {
    return Number.isFinite(value) ? String(value) : "0";
}

function formatFaultType(faultType) {
    return String(faultType || "unknown_fault").replaceAll("_", " ");
}

function normalizeStatus(status) {
    const text = String(status || "").trim().toLowerCase();
    if (text === "healthy" || text === "resolved" || text === "active") {
        return text === "active" ? "active" : text;
    }
    if (text === "warning") {
        return "warning";
    }
    if (text === "critical" || text === "open") {
        return text;
    }
    return "unknown";
}

function escapeHtml(value) {
    return String(value)
        .replaceAll("&", "&amp;")
        .replaceAll("<", "&lt;")
        .replaceAll(">", "&gt;")
        .replaceAll('"', "&quot;")
        .replaceAll("'", "&#39;");
}
