export interface SyncResult {
  synced: number;
  failed: number;
}

/**
 * Trigger sync via Chrome extension messaging API.
 * Sends a TRIGGER_SYNC message to the background script.
 */
export async function triggerSync(): Promise<SyncResult> {
  if (typeof chrome === 'undefined' || !chrome.runtime?.sendMessage) {
    throw new Error('Chrome extension not available');
  }

  return new Promise((resolve, reject) => {
    chrome.runtime.sendMessage({ type: 'TRIGGER_SYNC' }, (response) => {
      if (chrome.runtime.lastError) {
        reject(new Error(chrome.runtime.lastError.message));
        return;
      }
      if (response?.error) {
        reject(new Error(response.error));
        return;
      }
      resolve({
        synced: response?.synced || 0,
        failed: response?.failed || 0,
      });
    });
  });
}

/**
 * Open conversation URL in a new Chrome tab.
 */
export function openConversationUrl(url: string): void {
  if (typeof chrome !== 'undefined' && chrome.tabs?.create) {
    chrome.tabs.create({ url });
  } else {
    // Fallback for non-extension context
    window.open(url, '_blank');
  }
}
