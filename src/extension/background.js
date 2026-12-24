// Background script: receives sync data from content script and POSTs to backend

const API_BASE = "http://localhost:8000";

// Track last synced message per conversation for incremental sync
// Stored in chrome.storage.local for persistence across sessions
let syncState = {};

// Load sync state from storage on startup
chrome.storage.local.get(["syncState"], (result) => {
  syncState = result.syncState || {};
});

chrome.runtime.onMessage.addListener((request, sender, sendResponse) => {
  if (request.type === "SYNC_DATA") {
    handleSyncData(request.data, sender.tab)
      .then(result => sendResponse(result))
      .catch(error => sendResponse({ error: error.message }));
    return true; // Will respond asynchronously
  }

  if (request.type === "SHOW_NOTIFICATION") {
    chrome.notifications.create({
      type: "basic",
      iconUrl: "icon.png",
      title: "DealFlow LinkedIn Sync",
      message: request.message
    });
    sendResponse({ ok: true });
    return false;
  }

  if (request.type === "TRIGGER_SYNC") {
    // Popup requested a sync; forward to the active tab's content script
    chrome.tabs.query({ active: true, currentWindow: true }, tabs => {
      if (tabs.length === 0) {
        sendResponse({ error: "No active tab" });
        return;
      }
      chrome.tabs.sendMessage(tabs[0].id, { type: "SYNC" }, response => {
        sendResponse(response || { error: "No response from content script" });
      });
    });
    return true;
  }
});

async function handleSyncData(data, tab) {
  const results = {
    synced: 0,
    failed: 0,
    failed_syncs: []
  };

  // Sync the active conversation (the one with messages)
  if (data.activeConversation && data.messages.length > 0) {
    const conv = data.activeConversation;
    const convUrl = conv.conversation_url;

    // Incremental sync: filter out already-synced messages
    const lastSyncedId = syncState[convUrl] || null;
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

    if (messagesToSend.length > 0) {
      try {
        const response = await postToBackend(conv, messagesToSend);
        results.synced += response.saved || 0;
        if (response.failed_syncs) {
          results.failed_syncs.push(...response.failed_syncs);
          results.failed += response.failed_syncs.length;
        }

        // Update sync state with the latest message ID
        const latestMsg = data.messages[data.messages.length - 1];
        syncState[convUrl] = latestMsg.message_id;
        chrome.storage.local.set({ syncState });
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
  if (results.failed > 0) {
    chrome.notifications.create({
      type: "basic",
      iconUrl: "icon.png",
      title: "DealFlow LinkedIn Sync",
      message: `${results.failed} conversation(s) failed to sync.`
    });
  } else if (results.synced > 0) {
    chrome.notifications.create({
      type: "basic",
      iconUrl: "icon.png",
      title: "DealFlow LinkedIn Sync",
      message: `Synced ${results.synced} messages successfully.`
    });
  }

  return results;
}

async function postToBackend(conversation, messages) {
  const payload = {
    conversation_url: conversation.conversation_url,
    participant_name: conversation.participant_name,
    participant_linkedin_url: conversation.participant_linkedin_url,
    messages: messages.map(m => ({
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
