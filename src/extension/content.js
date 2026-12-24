// Content script: reads LinkedIn conversation data from the DOM
// Uses config-driven selectors to extract structured data

(function() {
  "use strict";

  // Load config
  const CONFIG_URL = chrome.runtime.getURL("config.json");

  async function loadConfig() {
    try {
      const response = await fetch(CONFIG_URL);
      return await response.json();
    } catch (error) {
      console.error("[DealFlow Extension] Failed to load config:", error);
      return null;
    }
  }

  // Read all conversations from the sidebar
  function readConversationList(config) {
    const conversations = [];
    const items = document.querySelectorAll(config.conversation_item);

    items.forEach(item => {
      const conversation = {
        conversation_id: item.getAttribute("data-conversation-id"),
        participant_name: item.getAttribute("data-participant-name"),
        participant_linkedin_url: item.getAttribute("data-profile-url"),
        conversation_url: `https://www.linkedin.com/messaging/thread/${item.getAttribute("data-conversation-id")}`
      };

      if (conversation.conversation_id && conversation.participant_name) {
        conversations.push(conversation);
      }
    });

    return conversations;
  }

  // Read messages from the currently open conversation
  function readMessages(config) {
    const messages = [];
    const items = document.querySelectorAll(config.message_item);

    items.forEach(item => {
      const isOutgoing = item.matches(config.message_is_outgoing);
      const message = {
        message_id: item.getAttribute("data-message-id"),
        sender: item.getAttribute("data-sender") || (isOutgoing ? "user" : "participant"),
        text: item.querySelector(config.message_text)?.textContent || "",
        timestamp: item.getAttribute("data-sent-at"),
        is_outgoing: isOutgoing
      };

      if (message.message_id && message.text && message.timestamp) {
        messages.push(message);
      }
    });

    return messages;
  }

  // Get currently selected conversation
  function getActiveConversation(config) {
    const activeItem = document.querySelector(`${config.conversation_item}.active`);
    if (!activeItem) return null;

    return {
      conversation_id: activeItem.getAttribute("data-conversation-id"),
      participant_name: activeItem.getAttribute("data-participant-name"),
      participant_linkedin_url: activeItem.getAttribute("data-profile-url"),
      conversation_url: `https://www.linkedin.com/messaging/thread/${activeItem.getAttribute("data-conversation-id")}`
    };
  }

  // Validate selectors and report failures
  function validateSelectors(config) {
    const failures = [];

    const checks = [
      { key: "conversation_item", selector: config.conversation_item },
      { key: "message_item", selector: config.message_item },
      { key: "message_text", selector: config.message_text },
      { key: "message_timestamp", selector: config.message_timestamp }
    ];

    checks.forEach(check => {
      try {
        const elements = document.querySelectorAll(check.selector);
        if (elements.length === 0) {
          failures.push({
            selector: check.key,
            value: check.selector,
            reason: "No elements found"
          });
        }
      } catch (error) {
        failures.push({
          selector: check.key,
          value: check.selector,
          reason: error.message
        });
      }
    });

    return failures;
  }

  // Main sync function
  async function syncConversations() {
    const config = await loadConfig();
    if (!config) {
      return { success: false, error: "Failed to load config" };
    }

    // Validate selectors first
    const selectorFailures = validateSelectors(config);
    if (selectorFailures.length > 0) {
      console.warn("[DealFlow Extension] Selector failures:", selectorFailures);
      chrome.runtime.sendMessage({
        type: "SHOW_NOTIFICATION",
        message: "LinkedIn yapisi degismis olabilir. Selector'lari guncelleyin."
      });
      return { success: false, selectorFailures };
    }

    // Read conversation list
    const conversations = readConversationList(config);

    // Get active conversation and read its messages
    const activeConversation = getActiveConversation(config);
    const messages = activeConversation ? readMessages(config) : [];

    const result = {
      conversations,
      activeConversation,
      messages,
      timestamp: new Date().toISOString()
    };

    // Send to background script
    chrome.runtime.sendMessage({
      type: "SYNC_DATA",
      data: result
    });

    return result;
  }

  // Listen for messages from popup or background
  chrome.runtime.onMessage.addListener((request, sender, sendResponse) => {
    if (request.type === "SYNC") {
      syncConversations().then(result => {
        sendResponse(result);
      });
      return true; // Will respond asynchronously
    }
  });

  // Expose for testing
  if (typeof window !== "undefined") {
    window.__dealflow_content_script = {
      loadConfig,
      readConversationList,
      readMessages,
      getActiveConversation,
      validateSelectors,
      syncConversations
    };
  }
})();
