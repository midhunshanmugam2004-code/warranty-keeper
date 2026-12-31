(function () {
  var confirmForms = document.querySelectorAll("form[data-confirm]");
  confirmForms.forEach(function (form) {
    form.addEventListener("submit", function (event) {
      var msg = form.getAttribute("data-confirm");
      if (msg && !window.confirm(msg)) {
        event.preventDefault();
      }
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
