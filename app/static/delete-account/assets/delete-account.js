(() => {
  "use strict";

  let config = {};
  try {
    config = JSON.parse(document.body.dataset.config || "{}");
  } catch {
    config = {};
  }
  window.PrettyCashDeletionConfig = config;

  const views = {
    loading: document.getElementById("loading-view"),
    request: document.getElementById("request-view"),
    inbox: document.getElementById("inbox-view"),
    confirm: document.getElementById("confirm-view"),
    error: document.getElementById("error-view"),
    success: document.getElementById("success-panel"),
  };

  const form = document.getElementById("delete-form");
  const emailInput = document.getElementById("email");
  const confirmInput = document.getElementById("confirm");
  const finalConfirm = document.getElementById("final-confirm");
  const submitButton = document.getElementById("submit-button");
  const deleteButton = document.getElementById("delete-account");
  const deleteError = document.getElementById("delete-error");
  const disabledNote = document.getElementById("deletion-disabled-note");
  const inboxEmail = document.getElementById("inbox-email");
  const confirmEmail = document.getElementById("confirm-email");
  const errorTitle = document.getElementById("error-title");
  const errorCopy = document.getElementById("error-copy");
  const retryButton = document.getElementById("retry-button");
  const useDifferentEmail = document.getElementById("use-different-email");
  const cancelConfirm = document.getElementById("cancel-confirm");

  let supabase = null;

  const show = (name) => {
    Object.entries(views).forEach(([key, view]) => {
      if (!view) return;
      view.hidden = key !== name;
    });
  };

  const showError = (title, copy, canRetry = true) => {
    errorTitle.textContent = title;
    errorCopy.textContent = copy;
    retryButton.hidden = !canRetry;
    show("error");
  };

  const signOutLocal = async () => {
    if (!supabase) return;
    try {
      await supabase.auth.signOut({ scope: "local" });
    } catch {
      // The local session may already be gone.
    }
  };

  const resetToRequest = async () => {
    await signOutLocal();
    form.reset();
    finalConfirm.checked = false;
    submitButton.disabled = false;
    submitButton.textContent = "Request account deletion";
    deleteButton.disabled = false;
    deleteButton.textContent = "Delete my account permanently";
    disabledNote.hidden = true;
    deleteError.hidden = true;
    show("request");
  };

  const setVerified = async () => {
    let user;
    try {
      const { data, error } = await supabase.auth.getUser();
      if (error || !data || !data.user) {
        await signOutLocal();
        showError(
          "We couldn't verify this account",
          "Use the app or contact support to delete this account.",
        );
        return;
      }
      user = data.user;
    } catch {
      await signOutLocal();
      showError(
        "We couldn't verify this account",
        "Use the app or contact support to delete this account.",
      );
      return;
    }

    try {
      const { data, error } = await supabase.auth.mfa.getAuthenticatorAssuranceLevel();
      if (error) {
        await signOutLocal();
        showError(
          "We couldn't verify this account",
          "Use the app or contact support to delete this account.",
        );
        return;
      }
      if (data && data.nextLevel === "aal2" && data.currentLevel !== "aal2") {
        await signOutLocal();
        showError(
          "Two-factor authentication required",
          "This account has two-factor authentication. Delete it in the app or contact support.",
        );
        return;
      }
    } catch {
      await signOutLocal();
      showError(
        "We couldn't verify this account",
        "Use the app or contact support to delete this account.",
      );
      return;
    }

    confirmEmail.textContent = user.email || "your account";
    finalConfirm.checked = false;
    deleteError.hidden = true;

    if (!config.deletionEnabled) {
      deleteButton.disabled = true;
      deleteButton.textContent = "Deletion is not enabled in this build";
      disabledNote.hidden = false;
    } else {
      deleteButton.disabled = false;
      deleteButton.textContent = "Delete my account permanently";
      disabledNote.hidden = true;
    }

    show("confirm");
  };

  const authErrorInUrl = () => {
    const search = new URLSearchParams(window.location.search);
    const hash = new URLSearchParams(window.location.hash.replace(/^#/, ""));
    return (
      search.has("error") ||
      hash.has("error") ||
      search.has("error_code") ||
      hash.has("error_code")
    );
  };

  const init = async () => {
    if (!config.supabaseUrl || !config.supabaseAnonKey || !window.supabase) {
      showError(
        "Account deletion is unavailable",
        "This page is not configured. Contact support.",
        false,
      );
      return;
    }

    try {
      supabase = window.supabase.createClient(config.supabaseUrl, config.supabaseAnonKey, {
        auth: { flowType: 'pkce', detectSessionInUrl: true },
      });
    } catch {
      showError(
        "Account deletion is unavailable",
        "This page is not configured. Contact support.",
        false,
      );
      return;
    }

    if (authErrorInUrl()) {
      showError("This link is invalid or expired", "Request a new link to continue.");
      return;
    }

    supabase.auth.onAuthStateChange((_event, session) => {
      if (session && session.user) {
        void setVerified();
      }
    });

    try {
      const { data } = await supabase.auth.getSession();
      if (data && data.session && data.session.user) {
        await setVerified();
      } else {
        show("request");
      }
    } catch {
      showError(
        "We couldn't check your link",
        "Request a new link or contact support.",
      );
    }
  };

  form.addEventListener("submit", async (event) => {
    event.preventDefault();

    if (!supabase) return;

    if (!emailInput.value || !emailInput.checkValidity()) {
      emailInput.reportValidity();
      return;
    }

    if (!confirmInput.checked) {
      confirmInput.reportValidity();
      return;
    }

    const email = emailInput.value.trim();
    submitButton.disabled = true;
    submitButton.textContent = "Sending verification email…";

    try {
      await supabase.auth.signInWithOtp({
        email,
        options: {
          shouldCreateUser: false,
          emailRedirectTo: `${window.location.origin}/delete-account`,
        },
      });
    } catch {
      // Deliberately generic: never reveal whether the email is registered.
    }

    submitButton.disabled = false;
    submitButton.textContent = "Request account deletion";
    inboxEmail.textContent = email;
    show("inbox");
  });

  useDifferentEmail.addEventListener("click", () => {
    void resetToRequest();
  });
  cancelConfirm.addEventListener("click", () => {
    void resetToRequest();
  });
  retryButton.addEventListener("click", () => {
    void resetToRequest();
  });

  deleteButton.addEventListener("click", async () => {
    if (!supabase || !config.deletionEnabled || deleteButton.disabled) return;
    if (!finalConfirm.checked) {
      finalConfirm.reportValidity();
      return;
    }

    deleteError.hidden = true;
    deleteButton.disabled = true;
    deleteButton.textContent = "Deleting…";

    try {
      const { error } = await supabase.functions.invoke("delete-account", {
        body: { action: "delete-now" },
      });
      if (error) throw error;
    } catch {
      deleteButton.disabled = false;
      deleteButton.textContent = "Delete my account permanently";
      deleteError.hidden = false;
      return;
    }

    await signOutLocal();
    show("success");
  });

  void init();
})();
