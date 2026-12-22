/* Commercial-grade, zero-dependency SVG chart engine with:
 * - Single reused SVG instance per container (no duplicate chart leaks)
 * - Timestamp X-axis labels & measurement units
 * - Interactive floating hover tooltips
 * - Clear chart legends
 * - Smooth handling of missing / empty telemetry
 */

(function () {
    let tooltipEl = null;

    function ensureTooltip() {
        if (!tooltipEl) {
            tooltipEl = document.createElement("div");
            tooltipEl.className = "chart-tooltip";
            tooltipEl.hidden = true;
            document.body.appendChild(tooltipEl);
        }
        return tooltipEl;
    }

    function showTooltip(event, html) {
        const tip = ensureTooltip();
        tip.innerHTML = html;
        tip.hidden = false;
        const pad = 14;
        const rect = tip.getBoundingClientRect();
        let left = event.clientX + pad;
        let top = event.clientY - rect.height - pad;
        if (left + rect.width > window.innerWidth - 10) {
            left = event.clientX - rect.width - pad;
        }
        if (top < 10) {
            top = event.clientY + pad;
        }
        tip.style.left = `${Math.max(left, 8)}px`;
        tip.style.top = `${Math.max(top, 8)}px`;
    }

    function hideTooltip() {
        if (tooltipEl) {
            tooltipEl.hidden = true;
        }
    }

    function bindTooltips(container) {
        container.querySelectorAll("[data-tip]").forEach((node) => {
            node.addEventListener("mousemove", (event) => showTooltip(event, node.dataset.tip));
            node.addEventListener("mouseenter", (event) => showTooltip(event, node.dataset.tip));
            node.addEventListener("mouseleave", hideTooltip);
        });
    }

    function ensureHost(container, className) {
        let host = container.querySelector(`.${className}`);
        if (!host) {
            container.innerHTML = "";
            host = document.createElement("div");
            host.className = className;
            container.appendChild(host);
        }
        return host;
    }

    function esc(text) {
        return String(text ?? "")
            .replaceAll("&", "&amp;")
            .replaceAll("<", "&lt;")
            .replaceAll(">", "&gt;")
            .replaceAll('"', "&quot;");
    }

    function shortTimestamp(ts) {
        if (!ts) {
            return "";
        }
        const normalized = String(ts).includes("T") ? String(ts) : `${String(ts).replace(" ", "T")}Z`;
        const date = new Date(normalized);
        if (Number.isNaN(date.getTime())) {
            return String(ts).slice(11, 16) || String(ts);
        }
        return date.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
    }

    function parseTsKey(value) {
        if (!value) {
            return 0;
        }
        const raw = String(value);
        const normalized = raw.includes("T") ? raw : `${raw.replace(" ", "T")}Z`;
        const ms = Date.parse(normalized);
        return Number.isNaN(ms) ? 0 : ms;
    }

    window.FleetCharts = {
        mergeHistory(existingPoints, incomingPoints, options = {}) {
            const maxPoints = options.maxPoints || 30;
            const byKey = new Map();
            const merged = [];

            const upsert = (point) => {
                if (!point || typeof point !== "object") {
                    return;
                }
                const ts = point.ts || point.recorded_at || "";
                const hasId = point.id !== undefined && point.id !== null;
                const key = ts ? `ts:${ts}` : (hasId ? `id:${point.id}` : "");
                if (!key) {
                    return;
                }

                // Deduplicate identical readings by record ID or timestamp.
                const existingIdx = byKey.get(key);
                if (existingIdx !== undefined) {
                    const prev = merged[existingIdx];
                    const prevId = prev.id !== undefined && prev.id !== null ? Number(prev.id) : -1;
                    const nextId = hasId ? Number(point.id) : -1;
                    // For fleet-average buckets sharing a timestamp, update in place only if newer records arrived.
                    if (options.updateSameTimestamp && nextId > prevId) {
                        merged[existingIdx] = point;
                    }
                    return;
                }

                if (hasId) {
                    const idKey = `id:${point.id}`;
                    if (byKey.has(idKey)) {
                        return;
                    }
                    byKey.set(idKey, merged.length);
                }
                byKey.set(key, merged.length);
                merged.push(point);
            };

            if (Array.isArray(existingPoints)) {
                existingPoints.forEach(upsert);
            }
            if (Array.isArray(incomingPoints)) {
                incomingPoints.forEach(upsert);
            }

            merged.sort((a, b) => {
                const ta = parseTsKey(a.ts || a.recorded_at);
                const tb = parseTsKey(b.ts || b.recorded_at);
                if (ta !== tb) {
                    return ta - tb;
                }
                return (Number(a.id) || 0) - (Number(b.id) || 0);
            });

            return merged.length > maxPoints ? merged.slice(merged.length - maxPoints) : merged;
        },

        renderLineChart(container, points, options = {}) {
            if (!container) {
                return;
            }
            const unit = options.unit || "";
            const color = options.color || "#C77D45";
            const decimals = options.decimals ?? 1;
            const height = options.height || 205;
            const seriesName = options.seriesName || "Value";

            const valid = Array.isArray(points)
                ? points.filter((p) => typeof p.value === "number" && Number.isFinite(p.value))
                : [];

            if (valid.length === 0) {
                container.innerHTML = `<div class="chart-empty">${esc(options.emptyText || "Waiting for telemetry history.")}</div>`;
                return;
            }

            const wrapper = ensureHost(container, "chart-frame");
            const width = 460;
            const padLeft = 46;
            const padRight = 16;
            const padTop = 16;
            const padBottom = 34;
            const plotW = width - padLeft - padRight;
            const plotH = height - padTop - padBottom;

            const vals = valid.map((p) => p.value);
            let minVal = options.minValue != null ? options.minValue : Math.min(...vals);
            let maxVal = options.maxValue != null ? options.maxValue : Math.max(...vals);
            if (maxVal <= minVal) {
                minVal -= 1;
                maxVal += 1;
            } else if (options.minValue == null || options.maxValue == null) {
                const margin = (maxVal - minVal) * 0.14;
                if (options.minValue == null) minVal -= margin;
                if (options.maxValue == null) maxVal += margin;
            }
            const range = Math.max(maxVal - minVal, 0.01);

            const coords = valid.map((p, i) => {
                const x = valid.length === 1
                    ? padLeft + plotW / 2
                    : padLeft + (i / (valid.length - 1)) * plotW;
                const y = padTop + plotH - ((p.value - minVal) / range) * plotH;
                return { x, y, value: p.value, label: p.label || shortTimestamp(p.ts), rawTs: p.ts || p.label || "" };
            });

            const pathD = coords.map((c, i) => `${i === 0 ? "M" : "L"}${c.x.toFixed(1)},${c.y.toFixed(1)}`).join(" ");
            const areaD = `${pathD} L${coords[coords.length - 1].x.toFixed(1)},${(padTop + plotH).toFixed(1)} L${coords[0].x.toFixed(1)},${(padTop + plotH).toFixed(1)} Z`;

            const grid = [0, 0.25, 0.5, 0.75, 1].map((ratio) => {
                const y = padTop + plotH - ratio * plotH;
                const tick = (minVal + ratio * range).toFixed(decimals);
                return `
                    <line x1="${padLeft}" y1="${y.toFixed(1)}" x2="${width - padRight}" y2="${y.toFixed(1)}" stroke="rgba(168,174,168,0.12)" stroke-dasharray="${ratio === 0 ? "" : "3 3"}"></line>
                    <text x="${padLeft - 7}" y="${(y + 3).toFixed(1)}" text-anchor="end" fill="#A8AEA8" font-size="9.5">${tick}</text>
                `;
            }).join("");

            const tickIndexes = coords.length <= 3
                ? coords.map((_, i) => i)
                : [0, Math.floor((coords.length - 1) / 2), coords.length - 1];
            const xTicks = [...new Set(tickIndexes)].map((i) => {
                const c = coords[i];
                const anchor = i === 0 ? "start" : i === coords.length - 1 ? "end" : "middle";
                return `<text x="${c.x.toFixed(1)}" y="${height - 10}" text-anchor="${anchor}" fill="#A8AEA8" font-size="9.5">${esc(c.label)}</text>`;
            }).join("");

            const dots = coords.map((c) => {
                const tip = `<strong>${esc(seriesName)}</strong><br>${c.value.toFixed(decimals)} ${esc(unit)}<br><span style="color:#94A3B8">${esc(c.label)}</span>`;
                return `<circle cx="${c.x.toFixed(1)}" cy="${c.y.toFixed(1)}" r="4" fill="${color}" stroke="#101312" stroke-width="1.5" class="chart-hit" data-tip="${esc(tip)}"></circle>`;
            }).join("");

            const latest = valid[valid.length - 1];
            const legendHtml = `
                <div class="chart-legend-bar">
                    <span class="legend-item"><span class="legend-dot" style="background:${color};"></span>${esc(seriesName)} (${esc(unit || "pts")})</span>
                    <span class="chart-latest tabular">Latest: <strong style="color:${color};">${latest.value.toFixed(decimals)} ${esc(unit)}</strong></span>
                </div>
            `;

            const gradId = `grad-${container.id || "line"}`.replace(/[^a-zA-Z0-9_-]/g, "");
            const svgMarkup = `
                <defs>
                    <linearGradient id="${gradId}" x1="0" y1="0" x2="0" y2="1">
                        <stop offset="0%" stop-color="${color}" stop-opacity="0.32"></stop>
                        <stop offset="100%" stop-color="${color}" stop-opacity="0.02"></stop>
                    </linearGradient>
                </defs>
                ${grid}
                ${coords.length > 1 ? `<path d="${areaD}" fill="url(#${gradId})"></path>` : ""}
                ${coords.length > 1 ? `<path d="${pathD}" fill="none" stroke="${color}" stroke-width="2" stroke-linejoin="round" stroke-linecap="round"></path>` : ""}
                ${dots}
                ${xTicks}
            `;

            const historyHintHtml = valid.length === 1
                ? `<div class="chart-history-hint">Waiting for telemetry history — 1 reading recorded so far.</div>`
                : "";

            let svg = wrapper.querySelector("svg.chart-svg");
            if (!svg) {
                wrapper.innerHTML = `${legendHtml}<svg viewBox="0 0 ${width} ${height}" class="chart-svg" role="img" aria-label="${esc(seriesName)}"></svg>${historyHintHtml}`;
                svg = wrapper.querySelector("svg.chart-svg");
            } else {
                const legendEl = wrapper.querySelector(".chart-legend-bar");
                if (legendEl) {
                    legendEl.outerHTML = legendHtml;
                }
                const existingHint = wrapper.querySelector(".chart-history-hint");
                if (historyHintHtml) {
                    if (existingHint) {
                        existingHint.outerHTML = historyHintHtml;
                    } else {
                        svg.insertAdjacentHTML("afterend", historyHintHtml);
                    }
                } else if (existingHint) {
                    existingHint.remove();
                }
            }
            svg.setAttribute("viewBox", `0 0 ${width} ${height}`);
            svg.innerHTML = svgMarkup;
            bindTooltips(svg);
        },

        renderBarChart(container, items, options = {}) {
            if (!container) {
                return;
            }
            const unit = options.unit || "";
            const decimals = options.decimals ?? 1;
            const height = options.height || 215;

            if (!Array.isArray(items) || items.length === 0) {
                container.innerHTML = `<div class="chart-empty">${esc(options.emptyText || "No data available yet.")}</div>`;
                return;
            }

            const wrapper = ensureHost(container, "chart-frame");
            const values = items.map((item) => (Number.isFinite(item.value) ? item.value : 0));
            const maxVal = options.maxValue != null ? options.maxValue : Math.max(...values, 1);
            const minVal = options.minValue != null ? options.minValue : 0;
            const range = Math.max(maxVal - minVal, 1);

            const maxLabelLen = items.reduce((max, item) => Math.max(max, String(item.label || "").length), 0);
            const minSlotW = Math.max(48, Math.min(maxLabelLen * 7.2 + 14, 92));
            const width = Math.max(460, items.length * minSlotW + 56);
            const padLeft = 40;
            const padRight = 16;
            const padTop = 22;
            const padBottom = 40;
            const plotW = width - padLeft - padRight;
            const plotH = height - padTop - padBottom;
            const slot = plotW / items.length;
            const barW = Math.min(Math.max(slot * 0.56, 18), 44);

            const grid = [0, 0.5, 1].map((ratio) => {
                const y = padTop + plotH - ratio * plotH;
                const tickRaw = minVal + ratio * range;
                const tickVal = Number.isInteger(tickRaw) ? String(tickRaw) : tickRaw.toFixed(decimals === 0 ? 1 : 0);
                return `
                    <line x1="${padLeft}" y1="${y.toFixed(1)}" x2="${width - padRight}" y2="${y.toFixed(1)}" stroke="rgba(168,174,168,0.12)" stroke-dasharray="${ratio === 0 ? "" : "3 3"}"></line>
                    <text x="${padLeft - 6}" y="${(y + 3).toFixed(1)}" text-anchor="end" fill="#A8AEA8" font-size="9.5">${tickVal}</text>
                `;
            }).join("");

            const bars = items.map((item, idx) => {
                const rawVal = Number.isFinite(item.value) ? item.value : 0;
                const norm = Math.min(Math.max((rawVal - minVal) / range, 0), 1);
                const h = rawVal <= minVal ? 3 : Math.max(norm * plotH, 4);
                const x = padLeft + idx * slot + (slot - barW) / 2;
                const y = padTop + plotH - h;
                const color = rawVal <= minVal && item.zeroColor ? item.zeroColor : (item.color || "#C77D45");
                const label = String(item.label || "").slice(0, 14);
                const valLabel = Number.isFinite(item.value) ? `${item.value.toFixed(decimals)}${unit}` : "—";
                const tipBody = item.tooltipValue || valLabel;
                const tip = `<strong>${esc(item.tooltipTitle || item.label)}</strong><br>${esc(tipBody)}${item.subtitle ? `<br><span style="color:#94A3B8">${esc(item.subtitle)}</span>` : ""}`;
                return `
                    <rect x="${x.toFixed(1)}" y="${y.toFixed(1)}" width="${barW.toFixed(1)}" height="${h.toFixed(1)}" rx="5" fill="${color}" class="chart-hit chart-bar" data-tip="${esc(tip)}"></rect>
                    <text x="${(x + barW / 2).toFixed(1)}" y="${Math.max(y - 5, 11).toFixed(1)}" text-anchor="middle" fill="#F2F0EB" font-size="9.5" font-weight="600">${esc(valLabel)}</text>
                    <text x="${(x + barW / 2).toFixed(1)}" y="${(height - 14).toFixed(1)}" text-anchor="middle" fill="#A8AEA8" font-size="9.2">${esc(label)}</text>
                `;
            }).join("");

            const legendHtml = options.legend
                ? `<div class="chart-legend-bar">${options.legend.map((l) => `<span class="legend-item"><span class="legend-dot" style="background:${l.color};"></span>${esc(l.label)}</span>`).join("")}</div>`
                : "";

            let scrollBox = wrapper.querySelector(".chart-scroll");
            let svg = wrapper.querySelector("svg.chart-svg");
            if (!svg) {
                wrapper.innerHTML = `${legendHtml}<div class="chart-scroll"><svg viewBox="0 0 ${width} ${height}" class="chart-svg chart-svg-wide" role="img" aria-label="${esc(options.ariaLabel || 'Bar chart')}"></svg></div>`;
                scrollBox = wrapper.querySelector(".chart-scroll");
                svg = scrollBox.querySelector("svg.chart-svg");
            } else {
                const legendEl = wrapper.querySelector(".chart-legend-bar");
                if (legendHtml) {
                    if (legendEl) {
                        legendEl.outerHTML = legendHtml;
                    } else {
                        wrapper.insertAdjacentHTML("afterbegin", legendHtml);
                    }
                } else if (legendEl) {
                    legendEl.remove();
                }
            }
            svg.setAttribute("viewBox", `0 0 ${width} ${height}`);
            svg.style.minWidth = items.length > 5 ? `${width}px` : "100%";
            svg.innerHTML = `${grid}${bars}`;
            bindTooltips(svg);
        },

        renderDonutChart(container, segments, options = {}) {
            if (!container) {
                return;
            }
            const total = segments.reduce((sum, s) => sum + (s.value > 0 ? s.value : 0), 0);
            if (total === 0) {
                container.innerHTML = `<div class="chart-empty">${esc(options.emptyText || "No data available yet.")}</div>`;
                return;
            }

            const wrapper = ensureHost(container, "donut-layout");
            const radius = 52;
            const circumference = 2 * Math.PI * radius;
            let offset = 0;

            const circles = segments.filter((s) => s.value > 0).map((seg) => {
                const len = (seg.value / total) * circumference;
                const pct = ((seg.value / total) * 100).toFixed(0);
                const tip = `<strong>${esc(seg.label)}</strong><br>${seg.value} (${pct}%)`;
                const svgPart = `
                    <circle
                        cx="72" cy="72" r="${radius}"
                        fill="none"
                        stroke="${seg.color}"
                        stroke-width="18"
                        stroke-dasharray="${len.toFixed(2)} ${(circumference - len).toFixed(2)}"
                        stroke-dashoffset="${(-offset).toFixed(2)}"
                        transform="rotate(-90 72 72)"
                        class="chart-hit"
                        data-tip="${esc(tip)}"
                    ></circle>
                `;
                offset += len;
                return svgPart;
            }).join("");

            const centerLabel = options.centerLabel || "VEHICLES";
            const legend = segments.map((seg) => `
                <div class="donut-legend-row">
                    <span class="legend-dot" style="background:${seg.color};"></span>
                    <span>${esc(seg.label)}</span>
                    <strong class="tabular">${seg.value}</strong>
                </div>
            `).join("");

            let svg = wrapper.querySelector("svg.donut-svg");
            if (!svg) {
                wrapper.innerHTML = `<svg viewBox="0 0 144 144" class="donut-svg" role="img" aria-label="${esc(options.ariaLabel || 'Doughnut chart')}"></svg><div class="donut-legend"></div>`;
                svg = wrapper.querySelector("svg.donut-svg");
            }
            svg.innerHTML = `
                <circle cx="72" cy="72" r="${radius}" fill="none" stroke="rgba(168,174,168,0.12)" stroke-width="18"></circle>
                ${circles}
                <text x="72" y="69" text-anchor="middle" fill="#F2F0EB" font-size="22" font-weight="800">${total}</text>
                <text x="72" y="86" text-anchor="middle" fill="#A8AEA8" font-size="9">${esc(centerLabel)}</text>
            `;
            const legendEl = wrapper.querySelector(".donut-legend");
            if (legendEl) {
                legendEl.innerHTML = legend;
            }
            bindTooltips(svg);
        },

        shortTimestamp,
    };
})();
