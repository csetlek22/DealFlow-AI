// The LinkedIn sidebar is virtualized. Follow only its rendered controls, one
// thread at a time. The operation is explicit because opening can mark as read.
(() => {
  if (window.__dealflow_bulk) return;
  const state = { running: false, processed: 0, total: 0, saved: 0, failed: 0 };
  let cancel = false;
  const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
  const selected = item => api().selectedRow(item);
  const link = item => api().conversationLink(item);
  const api = () => window.__dealflow_content_script;
  const thread = () => location.pathname.match(/\/messaging\/thread\/([^/]+)/)?.[1];
  function check() {
    if (cancel) throw new Error("Aktarım durduruldu.");
    if (!location.pathname.startsWith("/messaging") ||
        document.querySelector('#captcha-internal, form[action*="/checkpoint/"], input[name="session_password"]') ||
        [...document.querySelectorAll('iframe[src*="captcha"]')].some(frame => {
          // A zero-sized presentation frame is present even on the normal inbox.
          const rect = frame.getBoundingClientRect();
          return frame.getAttribute("role") !== "presentation" || rect.width > 0 || rect.height > 0;
        }) ||
        [...document.querySelectorAll('[role=alert], [role=dialog]')].some(el =>
          /account restricted|temporarily restricted|verify your identity|security check|hesabınız kısıtlandı|kimliğinizi doğrulayın|güvenlik kontrolü/i.test(el.innerText))) {
      throw new Error("LinkedIn erişim kontrolü nedeniyle aktarım durdu.");
    }
  }
  async function until(predicate, ms = 8000) {
    const deadline = Date.now() + ms;
    do {
      check();
      if (predicate()) return true;
      await sleep(150);
    } while (Date.now() < deadline);
    return false;
  }

  async function openRow(item) {
    const before = thread();
    const previous = new Set(api().findMessages().map(el => el.getAttribute("data-event-urn") || el));
    const expected = link(item)?.pathname?.match(/^\/messaging\/thread\/([^/]+)/)?.[1];
    const change = !selected(item) || !before || (expected && expected !== before);
    if (change) link(item).click();
    let last, stable = 0;
    const ready = await until(() => {
      if (!selected(item) || !thread() || (change && thread() === before)) return false;
      if (expected && thread() !== expected) return false;
      const events = api().findMessages();
      if (change && events.some(el => previous.has(el.getAttribute("data-event-urn") || el))) return false;
      if (!events.length || !api().findMessageArea()) return false;
      const fingerprint = [thread(), events.length, events.at(-1).textContent.length].join("|");
      stable = last === fingerprint ? stable + 1 : 0;
      last = fingerprint;
      return stable >= 2;
    });
    if (!ready) return null;
    return thread();
  }

  function recentMessages(item, id, limit) {
    check();
    if (thread() !== id || !selected(item)) {
      throw new Error("Görüşme değişti. Karışıklığı önlemek için aktarım durdu.");
    }
    // Keep sender context for grouped rows, but never scroll through old pages.
    return api().readMessages().slice(-limit);
  }

  async function save(row) {
    // Workers already loaded before an update may only forward the body.
    const result = await chrome.runtime.sendMessage({
      type:"INBOX_THREAD", importId:state.importId, data:{...row, import_id:state.importId}
    });
    if (!result || result.error) throw new Error(result?.error || "Yerel sunucuya ulaşılamadı.");
    if (result.import_id && result.import_id !== state.importId) {
      throw new Error("Sunucu farklı bir aktarım kimliği döndürdü.");
    }
    state.saved += result.saved;
    state.processed++;
  }

  async function run(limits) {
    await until(() => api().findConversationList() && api().findConversationItems().length, 20000);
    const list = api().findConversationList();
    if (!list || !api().findConversationItems().length) {
      if (document.hidden) throw new Error("LinkedIn sekmesi arka planda yüklenmedi. Sekmeyi öne getirip tekrar deneyin.");
      if (document.querySelector('a[href*="/login"], form[action*="/login"]')) throw new Error("LinkedIn oturumunu açıp tekrar deneyin.");
      if (list) throw new Error("Mesaj listesi boş veya filtreli. LinkedIn’de gelen kutusunu kontrol edin.");
      throw new Error("LinkedIn mesaj listesi tanınmadı. Mesajlar sayfasını yenileyin ve liste görünürken tekrar deneyin.");
    }
    const initial = api().findConversationItems().find(selected);
    const position = list.scrollTop;
    const seen = new Set();
    list.scrollTop = 0;
    let lastThread = thread();
    const stopOnUserClick = e => { if (e.isTrusted && list.contains(e.target)) cancel = true; };
    document.addEventListener("click", stopOnUserClick, true);
    try {
      for (;;) {
        check();
        const items = api().findConversationItems();
        state.total = Math.min(limits.threads, items.length);
        if (seen.size >= limits.threads) break;
        const item = items.find(row => !seen.has(row));
        if (!item) {
          const more = [...list.querySelectorAll("button")].find(b =>
            /daha fazla görüşme yükle|load more conversations|show more conversations/i.test(b.textContent));
          if (!more) break;
          more.scrollIntoView({block:"nearest"});
          more.click();
          if (!await until(() => api().findConversationItems().length > items.length)) {
            throw new Error("Sonraki görüşme sayfası yüklenemedi.");
          }
          continue;
        }
        if (thread() !== lastThread) throw new Error("LinkedIn sekmesindeki görüşme değişti.");
        seen.add(item);
        item.scrollIntoView({block:"nearest"});
        let id;
        if (await until(() => link(item) && (link(item).pathname || item.querySelector("h3, [role=heading], .msg-conversation-listitem__participant-names, img[alt]")), 1200)) {
          id = await openRow(item);
        }
        lastThread = thread();
        if (!id) {
          state.failed++;
          state.lastFailure = link(item) ? "Görüşme içeriği doğrulanamadı" : "Görüşme bağlantısı yüklenmedi";
          continue;
        }
        const conv = api().getActiveConversation();
        const messages = recentMessages(item, id, limits.messages);
        if (!messages.length) { state.failed++; state.lastFailure = "Okunabilir metin yok"; continue; }
        const snippet = item.querySelector(".msg-conversation-card__message-snippet--v2, .msg-conversation-card__message-snippet");
        await save({conversation_url:conv.conversation_url, participant_name:conv.participant_name || "LinkedIn",
          participant_linkedin_url:conv.is_group ? null : conv.participant_linkedin_url,
          is_group:conv.is_group, preview:snippet?.textContent.trim(), messages});
      }
      check();
      if (initial?.isConnected && !selected(initial) && link(initial)) {
        link(initial).click();
        await until(() => selected(initial), 3000);
      }
    } finally {
      document.removeEventListener("click", stopOnUserClick, true);
      if (!cancel && list.isConnected) list.scrollTop = position;
    }
  }

  window.__dealflow_bulk = (request, limits = {}) => {
    if (request === "STOP_ALL") cancel = true;
    if (request === "SYNC_ALL" && !state.running) {
      cancel = false;
      Object.assign(state, {importId:crypto.randomUUID(), running:true, processed:0, total:0, saved:0, failed:0, error:null, lastFailure:null});
      const bounded = n => Number.isInteger(n) && n >= 1 && n <= 100 ? n : 10;
      run({threads:bounded(limits.threads), messages:bounded(limits.messages)}).catch(e => { state.error = e.message; }).then(async () => {
        const result = await chrome.runtime.sendMessage({type:"INBOX_FINISHED", result:{...state, running:false}});
        if (result?.error) state.error = result.error;
      }).catch(e => { state.error = e.message; }).finally(() => { state.running = false; });
    }
    return {...state};
  };
})();
