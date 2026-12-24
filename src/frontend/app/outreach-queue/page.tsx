'use client';

import { useCallback, useEffect, useState } from 'react';
import {
  OutreachQueueItem,
  fetchOutreachQueue,
  saveOutreachNote,
  sendOutreach,
  acceptOutreach,
} from '../../lib/api';
import { openConversationUrl } from '../../lib/extension';

export default function OutreachQueuePage() {
  const [items, setItems] = useState<OutreachQueueItem[]>([]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [noteText, setNoteText] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [sending, setSending] = useState(false);
  const [accepting, setAccepting] = useState(false);

  const loadQueue = useCallback(async () => {
    try {
      const data = await fetchOutreachQueue();
      setItems(data.items);
      if (data.items.length > 0 && !selectedId) {
        setSelectedId(data.items[0].prospect_id);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to load queue');
    } finally {
      setLoading(false);
    }
  }, [selectedId]);

  useEffect(() => {
    loadQueue();
  }, []);

  const selectedItem = items.find(i => i.prospect_id === selectedId);

  useEffect(() => {
    if (selectedItem) {
      setNoteText(selectedItem.note || '');
    }
  }, [selectedItem]);

  const handleSaveNote = async () => {
    if (!selectedId) return;
    setSaving(true);
    setError(null);
    try {
      await saveOutreachNote(selectedId, noteText, 'en');
      await loadQueue();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to save note');
    } finally {
      setSaving(false);
    }
  };

  const handleSend = async () => {
    if (!selectedId) return;
    setSending(true);
    setError(null);
    try {
      await sendOutreach(selectedId);
      if (selectedItem?.person_linkedin_url) {
        openConversationUrl(selectedItem.person_linkedin_url);
      }
      await loadQueue();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to send');
    } finally {
      setSending(false);
    }
  };

  const handleAccept = async () => {
    if (!selectedId) return;
    setAccepting(true);
    setError(null);
    try {
      await acceptOutreach(selectedId, 'manual');
      await loadQueue();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to record acceptance');
    } finally {
      setAccepting(false);
    }
  };

  if (loading) return <main style={styles.main}><p>Loading outreach queue...</p></main>;

  return (
    <main style={styles.main}>
      <header style={styles.header}>
        <h1>Outreach Queue</h1>
        <span style={styles.meta}>{items.length} prospect(s)</span>
      </header>

      {error && <div style={styles.error}>{error}</div>}

      <div style={styles.layout}>
        <aside style={styles.sidebar}>
          {items.length === 0 ? (
            <p>No prospects in queue.</p>
          ) : (
            <ul style={styles.list}>
              {items.map((item) => (
                <li
                  key={item.prospect_id}
                  onClick={() => setSelectedId(item.prospect_id)}
                  style={{
                    ...styles.listItem,
                    ...(selectedId === item.prospect_id ? styles.listItemActive : {}),
                  }}
                >
                  <strong>{item.person_name || '(no person)'}</strong>
                  <span style={styles.meta}>{item.idea_name}</span>
                  <span style={styles.meta}>{item.organization_name}</span>
                  <span style={{ ...styles.badge, background: stateColor(item.state) }}>
                    {item.state}
                  </span>
                </li>
              ))}
            </ul>
          )}
        </aside>

        <section style={styles.detail}>
          {selectedItem ? (
            <>
              <h2>{selectedItem.person_name || '(no person)'}</h2>
              <p style={styles.meta}>
                {selectedItem.person_title && `${selectedItem.person_title} | `}
                {selectedItem.idea_name} - {selectedItem.organization_name}
              </p>
              <p style={styles.hypothesis}>
                <strong>Hypothesis:</strong> {selectedItem.idea_hypothesis || 'N/A'}
              </p>

              {selectedItem.guidelines && (
                <div style={styles.guidelinesBox}>
                  <strong>Guidelines:</strong>
                  <p>{selectedItem.guidelines}</p>
                </div>
              )}

              <div style={styles.noteSection}>
                <label style={styles.label}>
                  Draft Note ({noteText.length}/{selectedItem.max_chars})
                </label>
                <textarea
                  value={noteText}
                  onChange={(e) => setNoteText(e.target.value)}
                  style={styles.textarea}
                  rows={6}
                  placeholder="Write your invitation note..."
                />
                <button
                  onClick={handleSaveNote}
                  disabled={saving || noteText.length > selectedItem.max_chars}
                  style={styles.saveButton}
                >
                  {saving ? 'Saving...' : 'Save Note'}
                </button>
              </div>

              <div style={styles.actions}>
                {selectedItem.state === 'INVITE_READY' && selectedItem.note && (
                  <button
                    onClick={handleSend}
                    disabled={sending}
                    style={styles.sendButton}
                  >
                    {sending ? 'Sending...' : 'Mark as Sent'}
                  </button>
                )}
                {selectedItem.state === 'INVITE_SENT' && (
                  <button
                    onClick={handleAccept}
                    disabled={accepting}
                    style={styles.acceptButton}
                  >
                    {accepting ? 'Recording...' : 'Record Acceptance'}
                  </button>
                )}
                {selectedItem.sent_at && (
                  <span style={styles.meta}>
                    Sent: {new Date(selectedItem.sent_at).toLocaleString()}
                  </span>
                )}
                {selectedItem.accepted_at && (
                  <span style={styles.meta}>
                    Accepted: {new Date(selectedItem.accepted_at).toLocaleString()}
                  </span>
                )}
              </div>
            </>
          ) : (
            <p>Select a prospect from the queue.</p>
          )}
        </section>
      </div>
    </main>
  );
}

function stateColor(state: string): string {
  switch (state) {
    case 'QUALIFIED': return '#0070f3';
    case 'INVITE_READY': return '#ffc107';
    case 'INVITE_SENT': return '#6610f2';
    case 'ACCEPTED_VERIFIED': return '#28a745';
    default: return '#666';
  }
}

const styles: Record<string, React.CSSProperties> = {
  main: { padding: '2rem', maxWidth: '1200px', margin: '0 auto', fontFamily: 'system-ui, sans-serif' },
  header: { display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '1rem' },
  meta: { color: '#666', fontSize: '0.85rem' },
  error: { color: '#d32f2f', background: '#ffeaea', padding: '0.5rem', borderRadius: '4px', marginBottom: '1rem' },
  layout: { display: 'grid', gridTemplateColumns: '300px 1fr', gap: '1rem' },
  sidebar: { borderRight: '1px solid #eaeaea', paddingRight: '1rem', overflowY: 'auto' },
  list: { listStyle: 'none', padding: 0, margin: 0 },
  listItem: {
    padding: '0.75rem', borderBottom: '1px solid #eee', cursor: 'pointer',
    display: 'flex', flexDirection: 'column', gap: '0.25rem',
  },
  listItemActive: { background: '#f0f7ff', borderLeft: '3px solid #0070f3' },
  badge: {
    padding: '0.2rem 0.4rem', borderRadius: '4px', color: '#fff',
    fontSize: '0.7rem', fontWeight: 600, textTransform: 'uppercase' as const,
    display: 'inline-block', marginTop: '0.25rem',
  },
  detail: { paddingLeft: '1rem' },
  hypothesis: { margin: '0.5rem 0', fontSize: '0.9rem' },
  guidelinesBox: {
    background: '#f5f5f5', padding: '0.75rem', borderRadius: '4px',
    marginBottom: '1rem', fontSize: '0.85rem',
  },
  noteSection: { marginBottom: '1rem' },
  label: { display: 'block', marginBottom: '0.25rem', fontWeight: 600, fontSize: '0.85rem' },
  textarea: {
    width: '100%', padding: '0.5rem', border: '1px solid #ccc',
    borderRadius: '4px', fontSize: '0.9rem', fontFamily: 'inherit',
    resize: 'vertical' as const,
  },
  saveButton: {
    marginTop: '0.5rem', padding: '0.5rem 1rem', background: '#0070f3', color: '#fff',
    border: 'none', borderRadius: '4px', cursor: 'pointer', fontSize: '0.85rem',
  },
  actions: { display: 'flex', gap: '0.75rem', alignItems: 'center', marginTop: '1rem' },
  sendButton: {
    padding: '0.5rem 1rem', background: '#28a745', color: '#fff',
    border: 'none', borderRadius: '4px', cursor: 'pointer', fontSize: '0.85rem',
  },
  acceptButton: {
    padding: '0.5rem 1rem', background: '#6610f2', color: '#fff',
    border: 'none', borderRadius: '4px', cursor: 'pointer', fontSize: '0.85rem',
  },
};
