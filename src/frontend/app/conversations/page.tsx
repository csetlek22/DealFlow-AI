'use client';

import { useCallback, useEffect, useState } from 'react';
import { Conversation, ConversationDetail, Draft, SyncStatus, fetchConversations, fetchConversationDetail, fetchDraft, fetchSyncStatus } from '../../lib/api';
import { openConversationUrl, triggerSync } from '../../lib/extension';

export default function ConversationsPage() {
  const [conversations, setConversations] = useState<Conversation[]>([]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [detail, setDetail] = useState<ConversationDetail | null>(null);
  const [draft, setDraft] = useState<Draft | null>(null);
  const [syncStatus, setSyncStatus] = useState<SyncStatus | null>(null);
  const [syncing, setSyncing] = useState(false);
  const [syncError, setSyncError] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);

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

  useEffect(() => {
    loadConversations();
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
    } catch (err) {
      setSyncError(err instanceof Error ? err.message : 'Sync failed');
    } finally {
      setSyncing(false);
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
                {detail.idea_name} - {detail.organization_name} | State: {detail.state}
              </p>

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
  layout: { display: 'grid', gridTemplateColumns: '300px 1fr', gap: '1rem' },
  sidebar: { borderRight: '1px solid #eaeaea', paddingRight: '1rem', overflowY: 'auto' },
  list: { listStyle: 'none', padding: 0, margin: 0 },
  listItem: { padding: '0.75rem', borderBottom: '1px solid #eee', cursor: 'pointer', display: 'flex', flexDirection: 'column', gap: '0.25rem' },
  listItemActive: { background: '#f0f7ff', borderLeft: '3px solid #0070f3' },
  meta: { color: '#666', fontSize: '0.8rem' },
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
