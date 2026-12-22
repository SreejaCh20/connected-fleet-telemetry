document.addEventListener("DOMContentLoaded", () => {
    // Handle background highway video gracefully (respects prefers-reduced-motion).
    const bgVideo = document.getElementById("fleet-bg-video");
    if (bgVideo) {
        const reduceMotion = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
        if (reduceMotion) {
            bgVideo.pause();
        } else {
            bgVideo.muted = true;
            const playPromise = bgVideo.play?.();
            if (playPromise && typeof playPromise.catch === "function") {
                playPromise.catch(() => {});
            }
        }
    }

    // Eye / eye-off password visibility toggles on login and signup forms.
    document.querySelectorAll("[data-toggle-password]").forEach((button) => {
        button.addEventListener("click", () => {
            const targetId = button.dataset.togglePassword;
            const input = document.getElementById(targetId);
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

    const notice = document.getElementById("auth-client-notice");
    const loginForm = document.getElementById("login-form");
    if (loginForm) {
        loginForm.addEventListener("submit", (event) => {
            const email = document.getElementById("login-email")?.value.trim() || "";
            const password = document.getElementById("login-password")?.value || "";
            if (!email || !password) {
                event.preventDefault();
                showAuthError(notice, "Please enter both your email address and password.");
                return;
            }
            if (!isBasicEmail(email)) {
                event.preventDefault();
                showAuthError(notice, "Please enter a valid email address.");
                return;
            }
            hideAuthError(notice);
            setSubmitLoading(loginForm, "Signing in…");
        });
    }

    const signupForm = document.getElementById("signup-form");
    if (signupForm) {
        signupForm.addEventListener("submit", (event) => {
            const fullName = document.getElementById("signup-name")?.value.trim() || "";
            const email = document.getElementById("signup-email")?.value.trim() || "";
            const password = document.getElementById("signup-password")?.value || "";
            const confirmPassword = document.getElementById("signup-confirm-password")?.value || "";

            if (fullName.length < 2) {
                event.preventDefault();
                showAuthError(notice, "Full name must be at least 2 characters long.");
                return;
            }
            if (!isBasicEmail(email)) {
                event.preventDefault();
                showAuthError(notice, "Please enter a valid email address.");
                return;
            }
            const passwordError = validateClientPassword(password);
            if (passwordError) {
                event.preventDefault();
                showAuthError(notice, passwordError);
                return;
            }
            if (password !== confirmPassword) {
                event.preventDefault();
                showAuthError(notice, "Passwords do not match.");
                return;
            }
            hideAuthError(notice);
            setSubmitLoading(signupForm, "Creating account…");
        });
    }
});

function setSubmitLoading(form, label) {
    const button = form.querySelector('button[type="submit"]');
    if (!button) {
        return;
    }
    button.disabled = true;
    button.innerHTML = `<span class="btn-spinner" aria-hidden="true"></span>${label}`;
}

function isBasicEmail(value) {
    return /^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(value);
}

function validateClientPassword(password) {
    if (password.length < 8) {
        return "Password must be at least 8 characters long.";
    }
    if (!/[A-Z]/.test(password)) {
        return "Password must include at least one uppercase letter.";
    }
    if (!/[a-z]/.test(password)) {
        return "Password must include at least one lowercase letter.";
    }
    if (!/[0-9]/.test(password)) {
        return "Password must include at least one number.";
    }
    if (!/[^A-Za-z0-9]/.test(password)) {
        return "Password must include at least one special character.";
    }
    return null;
}

function showAuthError(element, message) {
    if (!element) {
        return;
    }
    element.hidden = false;
    element.textContent = message;
}

function hideAuthError(element) {
    if (!element) {
        return;
    }
    element.hidden = true;
    element.textContent = "";
}
