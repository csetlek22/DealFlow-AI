// Popup script: triggers sync when user clicks "Senkronize Et"

document.addEventListener("DOMContentLoaded", () => {
  const syncButton = document.getElementById("sync-button");
  const statusEl = document.getElementById("status");

  syncButton.addEventListener("click", () => {
    syncButton.disabled = true;
    statusEl.textContent = "Senkronize ediliyor...";
    statusEl.className = "";

    chrome.runtime.sendMessage({ type: "TRIGGER_SYNC" }, response => {
      syncButton.disabled = false;

      if (!response) {
        statusEl.textContent = "Yanıt alınamadı.";
        statusEl.className = "error";
        return;
      }

      if (response.error) {
        statusEl.textContent = `Hata: ${response.error}`;
        statusEl.className = "error";
        return;
      }

      const synced = response.synced || 0;
      const failed = response.failed || 0;
      let message = `${synced} mesaj senkronize edildi.`;
      if (failed > 0) {
        message += ` ${failed} konuşma başarısız oldu.`;
      }
      statusEl.textContent = message;
      statusEl.className = failed > 0 ? "error" : "success";
    });
  });
});
