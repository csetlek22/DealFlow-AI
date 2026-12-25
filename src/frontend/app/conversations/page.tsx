'use client';

import { useCallback, useEffect, useRef, useState } from 'react';
import { searchMessages, suggestIdea, Conversation, ConversationDetail, Draft, FailedSync, Idea, SyncStatus, fetchConversations, fetchConversationDetail, fetchDraft, fetchFailedSyncs, fetchIdeas, fetchSyncStatus, reclassifyConversation, retryFailedSync } from '../../lib/api';
import { openConversationUrl, triggerSync } from '../../lib/extension';

export default function ConversationsPage() {
  const [conversations, setConversations] = useState<Conversation[]>([]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [detail, setDetail] = useState<ConversationDetail | null>(null);
  const [draft, setDraft] = useState<Draft | null>(null);
  const [syncStatus, setSyncStatus] = useState<SyncStatus | null>(null);
  const [failedSyncs, setFailedSyncs] = useState<FailedSync[]>([]);
  const [failedSyncsExpanded, setFailedSyncsExpanded] = useState(false);
  const [retryingIds, setRetryingIds] = useState<Set<string>>(new Set());
  const [revision, refresh] = useState(0);
  const [query, setQuery] = useState('');
  const [matches, setMatches] = useState<string[]>([]);
  const [filter, setFilter] = useState('all');
  const [importId, setImportId] = useState<string>();
  const [newOnly, setNewOnly] = useState(true);
  const scope = newOnly ? importId : undefined;
  const [limits, setLimits] = useState({threads:10, messages:10});
  const limitsEdited = useRef(false);
  const validLimits = Object.values(limits).every(n => Number.isInteger(n) && n >= 1 && n <= 100);
  const [daily, setDaily] = useState(false);
  const [savedCount, setSavedCount] = useState<number | null>(null);
  const [lastImport, setLastImport] = useState('');
  const lastScan = syncStatus?.last_scan;
  const [bulk, setBulk] = useState(false);
  const [syncing, setSyncing] = useState(false);
  const [summary, setSummary] = useState("");
  const [syncError, setSyncError] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [ideas, setIdeas] = useState<Idea[]>([]);
  const [reclassifying, setReclassifying] = useState(false);
  const [reclassifyMessage, setReclassifyMessage] = useState<{ type: 'success' | 'error'; text: string } | null>(null);

  const loadSequence = useRef(0);
  const loadConversations = useCallback(async () => {
    const sequence = ++loadSequence.current;
    try {
      if (newOnly && !scope) return;
      const data = await fetchConversations(scope);
      if (sequence !== loadSequence.current) return;
      setError(null);
      setConversations(data.conversations);
      setSelectedId(id => data.conversations.some(row => row.prospect_id === id)
        ? id : data.conversations[0]?.prospect_id || null);
    } catch (err) {
      if (sequence === loadSequence.current) setError(err instanceof Error ? err.message : 'Failed to load conversations');
    } finally {
      setLoading(false);
    }
  }, [newOnly, scope]);

  const loadFailedSyncs = useCallback(async () => {
    try {
      const data = await fetchFailedSyncs();
      setFailedSyncs(data.failed_syncs);
    } catch {
      // Failed syncs are non-critical; silently ignore.
    }
  }, []);

  const loadIdeas = useCallback(async () => {
    try {
      const data = await fetchIdeas();
      setIdeas(data.ideas.filter((i) => i.status === 'active'));
    } catch {
      // Ideas are needed for reclassification but not critical for rendering.
    }
  }, []);

  useEffect(() => {
    if (window.location.hash === '#gecmis') {
      setNewOnly(false);
      window.history.replaceState(window.history.state, '', window.location.pathname + window.location.search);
    }
  }, []);

  useEffect(() => {
    loadConversations();
  }, [loadConversations]);

  useEffect(() => {
    if (!newOnly) loadFailedSyncs();
    loadIdeas();
  }, [newOnly, loadFailedSyncs, loadIdeas]);

  useEffect(() => {
    if (!selectedId) { setDetail(null); return; }
    let cancelled = false;
    setReclassifyMessage(null);
    setDetail(null);
    setDraft(null);
    Promise.all([fetchConversationDetail(selectedId, scope), selectedId.startsWith('inbox-') ? null : fetchDraft(selectedId).catch(() => null)])
      .then(([contact, reply]) => {
        if (!cancelled) { setDetail(contact); setDraft(reply); }
      })
      .catch(() => { if (!cancelled) setError('Could not load conversation'); });
    return () => { cancelled = true; };
  }, [selectedId, revision, scope]);

  useEffect(() => {
    if (bulk) return;
    let disposed = false;
    async function status() {
      const data = await fetchSyncStatus().catch(() => null);
      if (!disposed && data) setSyncStatus(data);
      try {
        const settings = await triggerSync('GET_AUTOMATION');
        if (disposed) return;
        if (settings.limits && !limitsEdited.current) setLimits(settings.limits);
        setDaily(!!settings.dailyEnabled);
        if (settings.running) setBulk(true);
        const last = settings.lastImport;
        if (last) setLastImport(new Date(last.at).toLocaleString() + ' · ' +
          (last.error || (last.processed + ' görüşme · ' + last.saved + ' yeni mesaj · ' +
            (last.failed || 0) + ' yüklenemedi' + (last.lastFailure ? ' · ' + last.lastFailure : ''))));
      } catch { /* Still allow browsing stored conversations without Chrome. */ }
    }
    status();
    const timer = setInterval(status, 10000);
    return () => { disposed = true; clearInterval(timer); };
  }, [bulk]);

  const saveLimits = async () => {
    if (!validLimits) throw new Error('1 ile 100 arasında tam sayı girin.');
    let result;
    try {
      result = await triggerSync('SET_LIMITS', limits);
    } catch {
      throw new Error('Tarama sınırları doğrulanamadı. DealFlow eklentisini yenileyin.');
    }
    if (result.limits?.threads !== limits.threads || result.limits?.messages !== limits.messages) throw new Error('Sınırları kaydetmek için Chrome eklentisini yenileyin.');
    limitsEdited.current = false;
  };

  const toggleDaily = async () => {
    setSyncError(null);
    try {
      if (!daily) await saveLimits();
      const result = await triggerSync(daily ? 'DISABLE_AUTOMATION' : 'ENABLE_AUTOMATION');
      setDaily(!!result.dailyEnabled);
    } catch (e) {
      setSyncError(e instanceof Error ? e.message : 'Zamanlama kaydedilemedi.');
    }
  };

  const clearView = () => {
    loadSequence.current++;
    setSelectedId(null); setDetail(null); setConversations([]); setDraft(null);
    setFilter('all'); setQuery(''); setMatches([]); setError(null);
  };

  const handleBulk = async (stop = false) => {
    setSyncError(null);
    setSyncing(true);
    if (!stop) {
      clearView();
      setNewOnly(true); setSavedCount(null); setImportId(undefined); setSummary(''); setLastImport('');
    }
    try {
      if (!stop) {
        const server = await fetchSyncStatus();
        if (!server.scoped_imports) throw new Error('Eski DealFlow sunucusu çalışıyor. Tarama başlatılmadı.');
        await saveLimits();
      }
      const result = await triggerSync(stop ? 'STOP_ALL' : 'SYNC_ALL');
      if (!stop) {
        if (!result.importId) throw new Error('Aktarım kimliği alınamadı. Chrome eklentisini yenileyin.');
        setImportId(result.importId);
      }
      setBulk(!!result.running);
    } catch (err) {
      setSyncError(err instanceof Error ? err.message : 'Aktarım başlatılamadı.');
    } finally {
      setSyncing(false);
    }
  };

  useEffect(() => {
    if (!bulk) return;
    let disposed = false;
    let timer: ReturnType<typeof setTimeout>;
    async function poll() {
      try {
        const status = await triggerSync('SYNC_STATUS');
        if (disposed) return;
        // Chrome can finish before the first status poll is delivered.
        if (status.importId && (status.importId !== importId || !newOnly)) {
          clearView();
          setNewOnly(true);
          setSavedCount(null);
          setImportId(status.importId);
          return;
        }
        setSavedCount(status.saved ?? null);
        setSummary(((status.processed || 0) + status.failed) + '/' + (status.total || 0) + ' görüşme kontrol edildi · ' +
          status.saved + ' yeni mesaj · ' + status.failed + ' yüklenemedi' +
          (status.lastFailure ? ' · ' + status.lastFailure : ''));
        await loadConversations();
        if (disposed) return;
        setSyncStatus(await fetchSyncStatus());
        if (disposed) return;
        if (!status.running) {
          setBulk(false);
          refresh(n => n + 1);
        } else if (!disposed) timer = setTimeout(poll, 2000);
      } catch (err) {
        setBulk(false);
        setSyncError(err instanceof Error ? err.message : 'Aktarım durdu.');
        await loadConversations();
      }
    }
    poll();
    return () => { disposed = true; clearTimeout(timer); };
  }, [bulk, loadConversations, importId, newOnly]);

  const refreshInboxThread = async () => {
    setSyncError(null);
    setSyncing(true);
    try {
      const result = await triggerSync('SYNC_INBOX_CURRENT');
      setSummary('LinkedIn’de açık görüşme · ' + result.saved + ' yeni mesaj · ' +
        result.duplicates + ' kayıtlı mesaj');
      await loadConversations();
      setSyncStatus(await fetchSyncStatus());
      refresh(n => n + 1);
    } catch (err) {
      setSyncError(err instanceof Error ? err.message : 'Aktarım başarısız.');
    } finally {
      setSyncing(false);
    }
  };

  const handleRetry = async (failedId: string) => {
    setRetryingIds((prev) => new Set(prev).add(failedId));
    try {
      await retryFailedSync(failedId);
      await loadFailedSyncs();
    } catch (err) {
      setSyncError(err instanceof Error ? err.message : 'Retry failed');
    } finally {
      setRetryingIds((prev) => {
        const next = new Set(prev);
        next.delete(failedId);
        return next;
      });
    }
  };

  const handleCopyAndOpen = async () => {
    if (!draft || !detail) return;
    try {
      await navigator.clipboard.writeText(draft.content);
      const target = detail.conversation_url || detail.person_linkedin_url;
      if (target) openConversationUrl(target);
    } catch (err) {
      setError('Could not copy the draft.');
    }
  };

  const handleSuggestion = async () => {
    if (!detail) return;
    setReclassifying(true);
    try {
      const result = await suggestIdea(detail.prospect_id);
      const idea = ideas.find(i => i.id === result.idea_id);
      setReclassifyMessage({type: 'success', text: idea
        ? 'Suggested idea: ' + idea.name + '. Use the dropdown to confirm a change.'
        : 'No matching idea found.'});
    } catch {
      setReclassifyMessage({type: 'error', text: 'Idea classification unavailable.'});
    } finally {
      setReclassifying(false);
    }
  };

  const handleReclassify = async (newIdeaId: string) => {
    if (!detail || !newIdeaId || newIdeaId === detail.idea_id) return;
    setReclassifying(true);
    setReclassifyMessage(null);
    try {
      await reclassifyConversation(detail.prospect_id, newIdeaId);
      setReclassifyMessage({ type: 'success', text: 'Reclassified successfully.' });
      // Refresh detail and conversation list to reflect new idea
      const updatedDetail = await fetchConversationDetail(detail.prospect_id, scope);
      setDetail(updatedDetail);
      await loadConversations();
    } catch (err) {
      setReclassifyMessage({
        type: 'error',
        text: err instanceof Error ? err.message : 'Reclassify failed',
      });
    } finally {
      setReclassifying(false);
    }
  };

  const normalize = (value: string) => value.toLowerCase().normalize('NFD')
    .replace(/[\u0300-\u036f]/g, '').replace(/ı/g, 'i');
  const search = normalize(query.trim());
  useEffect(() => {
    setMatches([]);
    if (!search || (newOnly && !scope)) return;
    const controller = new AbortController();
    const timer = setTimeout(() => {
      searchMessages(search, controller.signal, scope).then(ids => {
        if (!controller.signal.aborted) setMatches(ids);
      }).catch(() => {
        if (!controller.signal.aborted) setError('Mesaj araması başarısız oldu.');
      });
    }, 250);
    return () => { clearTimeout(timer); controller.abort(); };
  }, [search, revision, newOnly, scope]);

  const filtered = search ? conversations.filter(c => matches.includes(c.prospect_id) ||
    normalize([c.person_name, c.last_message_preview, c.idea_name, c.suggested_idea].join(' ')).includes(search)
  ) : conversations;
  const filters = [
    {id:'all', label:'Tümü', rows:filtered},
    {id:'inbound', label:'Son mesaj karşı taraftan', rows:filtered.filter(c => c.last_direction === 'inbound')},
    {id:'outbound', label:'Son mesaj benden', rows:filtered.filter(c => c.last_direction === 'outbound')},
    {id:'unknown', label:'Gönderen belirsiz', rows:filtered.filter(c => c.last_direction === 'unknown')},
    {id:'suggested', label:'Fikir önerisi var', rows:filtered.filter(c => c.suggested_idea)},
    {id:'assigned', label:'Fikirle eşleşmiş', rows:filtered.filter(c => c.idea_name)},
  ];
  const displayedCount = conversations.reduce((sum, row) => sum + row.message_count, 0);
  const inconsistent = newOnly && !bulk && savedCount != null && savedCount > displayedCount;
  const visible = filters.find(f => f.id === filter)?.rows || [];
  const selected = conversations.find(c => c.prospect_id === selectedId);

  if (loading) return <main style={styles.main}><p>Loading conversations...</p></main>;

  return (
    <main style={styles.main}>
      <header style={styles.header}>
        <h1>Conversations</h1>
        <a href="/daily-run">Daily Run →</a>
        <button onClick={() => handleBulk(bulk)} disabled={syncing || (!bulk && !validLimits)} style={styles.syncButton}>
          {bulk ? 'Aktarımı durdur' : 'Son görüşmeleri senkronize et'}
        </button>
      </header>

      <section style={{display:'flex', gap:16, alignItems:'center', flexWrap:'wrap'}}>
        {(['threads', 'messages'] as const).map(key => (
          <label key={key}>
            {key === 'threads' ? 'Son görüşme sayısı' : 'Görüşme başına son mesaj sayısı'}{' '}
            <input type="number" min={1} max={100} step={1} disabled={bulk || syncing}
              style={{width:72, padding:6}} value={limits[key] || ''}
              onChange={e => {
                limitsEdited.current = true;
                setLimits({...limits, [key]:Number(e.target.value)});
              }} />
          </label>
        ))}
        <button disabled={syncing || bulk || !validLimits} onClick={async () => {
          setSyncError(null);
          try { await saveLimits(); setSummary('Sınırlar kaydedildi.'); }
          catch (e) { setSyncError(e instanceof Error ? e.message : 'Kaydedilemedi.'); }
        }}>Sınırları kaydet</button>
      </section>
      {!validLimits && <p role="alert">1 ile 100 arasında tam sayı girin.</p>}
      <p style={styles.meta}>Eklenti LinkedIn listesinin başından tarar. Okunmamış görüşmeler okundu olarak işaretlenebilir.</p>
      <label style={styles.meta}>
        <input type="checkbox" checked={daily} onChange={toggleDaily} />
        Her gün 09.00’dan sonra Chrome ve sunucu açıkken otomatik aktar ve uygun yanıtları taslak olarak hazırla
      </label>
      {!newOnly && lastImport && !bulk && !syncError && <p style={styles.meta}>Son toplu aktarım · {lastImport}</p>}
      {syncStatus && <p style={styles.meta}>
        {syncStatus.model_enabled ? 'İlk 5 mesajla model önerileri açık' : 'Yerel konu önerileri açık'}
        {syncStatus.processing ? ' · Görüşmeler işleniyor…' : syncStatus.last_review &&
          (syncStatus.last_review.error ? ' · İşlem hatası · ' + syncStatus.last_review.error :
          ' · Son işlemde ' + syncStatus.last_review.drafts + ' yeni taslak')}
      </p>}
      {summary && <p role="status">{summary}</p>}
      {syncError && <div style={styles.error}>{syncError}</div>}
      {syncStatus && (
        <div style={styles.syncStatus}>
          Last sync: {syncStatus.last_synced_at ? new Date(syncStatus.last_synced_at).toLocaleString() : 'Never'}
          {' | '}
          {newOnly ? 'Bu aktarımda yeni mesaj kaydedilen görüşme sayısı · ' + conversations.length :
            syncStatus.conversation_count + ' conversation(s)'}
        </div>
      )}

      {!newOnly && failedSyncs.length > 0 && (
        <div style={styles.failedSyncsSection}>
          <button
            onClick={() => setFailedSyncsExpanded(!failedSyncsExpanded)}
            style={styles.failedSyncsBanner}
          >
            {failedSyncsExpanded ? '\u25BC' : '\u25B6'} {failedSyncs.length} conversation okunamadi
          </button>
          {failedSyncsExpanded && (
            <div style={styles.failedSyncsList}>
              {failedSyncs.map((fs) => (
                <div key={fs.id} style={styles.failedSyncItem}>
                  <div style={styles.failedSyncInfo}>
                    <span style={styles.failedSyncUrl}>{fs.conversation_url}</span>
                    <span style={styles.failedSyncError}>{fs.error_reason}</span>
                    <span style={styles.failedSyncMeta}>
                      {fs.retry_count} retry attempt(s) | Last: {new Date(fs.last_attempted_at).toLocaleString()}
                    </span>
                  </div>
                  <button
                    onClick={() => handleRetry(fs.id)}
                    disabled={retryingIds.has(fs.id)}
                    style={styles.retryButton}
                  >
                    {retryingIds.has(fs.id) ? 'Tekrar deneniyor...' : 'Tekrar Dene'}
                  </button>
                </div>
              ))}
            </div>
          )}
        </div>
      )}

      {error && <div style={styles.error}>{error}</div>}

      <div style={{display:'flex', alignItems:'center', gap:12, marginBottom:12}}>
        <strong>{!newOnly ? 'Kayıtlı geçmiş' : bulk ? 'LinkedIn taranıyor…' :
          importId ? 'Bu aktarımda yeni kaydedilen mesajlar' : 'Aktarım bekleniyor'}</strong>
        <button disabled={bulk || syncing} onClick={() => {
          clearView();
          setNewOnly(!newOnly);
        }}>{newOnly ? 'Geçmişi göster' : 'Aktarım ekranına dön'}</button>
        {!bulk && !syncing && lastScan && (!newOnly || lastScan.import_id !== importId) &&
          <button onClick={() => {
            clearView();
            setSummary(''); setSyncError(null);
            setSavedCount(lastScan.saved);
            setNewOnly(true); setImportId(lastScan.import_id);
          }}>Son aktarımı aç</button>}
      </div>
      {newOnly && !importId && !bulk && <p style={styles.meta}>
        Sayfayı açmak LinkedIn taraması başlatmaz. {daily ? 'Günlük aktarım açık.' : 'Başlamak için “Son görüşmeleri senkronize et” düğmesine basın.'}
      </p>}
      {newOnly && !bulk && syncStatus?.message_count != null && (
        <p style={styles.meta}>Yerel geçmiş · {syncStatus.conversation_count} görüşme · {syncStatus.message_count} mesaj</p>
      )}
      {inconsistent && <p role="alert" style={styles.error}>
        {savedCount} mesaj kaydedildi. Aktarım listesinde {displayedCount} mesaj eşleşti.
        Kayıtları açmak için “Geçmişi göster” düğmesini kullanın. Tekrar tarama gerekmiyor.
      </p>}
      <nav aria-label="Görüşme filtreleri" style={{display:'flex', gap:8, flexWrap:'wrap', marginBottom:16}}>
        {filters.map(f => <button key={f.id} aria-pressed={filter === f.id}
          style={{...styles.syncButton, background:filter === f.id ? '#075985' : '#eff6ff',
            color:filter === f.id ? 'white' : '#164e63'}}
          onClick={() => {setFilter(f.id); setSelectedId(f.rows[0]?.prospect_id || null);}}>
          {f.label} · {f.rows.length}
        </button>)}
      </nav>
      <div style={styles.layout}>
        <aside style={styles.sidebar}>
          <input type="search" value={query} onChange={e => setQuery(e.target.value)}
            aria-label="Görüşmelerde ara" placeholder="İsim, fikir veya mesajlarda ara"
            style={{width:'100%', boxSizing:'border-box', padding:'0.65rem', border:'1px solid #cbd5e1', borderRadius:6}} />
          {search && <p style={styles.meta}>{visible.length} sonuç</p>}
          {conversations.length === 0 ? (
            <p>{newOnly ? (importId && !bulk && savedCount === 0 && !syncError && !error ? 'Bu aktarımda yeni mesaj kaydedilmedi.' : inconsistent ? 'Kayıtlı mesajlara geçmişten ulaşabilirsiniz.' : 'Yeni mesajlar burada görünecek.') : 'Kayıtlı görüşme yok.'}</p>
          ) : (
            <ul style={styles.list}>
              {visible.map((c) => (
                <li
                  key={c.prospect_id}
                  tabIndex={0}
                  onKeyDown={e => { if (e.key === 'Enter') setSelectedId(c.prospect_id); }}
                  onClick={() => setSelectedId(c.prospect_id)}
                  style={{
                    ...styles.listItem,
                    ...(selectedId === c.prospect_id ? styles.listItemActive : {}),
                  }}
                >
                  <strong>{c.person_name || '(no person)'}</strong>
                  <span style={styles.meta}>{c.state === 'INBOX' ? (c.idea_name || (c.suggested_idea ? 'Öneri · ' + c.suggested_idea : 'LinkedIn · Gelen kutusu')) : c.idea_name + ' - ' + c.organization_name}</span>
                  {c.last_message_preview && (
                    <span style={styles.preview}>{c.last_message_preview}</span>
                  )}
                  <span style={styles.badge}>{c.message_count} msgs</span>
                </li>
              ))}
            </ul>
          )}
        </aside>

        <section style={styles.detail}>
          {detail && visible.some(c => c.prospect_id === detail.prospect_id) ? (
            <>
              <h2>{detail.person_name || '(no person)'}</h2>
              <p style={styles.meta}>
                {detail.person_title && `${detail.person_title} | `}
                <strong>Idea:</strong>{' '}
                <select
                  value={detail.idea_id}
                  onChange={(e) => handleReclassify(e.target.value)}
                  disabled={reclassifying}
                  style={styles.ideaSelect}
                >
                  {!detail.idea_id && <option value="" disabled>Fikir seçin</option>}
                  {ideas.map((idea) => (
                    <option key={idea.id} value={idea.id}>
                      {idea.name}
                    </option>
                  ))}
                </select>
                {detail.state !== 'INBOX' && <> | {detail.organization_name} | State: {detail.state}</>}
                {selected?.suggested_idea && <> · Yerel anahtar kelime önerisi <strong>{selected.suggested_idea}</strong></>}
              </p>
              <div style={{ display: 'flex', gap: '1rem', alignItems: 'center', flexWrap: 'wrap' }}>
                {!newOnly && detail.state === 'INBOX' && <button style={styles.syncButton}
                  disabled={syncing || bulk} onClick={refreshInboxThread}>LinkedIn’de açık olanı güncelle</button>}
                {detail.conversation_url && <button style={styles.copyButton}
                  onClick={() => openConversationUrl(detail.conversation_url!)}>LinkedIn’de aç</button>}
                {detail.person_linkedin_url && <button style={styles.copyButton}
                  onClick={() => openConversationUrl(detail.person_linkedin_url!)}>Profili aç</button>}
              <button disabled={reclassifying} onClick={handleSuggestion}
                title="İlk beş mesajı DeepSeek ile sınıflandır">DeepSeek ile fikir öner (ilk 5 mesaj)</button>
              </div>
              {reclassifyMessage && (
                <div
                  style={
                    reclassifyMessage.type === 'success'
                      ? styles.successMessage
                      : styles.errorMessage
                  }
                >
                  {reclassifyMessage.text}
                </div>
              )}

              {detail.state !== 'INBOX' && <div style={styles.copyAndOpenSection}>
                {draft && (
                  <>
                    <div style={styles.draftBox}>
                      <strong>Latest draft:</strong>
                      <pre style={styles.draftContent}>{draft.content}</pre>
                    </div>
                    <button onClick={handleCopyAndOpen} style={styles.copyButton}>
                      Kopyala ve Ac
                    </button>
                  </>
                )}
                {!draft && <p style={styles.noDraft}>No draft available.{' '}
                  {['new', 'DISCOVERED', 'REVIEW_REQUIRED'].includes(detail.state) && 'Drafts require a recorded invitation note and manually verified acceptance.'}
                </p>}
              </div>}

              <h3>Messages</h3>
              <div style={styles.messages}>
                {detail.messages.length === 0 ? (
                  <p>{detail.preview || 'No messages yet.'}</p>
                ) : (
                  detail.messages.map((m) => (
                    <div key={m.id} style={{
                      ...styles.message,
                      ...(m.direction === 'outbound' ? styles.messageOut : styles.messageIn),
                    }}>
                      <div style={styles.messageHeader}>
                        <strong>{m.direction === 'unknown' ? 'Gönderen belirsiz' :
                          m.direction === 'outbound' ? (m.authored_by === 'ai' ? 'AI' : 'You') :
                          (m.sender || 'Contact')}{m.inferred && ' (tahmini)'}</strong>
                        <span style={styles.messageMeta}>{m.source} | {m.created_at}</span>
                      </div>
                      <div style={{whiteSpace: 'pre-wrap', overflowWrap: 'anywhere'}}>
                        {m.content.split(/(https:\/\/(?:www\.)?linkedin\.com\/(?:feed\/update|posts)\/[^\s]+)/g)
                          .map((part, i) => i % 2
                            ? <a key={i} href={part} target="_blank" rel="noopener noreferrer">LinkedIn’de görüntüle</a>
                            : part)}
                      </div>
                    </div>
                  ))
                )}
              </div>
            </>
          ) : (
            <p>Select a conversation.</p>
          )}
        </section>
      </div>
    </main>
  );
}

const styles: Record<string, React.CSSProperties> = {
  main: { padding: '2rem', maxWidth: '1200px', margin: '0 auto', fontFamily: 'system-ui, sans-serif' },
  header: { display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '1rem' },
  syncButton: {
    padding: '0.5rem 1rem', background: '#0070f3', color: '#fff',
    border: 'none', borderRadius: '4px', cursor: 'pointer', fontSize: '0.9rem',
  },
  syncStatus: { color: '#666', fontSize: '0.85rem', marginBottom: '1rem' },
  error: { color: '#d32f2f', background: '#ffeaea', padding: '0.5rem', borderRadius: '4px', marginBottom: '1rem' },
  failedSyncsSection: { marginBottom: '1rem' },
  failedSyncsBanner: {
    display: 'block', width: '100%', textAlign: 'left',
    padding: '0.5rem 0.75rem', background: '#fff3cd', color: '#856404',
    border: '1px solid #ffc107', borderRadius: '4px', cursor: 'pointer',
    fontSize: '0.9rem', fontWeight: 600,
  },
  failedSyncsList: {
    border: '1px solid #ffc107', borderTop: 'none', borderRadius: '0 0 4px 4px',
    padding: '0.5rem', background: '#fffdf5',
  },
  failedSyncItem: {
    display: 'flex', justifyContent: 'space-between', alignItems: 'center',
    padding: '0.5rem', borderBottom: '1px solid #ffeaa7', gap: '0.5rem',
  },
  failedSyncInfo: { display: 'flex', flexDirection: 'column', gap: '0.15rem', flex: 1, minWidth: 0 },
  failedSyncUrl: { fontSize: '0.8rem', color: '#333', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' },
  failedSyncError: { fontSize: '0.8rem', color: '#d32f2f' },
  failedSyncMeta: { fontSize: '0.7rem', color: '#888' },
  retryButton: {
    padding: '0.35rem 0.75rem', background: '#0070f3', color: '#fff',
    border: 'none', borderRadius: '4px', cursor: 'pointer', fontSize: '0.8rem',
    whiteSpace: 'nowrap', flexShrink: 0,
  },
  layout: { display: 'grid', gridTemplateColumns: '300px 1fr', gap: '1rem' },
  sidebar: { maxHeight: '72vh', borderRight: '1px solid #eaeaea', paddingRight: '1rem', overflowY: 'auto' },
  list: { listStyle: 'none', padding: 0, margin: 0 },
  listItem: { padding: '0.75rem', borderBottom: '1px solid #eee', cursor: 'pointer', display: 'flex', flexDirection: 'column', gap: '0.25rem' },
  listItemActive: { background: '#f0f7ff', borderLeft: '3px solid #0070f3' },
  meta: { color: '#666', fontSize: '0.8rem' },
  ideaSelect: {
    fontSize: '0.8rem',
    padding: '2px 4px',
    borderRadius: '3px',
    border: '1px solid #ccc',
    background: '#fff',
  },
  successMessage: {
    color: '#155724',
    background: '#d4edda',
    padding: '0.4rem 0.6rem',
    borderRadius: '4px',
    fontSize: '0.85rem',
    marginBottom: '0.5rem',
  },
  errorMessage: {
    color: '#721c24',
    background: '#f8d7da',
    padding: '0.4rem 0.6rem',
    borderRadius: '4px',
    fontSize: '0.85rem',
    marginBottom: '0.5rem',
  },
  preview: { color: '#888', fontSize: '0.8rem', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' },
  badge: { color: '#0070f3', fontSize: '0.75rem', fontWeight: 600 },
  detail: { paddingLeft: '1rem', minWidth: 0, maxHeight: '72vh', overflowY: 'auto' },
  copyAndOpenSection: { margin: '1rem 0' },
  draftBox: { background: '#f5f5f5', padding: '1rem', borderRadius: '4px', marginBottom: '0.5rem' },
  draftContent: { whiteSpace: 'pre-wrap', margin: '0.5rem 0 0 0', fontSize: '0.9rem' },
  copyButton: {
    padding: '0.5rem 1rem', background: '#28a745', color: '#fff',
    border: 'none', borderRadius: '4px', cursor: 'pointer',
  },
  noDraft: { color: '#888', fontStyle: 'italic' },
  messages: { display: 'flex', flexDirection: 'column', gap: '0.5rem' },
  message: { padding: '0.75rem', borderRadius: '6px', maxWidth: '80%' },
  messageOut: { background: '#e3f2fd', alignSelf: 'flex-end' },
  messageIn: { background: '#f5f5f5', alignSelf: 'flex-start' },
  messageHeader: { display: 'flex', justifyContent: 'space-between', gap: '0.5rem', marginBottom: '0.25rem' },
  messageMeta: { color: '#888', fontSize: '0.75rem' },
};
