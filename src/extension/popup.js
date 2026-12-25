// Popup script: triggers sync when user clicks "Senkronize Et"

document.addEventListener("DOMContentLoaded", () => {
  const syncButton = document.getElementById("sync-button");
  const snapshotButton = document.getElementById("snapshot-button");
  const statusEl = document.getElementById("status");

  const bulkButton = document.getElementById("bulk-button");
  let running = false;
  let timer;
  function bulk(type) {
    clearTimeout(timer);
    chrome.runtime.sendMessage({type}, result => {
      const error = chrome.runtime.lastError?.message || result?.error;
      running = !!result?.running;
      syncButton.disabled = running;
      bulkButton.textContent = running ? "Aktarımı durdur" : "Son görüşmeleri aktar";
      if (error && (type !== "SYNC_STATUS" || result?.processed != null)) {
        statusEl.textContent = error;
        statusEl.className = "error";
      } else if (result?.total || running) {
        statusEl.textContent = result.processed + "/" + result.total + " görüşme aktarıldı. " +
          result.saved + " yeni mesaj. " + result.failed + " yüklenemedi.";
      }
      if (running) timer = setTimeout(() => bulk("SYNC_STATUS"), 1500);
    });
  }
  if (bulkButton) {
    bulkButton.onclick = () => bulk(running ? "STOP_ALL" : "SYNC_ALL");
    bulk("SYNC_STATUS");
  }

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

      const { total, conversations, synced, duplicates, skipped, failed } = response;
      const count = conversations === total ? total : `${conversations}/${total}`;
      let message = `${count} görüşme listelendi. `;
      if (failed) {
        message += "Açık görüşme kaydedilemedi. API bağlantısını kontrol edin.";
      } else if (skipped) {
        message += `Açık görüşmede ${skipped} mesaj eşleştirilemedi.`;
      } else if (synced) {
        message += `Açık görüşmede ${synced} yeni mesaj kaydedildi.`;
      } else {
        message += "Açık görüşme güncel.";
      }
      if (duplicates) message += ` ${duplicates} mesaj zaten kayıtlı.`;
      const counts = response.counts;
      if (counts?.groups) message += " " + counts.groups + " grup.";
      if (counts?.loading) message += " " + counts.loading + " satır yüklenmemiş.";
      if (counts?.unnamed) message += " " + counts.unnamed + " isim okunamadı.";
      statusEl.textContent = message;
      statusEl.className = failed || skipped ? "error" : "success";
    });
  });

  snapshotButton.addEventListener("click", () => {
    snapshotButton.disabled = true;
    statusEl.textContent = "DOM snapshot aliniyor...";
    statusEl.className = "";

    chrome.runtime.sendMessage({ type: "SNAPSHOT" }, response => {
      snapshotButton.disabled = false;
      if (response?.error) {
        statusEl.textContent = `Hata: ${response.error}`;
        statusEl.className = "error";
      } else {
        statusEl.textContent = "Snapshot kaydedildi. Geliştirici dosyayi okuyabilir.";
        statusEl.className = "success";
      }
    });
  });
});
