// Content script: reads LinkedIn conversation data from the DOM
// Uses real LinkedIn DOM selectors based on actual page inspection

(function() {
  "use strict";

  // Prevent re-injection
  if (window.__dealflow_content_script) {
    return;
  }

  // Only run on messaging pages
  if (!window.location.pathname.includes("/messaging")) {
    return;
  }

  // Quick connectivity test
  try {
    fetch("http://localhost:8000/api/debug", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ping: true, url: window.location.href, time: new Date().toISOString() })
    }).catch(() => {});
  } catch (_) {}

  // --- Config: read from chrome.storage.local (set by background.js) ---
  function loadConfig() {
    return new Promise(resolve => {
      try {
        chrome.storage.local.get(["dealflow_config"], result => {
          if (chrome.runtime.lastError || !result.dealflow_config) {
            resolve({ max_conversation_age_days: 365, filter_by_ideas: false, ideas_api_url: "http://localhost:8000/api/ideas" });
          } else {
            resolve(result.dealflow_config);
          }
        });
      } catch (e) {
        resolve({ max_conversation_age_days: 365, filter_by_ideas: false, ideas_api_url: "http://localhost:8000/api/ideas" });
      }
    });
  }

  // --- Helpers ---
  function cls(el) { return (el?.getAttribute?.("class") || "").substring(0, 120); }
  function txt(el) { return (el?.textContent || "").substring(0, 200).trim(); }

  const threadAnchor = 'a[href^="/messaging/thread/"], a[href^="https://www.linkedin.com/messaging/thread/"]';
  const listSelector = '.msg-conversations-container__conversations-list, .msg-conversations-container__conversations-list-container, ' +
    '[aria-label="Görüşme Listesi" i], [aria-label="Conversation List" i], [aria-label="Görüşmeler" i], [aria-label="Conversations" i]';

  function rowsIn(list) {
    const rows = new Set(list.querySelectorAll(".msg-conversation-listitem"));
    for (const a of list.querySelectorAll(threadAnchor)) {
      if (a.closest(".msg-s-message-list, [role=log], .msg-thread, .msg-overlay-list-bubble")) continue;
      const row = a.closest(".msg-conversation-listitem") || a.closest("li, [role=listitem], [role=option]") || a;
      if (list.contains(row)) rows.add(row);
    }
    return [...rows];
  }

  function findConversationList() {
    const lists = [...document.querySelectorAll(listSelector)];
    for (const a of document.querySelectorAll(threadAnchor)) {
      if (a.closest(".msg-s-message-list, [role=log], .msg-thread, .msg-overlay-list-bubble")) continue;
      const list = a.closest('ul, ol, [role=list], [role=listbox], .msg-conversations-container');
      if (list && !lists.includes(list)) lists.push(list);
    }
    return lists.find(list => list.getClientRects().length && rowsIn(list).length) ||
      lists.find(list => rowsIn(list).length) || lists[0] || null;
  }

  function findConversationItems() {
    const list = findConversationList();
    return list ? rowsIn(list) : [];
  }

  function selectedRow(row) {
    const marker = '.msg-conversation-listitem--active, .msg-conversation-listitem__active-text, ' +
      '.msg-conversations-container__convo-item-link--active, [aria-current=page], [aria-current=true], [aria-selected=true]';
    return row.matches(marker) || !!row.querySelector(marker);
  }

  function conversationLink(row) {
    const a = row.matches(threadAnchor) ? row : row.querySelector(threadAnchor);
    return a || row.querySelector(".msg-conversation-listitem__link, .msg-conversations-container__convo-item-link");
  }

  // --- Extract conversation ID from URL ---
  function getConversationIdFromUrl() {
    const match = window.location.pathname.match(/\/messaging\/thread\/([^/]+)/);
    return match ? match[1] : null;
  }

  // --- Extract data from a conversation item ---
  function extractConversationData(item) {
    const names = item.querySelectorAll(
      ".msg-conversation-listitem__participant-names, .msg-conversation-card__participant-names, " +
      "[data-test-conversation-participant-name], h3, [role=heading]"
    );
    const label = Array.from(names, el => el.textContent.trim() || el.title || el.ariaLabel)
      .find(Boolean) || item.querySelector("img[alt]:not([alt=''])")?.alt?.trim();
    const group = !!item.querySelector(".msg-facepile, .msg-conversation-listitem__group-avatar") ||
      /multiple recipients|birden (fazla|çok) alıcı|grup sohbeti/i.test(label || item.ariaLabel || "");
    const participantName = label || (group ? "Multiple recipients" : null);

    // Timestamp
    const timeEl = item.querySelector("time.msg-conversation-listitem__time-stamp") ||
                   item.querySelector("time");
    const timestamp = timeEl
      ? (timeEl.getAttribute("datetime") || timeEl.textContent.trim())
      : null;

    // Message snippet/preview
    const snippetEl = item.querySelector("p.msg-conversation-card__message-snippet--v2") ||
                      item.querySelector(".msg-conversation-card__message-snippet-container");
    const snippet = snippetEl ? snippetEl.textContent.trim() : null;

    // Profile link
    const profileLink = item.querySelector('a[href*="/in/"]');
    const profileUrl = profileLink ? profileLink.getAttribute("href") : null;

    // Generate a conversation ID from name + URL if not available
    const convId = getConversationIdFromUrl();

    // Check if this is the active conversation
    const isActive = item.classList.contains("msg-conversation-listitem--active") ||
                     item.querySelector('.msg-conversation-listitem__active-text') !== null;

    return {
      conversation_id: isActive ? convId : `conv-${(participantName || "").replace(/\s+/g, "-").toLowerCase()}`,
      participant_name: participantName,
      participant_linkedin_url: profileUrl,
      conversation_url: isActive && convId
        ? `https://www.linkedin.com/messaging/thread/${convId}`
        : null,
      last_message_timestamp: timestamp,
      snippet,
      is_group: group,
      is_active: isActive
    };
  }

  // --- Find the message thread area ---
  function findMessageArea() {
    return document.querySelector(".msg-s-message-list") ||
           document.querySelector('[aria-label="Messages"]') ||
           document.querySelector('[aria-label="Mesajlar"]') ||
           document.querySelector('[role="log"]') ||
           null;
  }

  // --- Find all message items ---
  function findMessages() {
    const area = findMessageArea();
    if (!area) return [];

    // LinkedIn uses msg-s-event-listitem for individual messages
    const items = area.querySelectorAll(".msg-s-event-listitem");
    if (items.length > 0) return Array.from(items);

    // Fallback: try msg-s-message-group items
    const groups = area.querySelectorAll(".msg-s-message-group__message");
    if (groups.length > 0) return Array.from(groups);

    return [];
  }

  // --- Detect if a message is outgoing ---
  function isMessageOutgoing(msgEl) {
    const group = msgEl.closest(".msg-s-message-group");
    const owner = msgEl.closest("[data-msg-author], [data-direction]");
    if (owner) return owner.dataset.msgAuthor === "self" || owner.dataset.direction === "outbound";
    if (msgEl.closest(".msg-s-message-group--outgoing, .msg-s-event-listitem--outgoing, .msg-s-message-group--self, .msg-s-event-listitem--self")) return true;
    if (msgEl.closest(".msg-s-message-group--incoming, .msg-s-event-listitem--incoming")) return false;
    if (msgEl.classList.contains("msg-s-event-listitem--other")) return false;
    // In one-to-one threads only the remote sender has --other.
    if (msgEl.matches(".msg-s-event-listitem[data-event-urn]") &&
        msgEl.querySelector(".msg-s-event-listitem__link")) return true;
    const sender = group?.querySelector(".msg-s-message-group__sender, a.msg-s-message-group__profile-link");
    const me = document.querySelector(".global-nav__me-photo, .global-nav__me img")?.alt;
    return !!sender && (["you", "siz", "sen"].includes(sender.textContent.trim().toLowerCase()) ||
      (!!me && me.trim() === sender.textContent.trim()));
  }

  // --- Extract sender from message group ---
  function extractSender(msgEl) {
    const link = msgEl.querySelector(".msg-s-event-listitem__link");
    if (link?.textContent.trim()) {
      return link.textContent.trim().replace(/\s+profilini göster$/i, "")
        .replace(/^View\s+(.+?)[’']s profile$/i, "$1");
    }
    // Look for sender name in parent message group
    let parent = msgEl;
    for (let i = 0; i < 8 && parent; i++) {
      if (cls(parent).includes("msg-s-message-group")) {
        const nameEl = parent.querySelector(".msg-s-message-group__sender") ||
                       parent.querySelector("a.msg-s-message-group__profile-link") ||
                       parent.querySelector('[data-test-selector*="sender"]');
        if (nameEl) return nameEl.textContent.trim();
        break;
      }
      parent = parent.parentElement;
    }
    return null;
  }

  // --- Extract message data ---
  function extractMessageData(msgEl) {
    // Never fall back to the event's textContent: it includes menus and reactions.
    const body = msgEl.querySelector(".msg-s-event-listitem__body, [data-test-message-body], .msg-s-event-listitem__message-body") ||
      msgEl.querySelector(".msg-s-event-listitem__message-bubble, [class*='message-bubble']") ||
      msgEl.querySelector(":scope > p");
    const post = msgEl.querySelector('a[href*="/feed/update/"], a[href*="/posts/"]');
    if (!body && !post) return null;
    if (body?.closest("button, [role=button], [class*='reaction']")) return null;
    const clean = body?.cloneNode(true) || document.createElement("div");
    clean.querySelectorAll("button, [role=button], time, [aria-hidden=true], .visually-hidden, [class*='reaction'], [class*='actions'], [class*='emoji-picker']").forEach(el => el.remove());
    clean.querySelectorAll("br").forEach(br => br.replaceWith("\n"));
    clean.querySelectorAll("p, div").forEach(block => block.append("\n"));
    let text = clean.textContent.trim();
    if (post && /^https:\/\/(www\.)?linkedin\.com\/(feed\/update|posts)\//i.test(post.href)) {
      const url = new URL(post.href);
      const href = url.origin + url.pathname;
      if (!text.includes(href)) text = [text, "Paylaşılan gönderi: " + href].filter(Boolean).join("\n");
    }
    if (!text) return null;

    // Timestamp
    let timestamp = null;
    const timeEl = msgEl.querySelector("time");
    if (timeEl) {
      timestamp = timeEl.getAttribute("datetime") || timeEl.textContent.trim();
    }
    // Check parent group for timestamp
    if (!timestamp) {
      const group = msgEl.closest(".msg-s-message-group");
      if (group) {
        const groupTime = group.querySelector("time");
        if (groupTime) {
          timestamp = groupTime.getAttribute("datetime") || groupTime.textContent.trim();
        }
      }
    }

    // Sender / outgoing detection
    const outgoing = isMessageOutgoing(msgEl);
    const sender = extractSender(msgEl) || (outgoing ? "user" : "participant");

    // Message ID
    const msgId = msgEl.getAttribute("data-event-urn") || msgEl.getAttribute("data-message-id") ||
                  msgEl.getAttribute("data-id") ||
                  generateMessageId(sender, timestamp || "", text);

    return {
      message_id: msgId,
      sender,
      text,
      timestamp,
      is_outgoing: outgoing
    };
  }

  function generateMessageId(sender, timestamp, text) {
    const hash = Array.from(sender + "|" + text).reduce((h, c) => ((h << 5) - h + c.charCodeAt(0)) >>> 0, 0);
    const ts = timestamp.replace(/[:\-TZ]/g, "");
    return `${ts}-${hash.toString(16).padStart(4, "0")}`;
  }

  // --- Date helpers ---
  function isConversationTooOld(conv, config) {
    if (!config.max_conversation_age_days) return false;
    const ts = conv.last_message_timestamp;
    // Text labels such as "Dec 15" can parse as 2001 in Chromium.
    if (!ts || !/\b\d{4}\b/.test(ts)) return false;
    const date = new Date(ts);
    if (isNaN(date.getTime())) return false;
    const cutoff = new Date();
    cutoff.setDate(cutoff.getDate() - config.max_conversation_age_days);
    return date < cutoff;
  }

  function buildIdeaKeywordsSet(ideas) {
    const keywords = new Set();
    const stopWords = new Set(["the","and","for","are","but","not","you","all","can","her","was","one","our","out","has","have","been","some","them","than","its","over","such","that","this","with","will","each","from","they"]);
    ideas.forEach(idea => {
      const text = ((idea.name || "") + " " + (idea.hypothesis || "")).toLowerCase();
      text.split(/[\s,;.-]+/).forEach(word => {
        if (word.length > 2 && !stopWords.has(word)) keywords.add(word);
      });
    });
    return keywords;
  }

  function conversationMatchesIdeas(conv, keywords) {
    if (keywords.size === 0) return true;
    const text = ((conv.participant_name || "") + " " + (conv.snippet || "")).toLowerCase();
    return Array.from(keywords).some(kw => text.includes(kw));
  }

  async function fetchIdeas(config) {
    if (!config.filter_by_ideas || !config.ideas_api_url) return [];
    try {
      const response = await fetch(config.ideas_api_url);
      if (!response.ok) return [];
      const data = await response.json();
      return (data.ideas || []).filter(i => i.status === "active");
    } catch { return []; }
  }

  // --- Main read functions ---
  async function readConversationList(config, counts = {}) {
    const list = findConversationList();
    const items = findConversationItems();
    // Capture the initial set of lazy rows without following infinite pagination.
    const rows = items.map(extractConversationData);
    const start = list?.scrollTop;
    if (list && list.clientHeight && list.scrollHeight > list.clientHeight &&
        rows.some(row => !row.participant_name)) {
      try {
        for (let attempt = 0; attempt < 6; attempt++) {
          const next = items.find((item, i) => item.isConnected && !rows[i].participant_name);
          if (!next) break;
          const distance = next.getBoundingClientRect().top - list.getBoundingClientRect().top;
          list.scrollTop += distance - list.clientHeight / 4;
          // Wait for Ember to hydrate the target, including in a background tab.
          for (let tick = 0; tick < 6 && !next.querySelector("h3"); tick++) {
            await new Promise(resolve => setTimeout(resolve, 150));
          }
          items.forEach((item, i) => {
            if (item.isConnected && !rows[i].participant_name) rows[i] = extractConversationData(item);
          });
        }
      } finally {
        list.scrollTop = start;
      }
    }
    Object.assign(counts, { total: items.length, groups: 0, loading: 0, unnamed: 0, old: 0, unrelated: 0 });
    if (items.length === 0) return [];

    const ideas = await fetchIdeas(config);
    const keywords = buildIdeaKeywordsSet(ideas);

    const conversations = [];
    for (const [i, item] of items.entries()) {
      const conv = rows[i];
      if (conv.is_group) counts.groups++;
      if (!conv.participant_name) {
        if (!item.textContent.trim() || item.matches('[aria-busy=true], .artdeco-loader')) counts.loading++;
        else counts.unnamed++;
        continue;
      }
      if (isConversationTooOld(conv, config)) { counts.old++; continue; }
      if (!conversationMatchesIdeas(conv, keywords)) { counts.unrelated++; continue; }
      conversations.push(conv);
    }
    return conversations;
  }

  function readMessages() {
    const msgElements = findMessages();
    const messages = [];
    let prior = null;
    for (const el of msgElements) {
      const msg = extractMessageData(el);
      if (!msg?.text) continue;
      if (!msg.timestamp && !el.hasAttribute("data-event-urn") && !el.hasAttribute("data-message-id")) continue;
      // LinkedIn omits both the author and the time on grouped continuation rows.
      if (!msg.timestamp && prior && !prior.classList.contains("msg-s-event-listitem--last-in-group")
          && msg.sender === "participant" && messages.length) {
        const previous = messages.at(-1);
        msg.sender = previous.sender;
        msg.is_outgoing = previous.is_outgoing;
      }
      prior = el;
      msg.timestamp ||= messages.at(-1)?.timestamp || "";
      messages.push(msg);
    }
    return messages;
  }

  function getActiveConversation() {
    const convId = getConversationIdFromUrl();
    if (!convId) return null;

    // Try to find the active conversation item for the name
    const activeItem = findConversationItems().find(selectedRow);
    const active = activeItem && extractConversationData(activeItem);
    const header = document.querySelector(
      ".msg-thread__link-to-profile, button[data-test-msg-thread-profile-link], " +
      ".msg-thread__topcard a[href*='/in/'], .msg-thread__header a[href*='/in/']"
    ) || document.querySelector("button.msg-thread-actions__control");
    const name = active?.participant_name || header?.textContent.trim();
    const links = Array.from(document.querySelectorAll(
      "a.msg-thread__link-to-profile, .msg-thread__link-to-profile a, " +
      ".msg-thread__topcard a[href*='/in/'], .msg-thread__header a[href*='/in/'], " +
      ".msg-thread-actions a[href*='/in/'], .msg-s-message-list__topcard a[href*='/in/'], " +
      ".msg-thread__topcard-container a[href*='/in/'], .msg-thread header a[href*='/in/']"
    ));
    // Avoid unrelated profile links in message bodies and the global navigation.
    if (name) {
      const senders = findMessageArea()?.querySelectorAll("a.msg-s-message-group__profile-link, a.msg-s-event-listitem__link") || [];
      for (const sender of senders) {
        if (sender.textContent.trim() === name && !isMessageOutgoing(sender)) links.push(sender);
      }
    }
    const profiles = new Set();
    for (const href of [active?.participant_linkedin_url, ...Array.from(links, a => a.href)]) {
      if (!href) continue;
      try {
        const url = new URL(href, location.href);
        const match = url.pathname.match(/^\/in\/([^/]+)\/?$/);
        if (match && !/^ACoAA/i.test(match[1]) && /^(www\.)?linkedin\.com$/.test(url.hostname)) {
          profiles.add("https://www.linkedin.com/in/" + match[1]);
        }
      } catch { /* Ignore malformed links. */ }
    }

    return {
      conversation_id: convId,
      participant_name: name,
      is_group: active?.is_group || false,
      participant_linkedin_url: profiles.size === 1 ? [...profiles][0] : null,
      conversation_url: `https://www.linkedin.com/messaging/thread/${convId}`
    };
  }

  // --- Debug logging ---
  function sendDebug(data) {
    try {
      fetch("http://localhost:8000/api/debug", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(data)
      }).catch(() => {});
    } catch (_) {}
  }

  // --- DOM Inspector ---
  function inspectDOM() {
    const list = findConversationList();
    const items = findConversationItems();
    const msgArea = findMessageArea();
    const msgs = findMessages();

    const info = {
      url: window.location.href,
      conversationList: list ? { found: true, tag: list.tagName, classes: cls(list), ariaLabel: list.getAttribute("aria-label") } : "NOT FOUND",
      conversationItems: {
        count: items.length,
        sample: items.length > 0 ? extractConversationData(items[0]) : null
      },
      messageArea: msgArea ? { found: true, tag: msgArea.tagName, classes: cls(msgArea) } : "NOT FOUND",
      messages: {
        count: msgs.length,
        sample: msgs.length > 0 ? extractMessageData(msgs[0]) : null
      },
      activeConversation: getActiveConversation()
    };

    sendDebug({ type: "inspectDOM", ...info });
    console.log("[DealFlow] DOM inspection:", JSON.stringify(info, null, 2));
    return info;
  }

  // --- Safe messaging ---
  function cleanup() {
    try { chrome.runtime.onMessage.removeAllListeners(); } catch (_) {}
    delete window.__dealflow_content_script;
  }

  // --- Main sync ---
  async function syncConversations() {
    const config = await loadConfig();
    if (!config) return { success: false, error: "Failed to load config" };

    const counts = {};
    const activeConversation = getActiveConversation();
    const messages = activeConversation ? readMessages() : [];
    const conversations = await readConversationList(config, counts);
    if (activeConversation && activeConversation.conversation_id !== getConversationIdFromUrl()) {
      return { error: "Görüşme değişti. Tekrar deneyin." };
    }
    sendDebug({ type: "sync", counts, conversations: conversations.length,
      messages: messages.length, active: activeConversation });

    if (activeConversation?.is_group) {
      return { error: "Grup görüşmesi tek bir kişiye kaydedilemez." };
    }
    if (!activeConversation?.participant_name) {
      return { error: "Bir görüşme açın ve yüklenmesini bekleyin." };
    }
    if (!messages.length) return { error: "Açık görüşmede okunabilir mesaj bulunamadı." };

    // Wait for the worker's database result before answering the popup.
    return new Promise(resolve => {
      chrome.runtime.sendMessage({
        type: "SYNC_DATA", data: { activeConversation, messages }
      }, result => {
        const error = chrome.runtime.lastError;
        if (error || !result) return resolve({ error: error?.message || "Yanıt alınamadı." });
        resolve({ ...result, counts, total: counts.total, conversations: conversations.length });
      });
    });
  }

  // --- Message listener ---
  chrome.runtime.onMessage.addListener((request, sender, sendResponse) => {
    if (request.type === "SYNC_INBOX_CURRENT") {
      const active = getActiveConversation();
      if (!active?.participant_name || window.__dealflow_bulk?.("SYNC_STATUS").running) {
        sendResponse({error: "Toplu aktarım bitince LinkedIn’de bir görüşme açın."});
        return false;
      }
      chrome.runtime.sendMessage({type:"INBOX_THREAD", single:true, data:{...active, messages:readMessages()}},
        result => sendResponse(chrome.runtime.lastError ? {error:chrome.runtime.lastError.message} : result));
      return true;
    }
    if (["SYNC_ALL", "STOP_ALL", "SYNC_STATUS"].includes(request.type)) {
      sendResponse(window.__dealflow_bulk(request.type, request.limits));
      return false;
    }
    if (request.type === "SYNC") {
      if (window.__dealflow_bulk?.("SYNC_STATUS").running) {
        sendResponse({error:"Toplu aktarım sürüyor."});
        return false;
      }
      syncConversations()
        .then(result => { try { sendResponse(result); } catch (_) { cleanup(); } })
        .catch(error => {
          console.error("[DealFlow] Sync error:", error);
          try { sendResponse({ error: error.message }); } catch (_) { cleanup(); }
        });
      return true;
    }

    if (request.type === "SNAPSHOT") {
      try {
        sendDebug({ type: "snapshot", ...inspectDOM() });
        sendResponse({ ok: true });
      } catch (error) {
        sendResponse({ error: error.message });
      }
      return false;
    }
  });

  // Expose for testing
  if (typeof window !== "undefined") {
    window.__dealflow_content_script = {
      loadConfig,
      readConversationList,
      readMessages,
      getActiveConversation,
      syncConversations,
      inspectDOM,
      findConversationList,
      findConversationItems,
      selectedRow, conversationLink,
      findMessageArea,
      findMessages
    };
  }
})();
