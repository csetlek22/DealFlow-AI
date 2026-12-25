// Background script: receives sync data from content script and POSTs to backend

const API_BASE = "http://localhost:8000";

// Load packaged settings in the worker, outside the LinkedIn page.
const configReady = fetch(chrome.runtime.getURL("config.json"))
  .then(response => response.json())
  .then(config => chrome.storage.local.set({ dealflow_config: config }))
  .catch(error => console.warn("[DealFlow] Config unavailable:", error.message));

// Track last synced message per conversation for incremental sync
// Stored in chrome.storage.local for persistence across sessions
let syncState = {};

// Track which tabs already have the content script injected
const injectedTabs = new Set();

// Load sync state from storage on startup
const stateReady = new Promise(resolve => chrome.storage.local.get(["syncStateV3"], (result) => {
  syncState = result.syncStateV3 || {};
  resolve();
}));

// Clean up injection tracking when tabs are closed or navigated
async function clearRun(tabId) {
  if (!chrome.storage.session) return;
  const {importTab} = await chrome.storage.session.get("importTab");
  if (importTab === tabId) await chrome.storage.session.remove("importTab");
}
chrome.tabs.onRemoved.addListener(tabId => {
  injectedTabs.delete(tabId);
  clearRun(tabId);
});
chrome.tabs.onUpdated.addListener((tabId, changeInfo) => {
  if (changeInfo.status === "loading") {
    injectedTabs.delete(tabId);
    clearRun(tabId);
  }
});

chrome.runtime.onMessage.addListener((request, sender, sendResponse) => {
  if (request.type === "INBOX_FINISHED") {
    clearRun(sender.tab?.id);
    finishImport(request.result).then(sendResponse).catch(e => sendResponse({error:e.message}));
    return true;
  }
  if (request.type === "INBOX_THREAD") {
    const importId = request.importId || request.data.import_id;
    const query = request.single ? "?single=true" :
      importId ? "?import_id=" + encodeURIComponent(importId) : "";
    fetch(API_BASE + "/api/inbox" + query, {
      method: "POST", headers: {"Content-Type":"application/json"}, body: JSON.stringify(request.data)
    }).then(response => {
      if (!response.ok) throw new Error("Görüşme kaydedilemedi (" + response.status + ")");
      return response.json();
    }).then(sendResponse).catch(error => sendResponse({error:error.message}));
    return true;
  }
  if (request.type === "SYNC_DATA") {
    handleSyncData(request.data, sender.tab)
      .then(result => sendResponse(result))
      .catch(error => sendResponse({ error: error.message }));
    return true; // Will respond asynchronously
  }

  if (request.type === "SNAPSHOT") {
    // Send SNAPSHOT message to content script (which takes DOM snapshot and sends to backend)
    chrome.tabs.query({ active: true, currentWindow: true }, async tabs => {
      if (tabs.length === 0) { sendResponse({ error: "No active tab" }); return; }
      const tab = tabs[0];
      if (!tab.url || !tab.url.includes("linkedin.com")) {
        sendResponse({ error: "LinkedIn sayfasi acik degil" });
        return;
      }
      try {
        // Ensure content script is injected
        if (!injectedTabs.has(tab.id)) {
          await chrome.scripting.executeScript({
            target: { tabId: tab.id },
            files: ["bulk.js", "content.js"]
          });
          injectedTabs.add(tab.id);
        }

        // Send SNAPSHOT message to content script
        chrome.tabs.sendMessage(tab.id, { type: "SNAPSHOT" }, response => {
          if (chrome.runtime.lastError) {
            sendResponse({ error: chrome.runtime.lastError.message });
          } else {
            sendResponse(response || { ok: true });
          }
        });
      } catch (error) {
        sendResponse({ error: error.message });
      }
    });
    return true;
  }

  if (request.type === "SHOW_NOTIFICATION") {
    try {
      chrome.notifications.create({
        type: "basic",
        iconUrl: "icon.png",
        title: "DealFlow LinkedIn Sync",
        message: request.message
      });
    } catch (e) {
      console.warn("[DealFlow] Notification failed:", e.message);
    }
    sendResponse({ ok: true });
    return false;
  }

  if (["SYNC_ALL", "STOP_ALL", "SYNC_STATUS"].includes(request.type)) {
    return triggerSync({url:"https://www.linkedin.com/messaging/*"}, sendResponse, request.type);
  }
  if (request.type === "SYNC_INBOX_CURRENT") {
    return triggerSync({active:true, currentWindow:true}, sendResponse, request.type);
  }
  if (request.type === "TRIGGER_SYNC") {
    return triggerSync({ active: true, currentWindow: true }, sendResponse);
  }
});

chrome.runtime.onMessageExternal?.addListener((request, sender, sendResponse) => {
  if (!["http://localhost:3000", "http://127.0.0.1:3000"].includes(sender.origin)) return false;
  if (request.type === "SET_LIMITS") {
    const {threads, messages} = request.limits || {};
    if (![threads, messages].every(n => Number.isInteger(n) && n >= 1 && n <= 100)) {
      sendResponse({error:"1 ile 100 arasında bir tam sayı seçin."});
      return false;
    }
    chrome.storage.local.set({limits:{threads, messages}}).then(() => sendResponse({limits:{threads,messages}}))
      .catch(e => sendResponse({error:e.message}));
    return true;
  }
  if (["GET_AUTOMATION","ENABLE_AUTOMATION","DISABLE_AUTOMATION"].includes(request.type)) {
    automation(request.type).then(sendResponse).catch(e => sendResponse({error:e.message}));
    return true;
  }
  if (!["TRIGGER_SYNC", "SYNC_ALL", "STOP_ALL", "SYNC_STATUS", "SYNC_INBOX_CURRENT"].includes(request.type)) return false;
  return triggerSync({ url: "https://www.linkedin.com/messaging/*" }, sendResponse,
    request.type === "TRIGGER_SYNC" ? "SYNC_ALL" : request.type);
});

function triggerSync(query, sendResponse, action = "SYNC", foreground = true) {
    chrome.tabs.query(query, async tabs => {
      if (["STOP_ALL", "SYNC_STATUS"].includes(action) && chrome.storage.session) {
        const {importTab} = await chrome.storage.session.get("importTab");
        if (importTab != null) {
          tabs = tabs.filter(t => t.id === importTab);
          if (!tabs.length) await clearRun(importTab);
        }
      }
      if (!tabs.length && action === "SYNC_ALL") {
        try {
          tabs = [await chrome.tabs.create({url:"https://www.linkedin.com/messaging/", active:foreground})];
        } catch (e) { sendResponse({error:e.message}); return; }
      }
      if (tabs.length === 0) {
        if (action === "SYNC_STATUS" || action === "STOP_ALL") {
          sendResponse({running:false, error:"Aktarım sekmesi kapandı. Yeniden senkronize edin."});
        } else sendResponse({error:"Tek görüşme için LinkedIn mesajını açın veya tümünü senkronize edin."});
        return;
      }
      const tab = tabs[0];

      if (tabs.length > 1) {
        sendResponse({ error: "Birden çok LinkedIn mesaj sekmesi açık. Yalnızca birini açık bırakın." });
        return;
      }
      if (!(tab.pendingUrl || tab.url)?.startsWith("https://www.linkedin.com/messaging/")) {
        sendResponse({ error: "Tek görüşme için LinkedIn mesajını açın veya tümünü senkronize edin." });
        return;
      }

      try {
        if (foreground && action === "SYNC_ALL" && !tab.active && chrome.tabs.update) {
          await chrome.tabs.update(tab.id, {active:true});
        }
        // Wait for tab to be complete
        const waitForTab = tabId => new Promise((resolve, reject) => {
          function done(tab) {
            clearTimeout(timer);
            chrome.tabs.onUpdated.removeListener(listener);
            if (tab?.url?.startsWith("https://www.linkedin.com/messaging/")) resolve();
            else reject(new Error("LinkedIn oturumunu ve mesaj sekmesini kontrol edin."));
          }
          const listener = (id, change, tab) => {
            if (id === tabId && change.status === "complete") done(tab);
          };
          const timer = setTimeout(() => done(null), 20000);
          chrome.tabs.onUpdated.addListener(listener);
          chrome.tabs.get(tabId, t => {
            if (chrome.runtime.lastError || !t || t.status === "complete") done(t);
          });
        });
        await Promise.all([waitForTab(tab.id), configReady]);

        // Inject content script only if not already injected in this tab
        if (!injectedTabs.has(tab.id)) {
          await chrome.scripting.executeScript({
            target: { tabId: tab.id },
            files: ["bulk.js", "content.js"]
          });
          injectedTabs.add(tab.id);
        }

        // Send sync message
        const limits = action === "SYNC_ALL" ? (await chrome.storage.local.get("limits")).limits : undefined;
        chrome.tabs.sendMessage(tab.id, { type: action, limits }, response => {
          if (chrome.runtime.lastError) {
            sendResponse({ error: chrome.runtime.lastError.message });
          } else {
            if (action === "SYNC_ALL" && response?.running) chrome.storage.session?.set({importTab:tab.id});
            sendResponse(response || { error: "No response from content script" });
          }
        });
      } catch (error) {
        sendResponse({ error: `Failed to inject content script: ${error.message}` });
      }
    });
    return true;
}

async function handleSyncData(data, tab) {
  await stateReady;
  const results = {
    synced: 0,
    duplicates: 0,
    skipped: 0,
    failed: 0,
    failed_syncs: []
  };

  // Sync the active conversation (the one with messages)
  if (data.activeConversation && data.messages.length > 0) {
    const conv = data.activeConversation;
    const convUrl = conv.conversation_url;

    // Incremental sync: filter out already-synced messages
    const checkpoint = syncState[convUrl];
    const lastSyncedId = typeof checkpoint === "string" ? checkpoint : checkpoint?.id;
    let messagesToSend = data.messages;

    if (lastSyncedId) {
      const lastIdx = data.messages.findIndex(m => m.message_id === lastSyncedId);
      if (lastIdx !== -1 && lastIdx < data.messages.length - 1) {
        messagesToSend = data.messages.slice(lastIdx + 1);
      } else if (lastIdx === data.messages.length - 1) {
        // All messages already synced
        messagesToSend = [];
      }
    }

    results.duplicates = data.messages.length - messagesToSend.length;
    const profileChanged = conv.participant_linkedin_url &&
      checkpoint?.profile !== conv.participant_linkedin_url;
    if (messagesToSend.length > 0 || profileChanged) {
      try {
        const response = await postToBackend(conv, messagesToSend);
        results.synced += response.saved || 0;
        results.duplicates += response.duplicates || 0;
        results.skipped = messagesToSend.length - results.synced - (response.duplicates || 0);
        if (response.failed_syncs) {
          results.failed_syncs.push(...response.failed_syncs);
          results.failed += response.failed_syncs.length;
        }

        // Unclassified messages must be retried after a prospect is matched.
        if (results.failed || results.skipped) return results;
        // Update sync state with the latest message ID
        const latestMsg = data.messages[data.messages.length - 1];
        syncState[convUrl] = {
          id: latestMsg.message_id,
          profile: conv.participant_linkedin_url || checkpoint?.profile
        };
        await chrome.storage.local.set({ syncStateV3: syncState });
      } catch (error) {
        results.failed += 1;
        results.failed_syncs.push({
          conversation_url: convUrl,
          error_reason: error.message
        });
      }
    }
  }

  // Notify the user of the result
  function showNotification(message) {
    try {
      chrome.notifications.create({
        type: "basic",
        iconUrl: "icon.png",
        title: "DealFlow LinkedIn Sync",
        message
      });
    } catch (e) {
      console.warn("[DealFlow] Notification failed:", e.message);
    }
  }

  if (results.failed > 0) {
    showNotification(`${results.failed} conversation(s) failed to sync.`);
  } else if (results.synced > 0) {
    showNotification(`Synced ${results.synced} messages successfully.`);
  }

  return results;
}

async function postToBackend(conversation, messages) {
  const payload = {
    conversation_url: conversation.conversation_url,
    participant_name: conversation.participant_name,
    participant_linkedin_url: conversation.participant_linkedin_url,
    messages: messages.map(m => ({
      message_id: m.message_id,
      sender: m.sender,
      text: m.text,
      timestamp: m.timestamp,
      is_outgoing: m.is_outgoing
    }))
  };

  const response = await fetch(`${API_BASE}/api/sync`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload)
  });

  if (!response.ok) {
    const errorText = await response.text();
    throw new Error(`Backend error ${response.status}: ${errorText}`);
  }

  return await response.json();
}

// Expose for testing
if (typeof globalThis !== "undefined") {
  globalThis.__dealflow_background = {
    handleSyncData,
    postToBackend,
    API_BASE
  };
}

// Persist the opt-in and daily checkpoint across MV3 service worker restarts.
const alarmName = "dealflow-daily";
async function automation(action) {
  if (action !== "GET_AUTOMATION") {
    const enabled = action === "ENABLE_AUTOMATION";
    await chrome.storage.local.set({dailyEnabled:enabled});
    if (enabled) await schedule();
    else await chrome.alarms.clear(alarmName);
  }
  const settings = await chrome.storage.local.get(["dailyEnabled","lastImportV4","limits"]);
  const session = await chrome.storage.session?.get("importTab");
  return {dailyEnabled:settings.dailyEnabled, limits:settings.limits, lastImport:settings.lastImportV4, running:session?.importTab != null};
}

async function finishImport(result) {
  try {
    if (!result.error && result.processed && result.saved !== 0) {
      const response = await fetch(API_BASE + "/api/inbox/process", {
        method:"POST", headers:{"Content-Type":"application/json"}, body:"{}"
      });
      if (!response.ok) throw new Error("Taslak hazırlığı başlatılamadı.");
    }
  } catch (e) { result.error = e.message; }
  await chrome.storage.local.set({lastImportV4:{...result, at:Date.now()}});
  return result;
}

let checking = false;
async function checkDaily() {
  if (checking) return;
  checking = true;
  try {
    const {dailyEnabled, dailyDate} = await chrome.storage.local.get(["dailyEnabled","dailyDate"]);
    const now = new Date();
    if (!dailyEnabled || now.getHours() < 9 || dailyDate === now.toDateString()) return;
    // Do not open unread threads while the local API is offline.
    const response = await fetch(API_BASE + "/api/sync/status", {signal:AbortSignal.timeout(5000)});
    if (!response.ok || !(await response.json()).automation_ready) return;
    if (!(await chrome.storage.local.get("dailyEnabled")).dailyEnabled) return;
    await chrome.storage.local.set({dailyDate:now.toDateString()});
    const result = await new Promise(resolve =>
      triggerSync({url:"https://www.linkedin.com/messaging/*"}, resolve, "SYNC_ALL", false));
    if (result.error) await finishImport(result);
  } catch (e) {
    await finishImport({error:e.message});
  } finally { checking = false; }
}

async function schedule() {
  if (!(await chrome.storage.local.get("dailyEnabled")).dailyEnabled) return;
  await chrome.alarms.create(alarmName,{delayInMinutes:1, periodInMinutes:15});
}
chrome.runtime.onStartup?.addListener(schedule);
chrome.runtime.onInstalled?.addListener(schedule);
chrome.alarms?.onAlarm.addListener(alarm => {
  if (alarm.name === alarmName) return checkDaily();
});
