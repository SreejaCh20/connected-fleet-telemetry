document.addEventListener("DOMContentLoaded", () => {
    const form = document.getElementById("vehicle-form");
    const tableBody = document.getElementById("vehicle-table-body");
    if (!form || !tableBody) {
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

    form.addEventListener("submit", async (event) => {
        event.preventDefault();
        await registerVehicle();
    });

    refreshButton.addEventListener("click", () => {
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
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({
                    vehicle_id: vehicleId,
                    vehicle_model: vehicleModel,
                    registration_number: registrationNumber,
                }),
            });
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
        refreshButton.disabled = true;
        try {
            const response = await fetch("/api/vehicles");
            const payload = await readJson(response);
            if (!response.ok || !Array.isArray(payload.vehicles)) {
                throw new Error("Vehicle list request failed");
            }
            renderVehicles(payload.vehicles);
            hideNotice(listNotice);
        } catch (_error) {
            vehicleCount.textContent = "The vehicle list could not be loaded.";
            tableBody.innerHTML = '<tr><td colspan="5" class="table-empty">Refresh to try loading the roster again.</td></tr>';
            showNotice(listNotice, "The vehicle list could not be loaded.", "error");
        } finally {
            refreshButton.disabled = false;
        }
    }

    function renderVehicles(vehicles) {
        const count = vehicles.length;
        vehicleCount.textContent = count === 1 ? "1 vehicle registered." : `${count} vehicles registered.`;

        if (count === 0) {
            tableBody.innerHTML = '<tr><td colspan="5" class="table-empty">No vehicles registered yet.</td></tr>';
            return;
        }

        tableBody.innerHTML = vehicles.map((vehicle) => `
            <tr>
                <td>${escapeHtml(vehicle.vehicle_id)}</td>
                <td>${escapeHtml(vehicle.vehicle_model)}</td>
                <td>${escapeHtml(vehicle.registration_number || "—")}</td>
                <td><span class="status-pill">${escapeHtml(vehicle.status || "Active")}</span></td>
                <td>${escapeHtml(formatTimestamp(vehicle.created_at))}</td>
            </tr>
        `).join("");
    }

    function setBusy(isBusy) {
        registerButton.disabled = isBusy;
        registerButton.textContent = isBusy ? "Registering…" : "Register Vehicle";
    }

    function isMissingFields(payload) {
        const message = String(payload.message || payload.error || "").toLowerCase();
        return message.includes("required") || message.includes("missing");
    }
});

function showNotice(element, message, tone) {
    element.hidden = false;
    element.className = `notice is-${tone}`;
    element.textContent = message;
}

function hideNotice(element) {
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

function escapeHtml(value) {
    return String(value)
        .replaceAll("&", "&amp;")
        .replaceAll("<", "&lt;")
        .replaceAll(">", "&gt;")
        .replaceAll('"', "&quot;")
        .replaceAll("'", "&#39;");
}
