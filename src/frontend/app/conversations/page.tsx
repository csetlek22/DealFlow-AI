'use client';

import { useCallback, useEffect, useState } from 'react';
import { Conversation, ConversationDetail, Draft, FailedSync, Idea, SyncStatus, fetchConversations, fetchConversationDetail, fetchDraft, fetchFailedSyncs, fetchIdeas, fetchSyncStatus, reclassifyConversation, retryFailedSync } from '../../lib/api';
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
  const [syncing, setSyncing] = useState(false);
  const [syncError, setSyncError] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [ideas, setIdeas] = useState<Idea[]>([]);
  const [reclassifying, setReclassifying] = useState(false);
  const [reclassifyMessage, setReclassifyMessage] = useState<{ type: 'success' | 'error'; text: string } | null>(null);

  const loadConversations = useCallback(async () => {
    try {
      const data = await fetchConversations();
      setConversations(data.conversations);
      if (data.conversations.length > 0 && !selectedId) {
        setSelectedId(data.conversations[0].prospect_id);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to load conversations');
    } finally {
      setLoading(false);
    }
  }, [selectedId]);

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
    loadConversations();
    loadFailedSyncs();
    loadIdeas();
  }, []);

  useEffect(() => {
    if (!selectedId) return;
    fetchConversationDetail(selectedId)
      .then(setDetail)
      .catch(() => setDetail(null));
    fetchDraft(selectedId)
      .then(setDraft)
      .catch(() => setDraft(null));
  }, [selectedId]);

  useEffect(() => {
    fetchSyncStatus().then(setSyncStatus).catch(() => {});
  }, []);

  const handleSync = async () => {
    setSyncing(true);
    setSyncError(null);
    try {
      await triggerSync();
      const status = await fetchSyncStatus();
      setSyncStatus(status);
      await loadConversations();
      await loadFailedSyncs();
    } catch (err) {
      setSyncError(err instanceof Error ? err.message : 'Sync failed');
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
      if (detail.person_linkedin_url) {
        openConversationUrl(detail.person_linkedin_url);
      }
    } catch (err) {
      console.error('Copy failed', err);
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
      const updatedDetail = await fetchConversationDetail(detail.prospect_id);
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

  if (loading) return <main style={styles.main}><p>Loading conversations...</p></main>;

  return (
    <main style={styles.main}>
      <header style={styles.header}>
        <h1>Conversations</h1>
        <button onClick={handleSync} disabled={syncing} style={styles.syncButton}>
          {syncing ? 'Senkronize ediliyor...' : 'Senkronize Et'}
        </button>
      </header>

      {syncError && <div style={styles.error}>Sync error: {syncError}</div>}
      {syncStatus && (
        <div style={styles.syncStatus}>
          Last sync: {syncStatus.last_synced_at ? new Date(syncStatus.last_synced_at).toLocaleString() : 'Never'}
          {' | '}
          {syncStatus.conversation_count} conversation(s)
        </div>
      )}

      {failedSyncs.length > 0 && (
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

      <div style={styles.layout}>
        <aside style={styles.sidebar}>
          {conversations.length === 0 ? (
            <p>No conversations yet.</p>
          ) : (
            <ul style={styles.list}>
              {conversations.map((c) => (
                <li
                  key={c.prospect_id}
                  onClick={() => setSelectedId(c.prospect_id)}
                  style={{
                    ...styles.listItem,
                    ...(selectedId === c.prospect_id ? styles.listItemActive : {}),
                  }}
                >
                  <strong>{c.person_name || '(no person)'}</strong>
                  <span style={styles.meta}>{c.idea_name} - {c.organization_name}</span>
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
          {detail ? (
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
                  {ideas.map((idea) => (
                    <option key={idea.id} value={idea.id}>
                      {idea.name}
                    </option>
                  ))}
                </select>
                {' | '}
                {detail.organization_name} | State: {detail.state}
              </p>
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

              <div style={styles.copyAndOpenSection}>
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
                {!draft && <p style={styles.noDraft}>No draft available.</p>}
              </div>

              <h3>Messages</h3>
              <div style={styles.messages}>
                {detail.messages.length === 0 ? (
                  <p>No messages yet.</p>
                ) : (
                  detail.messages.map((m) => (
                    <div key={m.id} style={{
                      ...styles.message,
                      ...(m.direction === 'outbound' ? styles.messageOut : styles.messageIn),
                    }}>
                      <div style={styles.messageHeader}>
                        <strong>{m.direction === 'outbound' ? (m.authored_by === 'ai' ? 'AI' : 'You') : 'Contact'}</strong>
                        <span style={styles.messageMeta}>{m.source} | {m.created_at}</span>
                      </div>
                      <div>{m.content}</div>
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
  sidebar: { borderRight: '1px solid #eaeaea', paddingRight: '1rem', overflowY: 'auto' },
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
  detail: { paddingLeft: '1rem' },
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
