(function () {
  "use strict";

  var EMAIL_RE = /^[^@\s]+@[^@\s]+\.[^@\s]+$/;

  function getCookie(name) {
    var pattern = new RegExp("(?:^|;\\s*)" + name + "=([^;]*)");
    var match = document.cookie.match(pattern);
    return match ? decodeURIComponent(match[1]) : "";
  }

  function showError(form, message) {
    var errorEl = form.querySelector(".auth-error");
    if (!errorEl) {
      return;
    }
    errorEl.textContent = message;
    errorEl.hidden = false;
  }

  function clearError(form) {
    var errorEl = form.querySelector(".auth-error");
    if (!errorEl) {
      return;
    }
    errorEl.textContent = "";
    errorEl.hidden = true;
  }

  function postJson(url, payload) {
    var csrf = getCookie("csrf_token");
    return fetch(url, {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        "X-CSRF-Token": csrf,
      },
      body: JSON.stringify(payload),
    });
  }

  async function submitAuthForm(form) {
    clearError(form);
    var formType = form.getAttribute("data-form");
    var msgRequired = form.getAttribute("data-msg-required") || "";
    var msgEmail = form.getAttribute("data-msg-email") || "";
    var msgPassword = form.getAttribute("data-msg-password") || "";
    var msgMismatch = form.getAttribute("data-msg-mismatch") || "";
    var msgUnavailable = form.getAttribute("data-msg-unavailable") || "";

    var formData = new FormData(form);
    var endpoint = "";
    var payload = {};

    if (formType === "login") {
      var loginEmail = String(formData.get("email") || "").trim();
      var loginPassword = String(formData.get("password") || "");
      if (!loginEmail || !loginPassword) {
        showError(form, msgRequired);
        return;
      }
      if (!EMAIL_RE.test(loginEmail)) {
        showError(form, msgEmail);
        return;
      }
      endpoint = "/auth/login";
      payload = { email: loginEmail, password: loginPassword };
    } else if (formType === "register") {
      var firstName = String(formData.get("first_name") || "").trim();
      var lastName = String(formData.get("last_name") || "").trim();
      var profession = String(formData.get("profession") || "").trim();
      var regEmail = String(formData.get("email") || "").trim();
      var regPassword = String(formData.get("password") || "");
      if (!firstName || !lastName || !profession || !regEmail || !regPassword) {
        showError(form, msgRequired);
        return;
      }
      if (!EMAIL_RE.test(regEmail)) {
        showError(form, msgEmail);
        return;
      }
      if (regPassword.length < 8) {
        showError(form, msgPassword);
        return;
      }
      endpoint = "/auth/register";
      payload = {
        first_name: firstName,
        last_name: lastName,
        profession: profession,
        email: regEmail,
        password: regPassword,
      };
    } else if (formType === "forgot") {
      var forgotEmail = String(formData.get("email") || "").trim();
      if (!forgotEmail) {
        showError(form, msgRequired);
        return;
      }
      if (!EMAIL_RE.test(forgotEmail)) {
        showError(form, msgEmail);
        return;
      }
      endpoint = "/auth/password/forgot";
      payload = { email: forgotEmail };
    } else if (formType === "reset") {
      var newPassword = String(formData.get("new_password") || "");
      var confirmPassword = String(formData.get("confirm_password") || "");
      if (!newPassword || !confirmPassword) {
        showError(form, msgRequired);
        return;
      }
      if (newPassword.length < 8) {
        showError(form, msgPassword);
        return;
      }
      if (newPassword !== confirmPassword) {
        showError(form, msgMismatch);
        return;
      }
      endpoint = "/auth/password/reset";
      payload = { new_password: newPassword };
    } else if (formType === "guest") {
      endpoint = "/auth/guest";
      payload = {};
    } else {
      return;
    }

    var submitBtn = form.querySelector('button[type="submit"]');
    if (submitBtn) {
      submitBtn.disabled = true;
    }

    try {
      var response = await postJson(endpoint, payload);
      var data = {};
      try {
        data = await response.json();
      } catch (_err) {
        data = {};
      }

      if (!response.ok) {
        if (formType === "reset" && response.status === 401) {
          var invalidBox = document.getElementById("reset-invalid-link");
          var resetLead = document.getElementById("reset-lead");
          if (invalidBox) {
            form.hidden = true;
            if (resetLead) {
              resetLead.hidden = true;
            }
            invalidBox.hidden = false;
            return;
          }
        }
        var errMsg =
          typeof data.detail === "string" ? data.detail : msgUnavailable;
        showError(form, errMsg);
        return;
      }

      if (formType === "login" || formType === "reset" || formType === "guest") {
        var redirectUrl =
          formType === "guest" &&
          typeof data.redirect_url === "string" &&
          data.redirect_url
            ? data.redirect_url
            : "/";
        window.location.href = redirectUrl;
        return;
      }

      if (formType === "register") {
        var sentEmailEl = document.getElementById("register-sent-email");
        var regSuccessEl = document.getElementById("register-success");
        var regFooterEl = document.getElementById("register-footer");
        var guestTryForm = document.getElementById("guest-try-form");
        if (sentEmailEl) {
          sentEmailEl.textContent = payload.email;
        }
        form.hidden = true;
        if (guestTryForm) {
          guestTryForm.hidden = true;
        }
        if (regFooterEl) {
          regFooterEl.hidden = true;
        }
        if (regSuccessEl) {
          regSuccessEl.hidden = false;
        }
        return;
      }

      if (formType === "forgot") {
        var forgotSuccessEl = document.getElementById("forgot-success");
        var forgotLeadEl = document.getElementById("forgot-lead");
        form.hidden = true;
        if (forgotLeadEl) {
          forgotLeadEl.hidden = true;
        }
        if (forgotSuccessEl) {
          forgotSuccessEl.hidden = false;
        }
      }
    } catch (_networkErr) {
      showError(form, msgUnavailable);
    } finally {
      if (submitBtn) {
        submitBtn.disabled = false;
      }
    }
  }

  document.addEventListener("submit", function (event) {
    var target = event.target;
    if (!(target instanceof HTMLFormElement)) {
      return;
    }
    if (!target.hasAttribute("data-form")) {
      return;
    }
    event.preventDefault();
    submitAuthForm(target);
  });
})();
