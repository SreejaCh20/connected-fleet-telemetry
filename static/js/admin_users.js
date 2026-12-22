document.addEventListener("DOMContentLoaded", () => {
    if (document.body.dataset.page !== "admin_users") {
        return;
    }

    const refreshButton = document.getElementById("users-refresh-button");
    const tableBody = document.getElementById("users-table-body");
    const usersCount = document.getElementById("users-count");
    const notice = document.getElementById("users-notice");
    const createForm = document.getElementById("admin-create-user-form");
    const createNotice = document.getElementById("create-user-notice");
    const createBtn = document.getElementById("cu-submit");
    const createRoleSelect = document.getElementById("cu-role");
    const createVehicleWrap = document.getElementById("cu-vehicle-wrap");
    const createVehicleSelect = document.getElementById("cu-vehicle");

    const kpiTotal = document.getElementById("users-kpi-total");
    const kpiActiveManagers = document.getElementById("users-kpi-active-managers");
    const kpiInactive = document.getElementById("users-kpi-inactive");
    const kpiAdmins = document.getElementById("users-kpi-admins");

    let allVehicles = [];

    if (!tableBody) {
        return;
    }

    createRoleSelect?.addEventListener("change", () => {
        if (createVehicleWrap) {
            createVehicleWrap.style.display = createRoleSelect.value === "driver" ? "" : "none";
        }
    });

    refreshButton?.addEventListener("click", () => loadAll());

    createForm?.addEventListener("submit", async (event) => {
        event.preventDefault();
        const role = document.getElementById("cu-role").value;
        const payload = {
            full_name: document.getElementById("cu-name").value.trim(),
            email: document.getElementById("cu-email").value.trim(),
            password: document.getElementById("cu-password").value,
            role,
            assigned_vehicle_id: role === "driver" ? (createVehicleSelect?.value || null) : null,
        };
        if (!payload.full_name || !payload.email || !payload.password) {
            showNotice(createNotice, "Name, email, and password are required.", "error");
            return;
        }
        createBtn.disabled = true;
        try {
            const response = await fetch("/api/admin/users", {
                method: "POST",
                headers: {
                    "Content-Type": "application/json",
                    "X-CSRF-Token": getCsrfToken(),
                },
                body: JSON.stringify(payload),
            });
            if (handleUnauthorized(response)) return;
            const data = await readJson(response);
            if (!response.ok) {
                throw new Error(data.message || "Could not create user.");
            }
            showNotice(createNotice, `Created ${data.user.role_label} account for ${data.user.full_name}.`, "success");
            createForm.reset();
            if (createVehicleWrap) createVehicleWrap.style.display = "";
            await loadAll();
        } catch (error) {
            showNotice(createNotice, error.message || "Create failed.", "error");
        } finally {
            createBtn.disabled = false;
        }
    });

    tableBody.addEventListener("click", async (event) => {
        const toggleBtn = event.target.closest("[data-action='toggle-user']");
        if (toggleBtn) {
            await updateUserStatus(toggleBtn.dataset.userId, toggleBtn.dataset.nextActive === "true", toggleBtn);
            return;
        }
        const roleBtn = event.target.closest("[data-action='save-role']");
        if (roleBtn) {
            const userId = roleBtn.dataset.userId;
            const select = document.getElementById(`role-select-${userId}`);
            if (select) await updateUserRole(userId, select.value, roleBtn);
            return;
        }
        const assignBtn = event.target.closest("[data-action='save-vehicle']");
        if (assignBtn) {
            const userId = assignBtn.dataset.userId;
            const select = document.getElementById(`vehicle-select-${userId}`);
            if (select) await assignVehicle(userId, select.value, assignBtn);
        }
    });

    loadAll();

    async function loadAll() {
        if (refreshButton) {
            refreshButton.disabled = true;
            refreshButton.textContent = "Refreshing…";
        }
        try {
            const [usersRes, vehiclesRes] = await Promise.all([
                fetch("/api/admin/users"),
                fetch("/api/vehicles"),
            ]);
            if (handleUnauthorized(usersRes) || handleUnauthorized(vehiclesRes)) return;
            const [usersData, vehiclesData] = await Promise.all([
                readJson(usersRes),
                readJson(vehiclesRes),
            ]);
            if (!usersRes.ok || !Array.isArray(usersData.users)) {
                throw new Error(usersData.message || "Could not load platform accounts.");
            }
            allVehicles = Array.isArray(vehiclesData.vehicles) ? vehiclesData.vehicles : [];
            populateCreateVehicleOptions(usersData.users);
            renderSummary(usersData.users);
            renderUsers(usersData.users);
            hideNotice(notice);
        } catch (error) {
            usersCount.textContent = "Could not load accounts.";
            tableBody.innerHTML = '<tr><td colspan="7" class="table-empty">Failed to load users. Click Refresh Users to retry.</td></tr>';
            showNotice(notice, error.message || "Failed to load user accounts.", "error");
        } finally {
            if (refreshButton) {
                refreshButton.disabled = false;
                refreshButton.textContent = "Refresh Users";
            }
        }
    }

    function populateCreateVehicleOptions(users) {
        if (!createVehicleSelect) return;
        const taken = new Set(
            users
                .filter((u) => u.role === "driver" && u.is_active && u.assigned_vehicle_id)
                .map((u) => u.assigned_vehicle_id)
        );
        const current = createVehicleSelect.value;
        const options = ['<option value="">Unassigned</option>'];
        for (const v of allVehicles) {
            const id = escapeHtml(v.vehicle_id);
            const label = `${id} · ${escapeHtml(v.vehicle_model)}${taken.has(v.vehicle_id) ? " (assigned)" : ""}`;
            options.push(`<option value="${id}" ${taken.has(v.vehicle_id) ? "disabled" : ""}>${label}</option>`);
        }
        createVehicleSelect.innerHTML = options.join("");
        createVehicleSelect.value = current;
    }

    function renderSummary(users) {
        let activeManagers = 0;
        let inactiveCount = 0;
        let adminCount = 0;
        let driverCount = 0;

        for (const user of users) {
            if (!user.is_active) inactiveCount += 1;
            if (user.role === "admin") adminCount += 1;
            else if (user.role === "fleet_manager" && user.is_active) activeManagers += 1;
            else if (user.role === "driver") driverCount += 1;
        }

        kpiTotal.textContent = String(users.length);
        kpiActiveManagers.textContent = String(activeManagers);
        kpiInactive.textContent = String(inactiveCount);
        kpiAdmins.textContent = `${driverCount} / ${adminCount}`;
    }

    function renderUsers(users) {
        const count = users.length;
        usersCount.textContent = count === 1 ? "1 account registered." : `${count} accounts registered.`;

        if (count === 0) {
            tableBody.innerHTML = '<tr><td colspan="7" class="table-empty">No accounts found.</td></tr>';
            return;
        }

        tableBody.innerHTML = users.map((user) => {
            const isAdmin = user.role === "admin";
            const isDriver = user.role === "driver";
            const statusClass = user.is_active ? "is-active" : "is-critical";
            const statusText = user.is_active ? "Active" : "Inactive";

            const roleCell = isAdmin
                ? '<span class="role-badge is-admin">Admin</span>'
                : `
                    <div class="header-actions" style="gap:6px;flex-wrap:nowrap;">
                        <select id="role-select-${escapeHtml(user.id)}" class="inline-select">
                            <option value="driver" ${isDriver ? "selected" : ""}>Driver</option>
                            <option value="fleet_manager" ${user.role === "fleet_manager" ? "selected" : ""}>Fleet Manager</option>
                        </select>
                        <button class="btn btn-secondary btn-sm" type="button" data-action="save-role" data-user-id="${escapeHtml(user.id)}">Set</button>
                    </div>
                `;

            let vehicleCell = '<span class="muted">—</span>';
            if (isDriver) {
                const opts = ['<option value="">Unassigned</option>'].concat(
                    allVehicles.map((v) => {
                        const vid = escapeHtml(v.vehicle_id);
                        const selected = user.assigned_vehicle_id === v.vehicle_id ? "selected" : "";
                        return `<option value="${vid}" ${selected}>${vid} · ${escapeHtml(v.vehicle_model)}</option>`;
                    })
                ).join("");
                const assignedLabel = user.assigned_vehicle_id
                    ? `<div class="muted" style="font-size:0.75rem;margin-top:4px;">Assigned: <strong class="mono">${escapeHtml(user.assigned_vehicle_id)}</strong>${user.assigned_vehicle_model ? ` · ${escapeHtml(user.assigned_vehicle_model)}` : ""}</div>`
                    : '<div class="muted" style="font-size:0.75rem;margin-top:4px;">No vehicle assigned</div>';
                vehicleCell = `
                    <div>
                        <div class="header-actions" style="gap:6px;flex-wrap:nowrap;">
                            <select id="vehicle-select-${escapeHtml(user.id)}" class="inline-select" style="max-width:190px;">${opts}</select>
                            <button class="btn btn-primary btn-sm" type="button" data-action="save-vehicle" data-user-id="${escapeHtml(user.id)}">Assign</button>
                        </div>
                        ${assignedLabel}
                    </div>
                `;
            }

            const actionHtml = isAdmin
                ? '<span class="muted">Protected</span>'
                : user.is_active
                    ? `<button class="btn btn-deactivate btn-sm" type="button" data-action="toggle-user" data-user-id="${escapeHtml(user.id)}" data-next-active="false">Deactivate</button>`
                    : `<button class="btn btn-resolve btn-sm" type="button" data-action="toggle-user" data-user-id="${escapeHtml(user.id)}" data-next-active="true">Activate</button>`;

            return `
                <tr>
                    <td><strong>${escapeHtml(user.full_name)}</strong></td>
                    <td class="mono">${escapeHtml(user.email)}</td>
                    <td>${roleCell}</td>
                    <td>${vehicleCell}</td>
                    <td><span class="status-pill ${statusClass}">${statusText}</span></td>
                    <td>${escapeHtml(formatTimestamp(user.created_at))}</td>
                    <td>${actionHtml}</td>
                </tr>
            `;
        }).join("");
    }

    async function assignVehicle(userId, vehicleId, button) {
        button.disabled = true;
        try {
            const response = await fetch(`/api/admin/users/${encodeURIComponent(userId)}/assign-vehicle`, {
                method: "POST",
                headers: {
                    "Content-Type": "application/json",
                    "X-CSRF-Token": getCsrfToken(),
                },
                body: JSON.stringify({ vehicle_id: vehicleId || null }),
            });
            if (handleUnauthorized(response)) return;
            const data = await readJson(response);
            if (!response.ok) {
                throw new Error(data.message || "Could not assign vehicle.");
            }
            showNotice(notice, data.message || "Vehicle assignment updated.", "success");
            await loadAll();
        } catch (error) {
            showNotice(notice, error.message || "Assignment failed.", "error");
        } finally {
            button.disabled = false;
        }
    }

    async function updateUserRole(userId, nextRole, button) {
        button.disabled = true;
        try {
            const response = await fetch(`/api/admin/users/${encodeURIComponent(userId)}/role`, {
                method: "POST",
                headers: {
                    "Content-Type": "application/json",
                    "X-CSRF-Token": getCsrfToken(),
                },
                body: JSON.stringify({ role: nextRole }),
            });
            if (handleUnauthorized(response)) return;
            const payload = await readJson(response);
            if (!response.ok) {
                throw new Error(payload.message || "Could not update role.");
            }
            showNotice(notice, payload.message || "Role updated.", "success");
            await loadAll();
        } catch (error) {
            showNotice(notice, error.message || "Role update failed.", "error");
        } finally {
            button.disabled = false;
        }
    }

    async function updateUserStatus(userId, nextActive, button) {
        button.disabled = true;
        const originalText = button.textContent;
        button.textContent = "Updating…";
        try {
            const response = await fetch(`/api/admin/users/${encodeURIComponent(userId)}/status`, {
                method: "POST",
                headers: {
                    "Content-Type": "application/json",
                    "X-CSRF-Token": getCsrfToken(),
                },
                body: JSON.stringify({ is_active: nextActive }),
            });
            if (handleUnauthorized(response)) return;
            const payload = await readJson(response);
            if (!response.ok) {
                throw new Error(payload.message || "Could not update account status.");
            }
            showNotice(notice, payload.message || "Account status updated.", "success");
            await loadAll();
        } catch (error) {
            showNotice(notice, error.message || "Failed to update account status.", "error");
            button.disabled = false;
            button.textContent = originalText;
        }
    }
});
