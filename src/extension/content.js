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

  // Check if a conversation is too old based on config.max_conversation_age_days
  function isConversationTooOld(conversation, config) {
    if (!config.max_conversation_age_days) return false;
    const lastTimestamp = conversation.last_message_timestamp;
    if (!lastTimestamp) return false;
    const lastDate = new Date(lastTimestamp);
    const cutoff = new Date();
    cutoff.setDate(cutoff.getDate() - config.max_conversation_age_days);
    return lastDate < cutoff;
  }

  // Build keyword set from fetched Ideas for relevance filtering
  function buildIdeaKeywordsSet(ideas) {
    const keywords = new Set();
    const stopWords = new Set(["the", "and", "for", "are", "but", "not", "you", "all", "can", "her", "was", "one", "our", "out", "has", "have", "been", "some", "them", "than", "its", "over", "such", "that", "this", "with", "will", "each", "from", "they"]);
    ideas.forEach(idea => {
      const text = ((idea.name || "") + " " + (idea.hypothesis || "")).toLowerCase();
      text.split(/[\s,;.-]+/).forEach(word => {
        if (word.length > 2 && !stopWords.has(word)) {
          keywords.add(word);
        }
      });
    });
    return keywords;
  }

  // Check if a conversation matches any Idea keywords
  function conversationMatchesIdeas(conversation, keywords) {
    if (keywords.size === 0) return true;
    const text = (conversation.participant_name || "").toLowerCase();
    return Array.from(keywords).some(kw => text.includes(kw));
  }

  // Fetch active Ideas from the backend for relevance filtering
  async function fetchIdeas(config) {
    if (!config.filter_by_ideas || !config.ideas_api_url) return [];
    try {
      const response = await fetch(config.ideas_api_url);
      if (!response.ok) return [];
      const data = await response.json();
      return (data.ideas || []).filter(i => i.status === "active");
    } catch {
      return [];
    }
  }

  // Read all conversations from the sidebar
  async function readConversationList(config) {
    const conversations = [];
    const items = document.querySelectorAll(config.conversation_item);

    // Fetch ideas for keyword-based filtering
    const ideas = await fetchIdeas(config);
    const keywords = buildIdeaKeywordsSet(ideas);

    items.forEach(item => {
      const conversation = {
        conversation_id: item.getAttribute("data-conversation-id"),
        participant_name: item.getAttribute("data-participant-name"),
        participant_linkedin_url: item.getAttribute("data-profile-url"),
        conversation_url: `https://www.linkedin.com/messaging/thread/${item.getAttribute("data-conversation-id")}`,
        last_message_timestamp: item.getAttribute("data-last-message-at") || null
      };

      if (conversation.conversation_id && conversation.participant_name) {
        // Skip conversations older than max_conversation_age_days
        if (isConversationTooOld(conversation, config)) {
          return;
        }
        // Skip conversations that don't match any Idea keywords
        if (!conversationMatchesIdeas(conversation, keywords)) {
          return;
        }
        conversations.push(conversation);
      }
    });

    return conversations;
  }

  // Generate unique message ID from timestamp + sender
  function generateMessageId(sender, timestamp) {
    const senderHash = Array.from(sender).reduce((hash, char) => {
      return (hash << 5) - hash + char.charCodeAt(0);
    }, 0) & 0xFFFF;
    const tsPart = timestamp.replace(/[:\-TZ]/g, "");
    return `${tsPart}-${senderHash.toString(16).padStart(4, "0")}`;
  }

  // Read messages from the currently open conversation
  function readMessages(config) {
    const messages = [];
    const items = document.querySelectorAll(config.message_item);

    items.forEach(item => {
      const isOutgoing = item.matches(config.message_is_outgoing);
      const sender = item.getAttribute("data-sender") || (isOutgoing ? "user" : "participant");
      const timestamp = item.getAttribute("data-sent-at");
      const message = {
        message_id: item.getAttribute("data-message-id") || generateMessageId(sender, timestamp),
        sender: sender,
        text: item.querySelector(config.message_text)?.textContent || "",
        timestamp: timestamp,
        is_outgoing: isOutgoing
      };

      if (message.text && message.timestamp) {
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
    const conversations = await readConversationList(config);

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
