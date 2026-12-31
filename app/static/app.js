(function () {
  // Custom animated confirmation modal (replaces native browser window.confirm)
  var modal = document.getElementById("wk-confirm-modal");
  var modalTitle = document.getElementById("wk-modal-title");
  var modalMsg = document.getElementById("wk-modal-msg");
  var modalCancel = document.getElementById("wk-modal-cancel");
  var modalConfirm = document.getElementById("wk-modal-confirm");
  var pendingForm = null;
  var lastFocused = null;

  function closeModal() {
    if (!modal || modal.hidden) return;
    modal.classList.add("is-closing");
    setTimeout(function () {
      modal.hidden = true;
      modal.classList.remove("is-closing", "is-open");
      if (lastFocused && typeof lastFocused.focus === "function") {
        lastFocused.focus();
      }
      pendingForm = null;
      lastFocused = null;
    }, 180);
  }

  function openConfirmModal(form, title, msg, okLabel) {
    if (!modal || !modalTitle || !modalMsg || !modalConfirm) {
      if (window.confirm(msg)) {
        form.dataset.confirmed = "1";
        form.submit();
      }
      return;
    }
    pendingForm = form;
    lastFocused = document.activeElement;
    modalTitle.textContent = title || "Confirm action";
    modalMsg.textContent = msg || "Are you sure you want to continue?";
    modalConfirm.textContent = okLabel || "Confirm";
    modal.hidden = false;
    requestAnimationFrame(function () {
      modal.classList.add("is-open");
      if (modalCancel) modalCancel.focus();
    });
  }

  if (modal && modalCancel && modalConfirm) {
    modalCancel.addEventListener("click", closeModal);
    modalConfirm.addEventListener("click", function () {
      if (!pendingForm) return;
      var formToSubmit = pendingForm;
      formToSubmit.dataset.confirmed = "1";
      closeModal();
      formToSubmit.submit();
    });
    modal.addEventListener("click", function (event) {
      if (event.target === modal) {
        closeModal();
      }
    });
    document.addEventListener("keydown", function (event) {
      if (event.key === "Escape" && !modal.hidden) {
        closeModal();
      }
    });
  }

  var confirmForms = document.querySelectorAll("form[data-confirm]");
  confirmForms.forEach(function (form) {
    form.addEventListener("submit", function (event) {
      if (form.dataset.confirmed === "1") return;
      var msg = form.getAttribute("data-confirm");
      if (!msg) return;
      event.preventDefault();
      var title = form.getAttribute("data-confirm-title") || "Confirm action";
      var okLabel = form.getAttribute("data-confirm-ok") || "Confirm";
      openConfirmModal(form, title, msg, okLabel);
    });
  });

  var input = document.getElementById("bill");
  var label = document.getElementById("bill-filename");
  var zone = document.getElementById("bill-dropzone");
  if (input && label && zone) {
    input.addEventListener("change", function () {
      if (input.files && input.files.length > 0) {
        var f = input.files[0];
        var kb = Math.max(1, Math.round(f.size / 1024));
        label.textContent = f.name + " (" + kb + " KB)";
        zone.classList.add("has-file");
      } else {
        label.textContent = "Click to choose a bill file or drag it here";
        zone.classList.remove("has-file");
      }
    });
  }

  // Toggle bill upload when "I don't have a file" is checked
  var noFileToggle = document.getElementById("no_file");
  var noFileHint = document.getElementById("no-file-hint");
  var purchaseInput = document.getElementById("purchase_date");
  var expiryInput = document.getElementById("expiry_date");
  var purchaseOpt = document.getElementById("purchase-opt");
  var expiryOpt = document.getElementById("expiry-opt");
  var datesSubtitle = document.getElementById("dates-subtitle");
  if (noFileToggle && input && zone) {
    var syncNoFile = function () {
      var skip = noFileToggle.checked;
      zone.hidden = skip;
      if (noFileHint) noFileHint.hidden = !skip;
      input.required = !skip;
      input.disabled = skip;
      if (skip) {
        input.value = "";
        if (label) label.textContent = "Click to choose a bill file or drag it here";
        zone.classList.remove("has-file");
      }
      if (purchaseInput) purchaseInput.required = skip;
      if (expiryInput) expiryInput.required = skip;
      if (purchaseOpt) purchaseOpt.textContent = skip ? "" : "(optional)";
      if (expiryOpt) expiryOpt.textContent = skip ? "" : "(optional)";
      if (datesSubtitle) {
        datesSubtitle.textContent = skip
          ? "(required — enter purchase & expiry dates)"
          : "(optional — leave blank to read from the bill)";
      }
    };
    noFileToggle.addEventListener("change", syncNoFile);
    syncNoFile();
  }

  // Copy one-time recovery code button
  var copyBtn = document.getElementById("copy-recovery-btn");
  var codeEl = document.getElementById("recovery-code-value");
  if (copyBtn && codeEl && navigator.clipboard) {
    copyBtn.addEventListener("click", function () {
      navigator.clipboard.writeText(codeEl.textContent.trim()).then(function () {
        copyBtn.textContent = "Copied!";
        setTimeout(function () {
          copyBtn.textContent = "Copy code";
        }, 2000);
      }).catch(function () {});
    });
  }

  // Register PWA service worker so app is installable on desktop, laptop & mobile
  if ("serviceWorker" in navigator) {
    window.addEventListener("load", function () {
      navigator.serviceWorker.register("/sw.js").catch(function () {});
    });
  }

  // Optional Install App prompt button
  var installBtn = document.getElementById("pwa-install-btn");
  var deferredPrompt = null;
  window.addEventListener("beforeinstallprompt", function (event) {
    event.preventDefault();
    deferredPrompt = event;
    if (installBtn) {
      installBtn.hidden = false;
    }
  });
  if (installBtn) {
    installBtn.addEventListener("click", function () {
      if (!deferredPrompt) return;
      deferredPrompt.prompt();
      deferredPrompt.userChoice.finally(function () {
        deferredPrompt = null;
        installBtn.hidden = true;
      });
    });
  }
})();
