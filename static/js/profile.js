document.addEventListener("DOMContentLoaded", () => {
    if (document.body.dataset.page !== "profile") {
        return;
    }

    const createdEl = document.getElementById("profile-created-at");
    if (createdEl && createdEl.dataset.utc) {
        createdEl.textContent = formatTimestamp(createdEl.dataset.utc);
    }

    // Eye / eye-off toggles for password fields.
    document.querySelectorAll("[data-toggle-password]").forEach((button) => {
        button.addEventListener("click", () => {
            const input = document.getElementById(button.dataset.togglePassword);
            if (!input) {
                return;
            }
            const reveal = input.type === "password";
            input.type = reveal ? "text" : "password";
            const eyeIcon = button.querySelector(".icon-eye");
            const eyeOffIcon = button.querySelector(".icon-eye-off");
            if (eyeIcon && eyeOffIcon) {
                eyeIcon.hidden = reveal;
                eyeOffIcon.hidden = !reveal;
            }
            const label = reveal ? "Hide password" : "Show password";
            button.setAttribute("aria-pressed", String(reveal));
            button.setAttribute("aria-label", label);
            button.setAttribute("title", label);
        });
    });

    const infoForm = document.getElementById("profile-info-form");
    const infoNotice = document.getElementById("profile-info-notice");
    const saveBtn = document.getElementById("profile-save-btn");
    const fullNameInput = document.getElementById("profile-full-name");

    const photoInput = document.getElementById("profile-photo-input");
    const uploadBtn = document.getElementById("profile-photo-upload-btn");
    const removeBtn = document.getElementById("profile-photo-remove-btn");
    const photoNotice = document.getElementById("profile-photo-notice");

    const passwordForm = document.getElementById("profile-password-form");
    const passwordNotice = document.getElementById("profile-password-notice");
    const passwordBtn = document.getElementById("profile-password-btn");

    // 1. Update display name
    infoForm?.addEventListener("submit", async (event) => {
        event.preventDefault();
        const fullName = (fullNameInput?.value || "").trim();
        if (fullName.length < 2) {
            showNotice(infoNotice, "Full name must be at least 2 characters long.", "error");
            return;
        }
        saveBtn.disabled = true;
        saveBtn.textContent = "Saving…";
        try {
            const response = await fetch("/api/profile", {
                method: "POST",
                credentials: "same-origin",
                headers: {
                    "Content-Type": "application/json",
                    "X-CSRF-Token": getCsrfToken(),
                },
                body: JSON.stringify({ full_name: fullName }),
            });
            if (handleUnauthorized(response)) {
                return;
            }
            const data = await readJson(response);
            if (!response.ok) {
                throw new Error(data.message || "Could not update your profile.");
            }
            syncUserUI(data.user);
            showNotice(infoNotice, data.message || "Profile updated successfully.", "success");
        } catch (error) {
            showNotice(infoNotice, error.message || "Profile update failed.", "error");
        } finally {
            saveBtn.disabled = false;
            saveBtn.textContent = "Save Changes";
        }
    });

    // 2. Upload profile photo
    uploadBtn?.addEventListener("click", () => photoInput?.click());

    photoInput?.addEventListener("change", async () => {
        const file = photoInput.files?.[0];
        if (!file) {
            return;
        }
        if (file.size > 2 * 1024 * 1024) {
            showNotice(photoNotice, "Profile photo must be 2 MB or smaller.", "error");
            photoInput.value = "";
            return;
        }
        uploadBtn.disabled = true;
        uploadBtn.textContent = "Uploading…";
        try {
            const formData = new FormData();
            formData.append("photo", file);
            const response = await fetch("/api/profile/photo", {
                method: "POST",
                credentials: "same-origin",
                headers: { "X-CSRF-Token": getCsrfToken() },
                body: formData,
            });
            if (handleUnauthorized(response)) {
                return;
            }
            const data = await readJson(response);
            if (!response.ok) {
                throw new Error(data.message || "Could not upload profile photo.");
            }
            syncUserUI(data.user);
            showNotice(photoNotice, data.message || "Profile photo updated successfully.", "success");
        } catch (error) {
            showNotice(photoNotice, error.message || "Photo upload failed.", "error");
        } finally {
            uploadBtn.disabled = false;
            uploadBtn.textContent = "Upload Photo";
            photoInput.value = "";
        }
    });

    // 3. Remove profile photo
    removeBtn?.addEventListener("click", async () => {
        removeBtn.disabled = true;
        try {
            const response = await fetch("/api/profile/photo", {
                method: "DELETE",
                credentials: "same-origin",
                headers: { "X-CSRF-Token": getCsrfToken() },
            });
            if (handleUnauthorized(response)) {
                return;
            }
            const data = await readJson(response);
            if (!response.ok) {
                throw new Error(data.message || "Could not remove profile photo.");
            }
            syncUserUI(data.user);
            showNotice(photoNotice, data.message || "Profile photo removed.", "info");
        } catch (error) {
            showNotice(photoNotice, error.message || "Could not remove profile photo.", "error");
        } finally {
            removeBtn.disabled = false;
        }
    });

    // 4. Change password
    passwordForm?.addEventListener("submit", async (event) => {
        event.preventDefault();
        const currentPassword = document.getElementById("current-password")?.value || "";
        const newPassword = document.getElementById("new-password")?.value || "";
        const confirmPassword = document.getElementById("confirm-password")?.value || "";

        if (!currentPassword || !newPassword || !confirmPassword) {
            showNotice(passwordNotice, "Please complete all three password fields.", "error");
            return;
        }
        if (newPassword !== confirmPassword) {
            showNotice(passwordNotice, "New password and confirm password do not match.", "error");
            return;
        }

        passwordBtn.disabled = true;
        passwordBtn.textContent = "Updating…";
        try {
            const response = await fetch("/api/profile/password", {
                method: "POST",
                credentials: "same-origin",
                headers: {
                    "Content-Type": "application/json",
                    "X-CSRF-Token": getCsrfToken(),
                },
                body: JSON.stringify({
                    current_password: currentPassword,
                    new_password: newPassword,
                    confirm_password: confirmPassword,
                }),
            });
            if (handleUnauthorized(response)) {
                return;
            }
            const data = await readJson(response);
            if (!response.ok) {
                throw new Error(data.message || "Could not change password.");
            }
            if (data.csrf_token) {
                const meta = document.querySelector('meta[name="csrf-token"]');
                if (meta) {
                    meta.setAttribute("content", data.csrf_token);
                }
                document.querySelectorAll('input[name="csrf_token"]').forEach((input) => {
                    input.value = data.csrf_token;
                });
            }
            passwordForm.reset();
            showNotice(passwordNotice, data.message || "Password changed successfully.", "success");
        } catch (error) {
            showNotice(passwordNotice, error.message || "Password change failed.", "error");
        } finally {
            passwordBtn.disabled = false;
            passwordBtn.textContent = "Update Password";
        }
    });

    function syncUserUI(user) {
        if (!user) {
            return;
        }
        const initial = (user.full_name || "U").trim().slice(0, 1).toUpperCase();
        const heroName = document.getElementById("profile-hero-name");
        const sidebarName = document.getElementById("sidebar-user-name");
        if (heroName) heroName.textContent = user.full_name;
        if (fullNameInput) fullNameInput.value = user.full_name;
        if (sidebarName) {
            sidebarName.textContent = user.full_name;
            sidebarName.setAttribute("title", user.full_name);
        }

        const heroImg = document.getElementById("profile-avatar-img");
        const heroInitial = document.getElementById("profile-avatar-initial");
        const sidebarAvatar = document.getElementById("sidebar-user-avatar");

        if (user.profile_photo_url) {
            const cacheBusted = `${user.profile_photo_url}?t=${Date.now()}`;
            if (heroImg) {
                heroImg.src = cacheBusted;
                heroImg.alt = user.full_name;
                heroImg.hidden = false;
            }
            if (heroInitial) heroInitial.hidden = true;
            if (removeBtn) removeBtn.hidden = false;
            if (sidebarAvatar) {
                sidebarAvatar.innerHTML = `<img src="${escapeHtml(cacheBusted)}" alt="">`;
            }
        } else {
            if (heroImg) {
                heroImg.src = "";
                heroImg.hidden = true;
            }
            if (heroInitial) {
                heroInitial.textContent = initial;
                heroInitial.hidden = false;
            }
            if (removeBtn) removeBtn.hidden = true;
            if (sidebarAvatar) {
                sidebarAvatar.textContent = initial;
            }
        }
    }
});
