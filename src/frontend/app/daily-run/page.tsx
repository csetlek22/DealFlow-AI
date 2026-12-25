'use client';

import { useCallback, useEffect, useState } from 'react';
import {
  DailyRun,
  StagedDraft,
  fetchDailyRuns,
  fetchLatestDailyRun,
  startDailyRun,
  approveDraft,
  approveSelected,
  rejectDraft,
} from '../../lib/api';
import { openConversationUrl } from '../../lib/extension';

export default function DailyRunPage() {
  const [runs, setRuns] = useState<DailyRun[]>([]);
  const [latestRun, setLatestRun] = useState<DailyRun | null>(null);
  const [drafts, setDrafts] = useState<StagedDraft[]>([]);
  const [approved, setApproved] = useState<StagedDraft[]>([]);
  const [escalated, setEscalated] = useState<StagedDraft[]>([]);
  const [selected, setSelected] = useState<string[]>([]);
  const [starting, setStarting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);

  const loadRuns = useCallback(async () => {
    try {
      const data = await fetchDailyRuns();
      setRuns(data.runs);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to load runs');
    }
  }, []);

  const loadLatest = useCallback(async () => {
    try {
      const data = await fetchLatestDailyRun();
      setLatestRun(data.run);
      setDrafts(data.drafts);
      setApproved(data.approved || []);
      setEscalated(data.escalated || []);
      setSelected([]);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to load latest run');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    loadLatest();
    loadRuns();
  }, []);

  const handleStartRun = async () => {
    setStarting(true);
    setError(null);
    try {
      await startDailyRun();
      await loadLatest();
      await loadRuns();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to start run');
    } finally {
      setStarting(false);
    }
  };

  const handleBatch = async () => {
    setStarting(true);
    setError(null);
    try {
      const result = await approveSelected(selected);
      if (result.blocked.length) setError(result.blocked.map(b => b.reason).join(' '));
      await loadLatest();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Approval failed');
    } finally {
      setStarting(false);
    }
  };

  const handleApprove = async (runId: string, draftId: string) => {
    try {
      await approveDraft(runId, draftId);
      await loadLatest();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to approve draft');
    }
  };

  const handleReject = async (runId: string, draftId: string) => {
    try {
      await rejectDraft(runId, draftId);
      await loadLatest();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to reject draft');
    }
  };

  const handleCopyAndOpen = async (draft: StagedDraft) => {
    try {
      await navigator.clipboard.writeText(draft.content);
      const target = draft.conversation_url || draft.person_linkedin_url;
      if (target) openConversationUrl(target);
    } catch (err) {
      setError('Could not copy the draft.');
    }
  };

  if (loading) {
    return <main style={styles.main}><p>Loading daily run...</p></main>;
  }

  return (
    <main style={styles.main}>
      <header style={styles.header}>
        <h1>Daily Run</h1>
        <a href="/conversations">Conversations →</a>
        <button
          onClick={handleStartRun}
          disabled={starting}
          style={styles.startButton}
        >
          {starting ? 'Starting...' : 'Start Daily Run'}
        </button>
      </header>

      {error && <div style={styles.error}>{error}</div>}

      {latestRun && (
        <section style={styles.statusSection}>
          <h2>Current Run Status</h2>
          <div style={styles.runCard}>
            <div style={styles.runStatus}>
              <strong>Status:</strong> {latestRun.status}
            </div>
            <div style={styles.runMeta}>
              <span>Phase: {latestRun.phase}</span>
              {latestRun.stop_reason && <span>Reason: {latestRun.stop_reason}</span>}
            </div>
            <div style={styles.runCounts}>
              <span>Read: {latestRun.read_count}</span>
              <span>Written: {latestRun.write_count}</span>
              <span>Unmatched: {latestRun.unmatched_count}</span>
            </div>
          </div>
        </section>
      )}

      {drafts.length > 0 && latestRun && (
        <section style={styles.draftsSection}>
          <h2>Pending Drafts</h2>
          {selected.length > 0 && (
            <button disabled={starting} onClick={handleBatch} style={styles.approveButton}>
              Approve selected ({selected.length})
            </button>
          )}
          <div style={styles.draftsList}>
            {drafts.map((draft) => (
              <div key={draft.id} style={styles.draftCard}>
                <div style={styles.draftHeader}>
                  <input type="checkbox" aria-label={'Select ' + draft.person_name}
                    checked={selected.includes(draft.id)}
                    onChange={() => setSelected(ids => ids.includes(draft.id)
                      ? ids.filter(id => id !== draft.id) : [...ids, draft.id])} />
                  <strong>{draft.person_name || 'Unknown'}</strong>
                  <span style={styles.draftMeta}>
                    {draft.idea_name} · {draft.prospect_state}
                  </span>
                </div>
                <div style={styles.draftContent}>
                  {draft.content}
                </div>
                <div style={styles.draftActions}>
                  <button
                    onClick={() => handleApprove(draft.run_id, draft.id)}
                    style={styles.approveButton}
                  >
                    Approve
                  </button>
                  <button
                    onClick={() => handleReject(draft.run_id, draft.id)}
                    style={styles.rejectButton}
                  >
                    Reject
                  </button>
                  <button
                    onClick={() => handleCopyAndOpen(draft)}
                    style={styles.copyButton}
                  >
                    Kopyala ve Ac
                  </button>
                </div>
              </div>
            ))}
          </div>
        </section>
      )}

      <section style={styles.draftsSection}>
        <h2>Approved queue ({approved.length})</h2>
        <p>Send manually in LinkedIn. Daily Run prepares drafts at 09:00 local time while the API is running.</p>
        {approved.map(d => (
          <article key={d.id} style={styles.draftCard}>
            <strong>{d.person_name} · {d.idea_name}</strong>
            <p style={styles.draftContent}>{d.content}</p>
            <button onClick={() => handleCopyAndOpen(d)} style={styles.copyButton}>Kopyala ve Aç</button>
          </article>
        ))}
      </section>
      {escalated.length > 0 && <section>
        <h2>Needs your review</h2>
        {escalated.map(d => <p key={d.id}>{d.person_name} · {d.escalation_reason}</p>)}
      </section>}
      <section style={styles.historySection}>
        <h2>Run History</h2>
        {runs.length === 0 ? (
          <p>No runs yet.</p>
        ) : (
          <div style={styles.runsList}>
            {runs.map((run) => (
              <div key={run.id} style={styles.historyCard}>
                <div style={styles.historyHeader}>
                  <strong>{run.status}</strong>
                  <span style={styles.historyMeta}>
                    {new Date(run.started_at).toLocaleString()}
                  </span>
                </div>
                <div style={styles.historyCounts}>
                  <span>Read: {run.read_count}</span>
                  <span>Written: {run.write_count}</span>
                  <span>Unmatched: {run.unmatched_count}</span>
                </div>
                {run.stop_reason && (
                  <div style={styles.historyReason}>
                    Reason: {run.stop_reason}
                  </div>
                )}
              </div>
            ))}
          </div>
        )}
      </section>
    </main>
  );
}

const styles: Record<string, React.CSSProperties> = {
  main: {
    padding: '2rem',
    maxWidth: '1200px',
    margin: '0 auto',
    fontFamily: 'system-ui, sans-serif',
  },
  header: {
    display: 'flex',
    justifyContent: 'space-between',
    alignItems: 'center',
    marginBottom: '1.5rem',
  },
  startButton: {
    padding: '0.5rem 1rem',
    background: '#28a745',
    color: '#fff',
    border: 'none',
    borderRadius: '4px',
    cursor: 'pointer',
    fontSize: '0.9rem',
  },
  error: {
    color: '#d32f2f',
    background: '#ffeaea',
    padding: '0.5rem',
    borderRadius: '4px',
    marginBottom: '1rem',
  },
  statusSection: {
    marginBottom: '2rem',
  },
  runCard: {
    background: '#f5f5f5',
    padding: '1rem',
    borderRadius: '4px',
    marginBottom: '1rem',
  },
  runStatus: {
    fontSize: '1.1rem',
    marginBottom: '0.5rem',
  },
  runMeta: {
    display: 'flex',
    gap: '1rem',
    color: '#666',
    fontSize: '0.9rem',
    marginBottom: '0.5rem',
  },
  runCounts: {
    display: 'flex',
    gap: '1.5rem',
    fontSize: '0.9rem',
    color: '#333',
  },
  draftsSection: {
    marginBottom: '2rem',
  },
  draftsList: {
    display: 'flex',
    flexDirection: 'column',
    gap: '1rem',
  },
  draftCard: {
    background: '#fff',
    border: '1px solid #eaeaea',
    borderRadius: '6px',
    padding: '1rem',
  },
  draftHeader: {
    display: 'flex',
    justifyContent: 'space-between',
    alignItems: 'center',
    marginBottom: '0.5rem',
  },
  draftMeta: {
    color: '#666',
    fontSize: '0.85rem',
  },
  draftContent: {
    background: '#f9f9f9',
    padding: '0.75rem',
    borderRadius: '4px',
    marginBottom: '0.75rem',
    fontSize: '0.9rem',
    whiteSpace: 'pre-wrap',
  },
  draftActions: {
    display: 'flex',
    gap: '0.5rem',
  },
  approveButton: {
    padding: '0.4rem 0.8rem',
    background: '#28a745',
    color: '#fff',
    border: 'none',
    borderRadius: '4px',
    cursor: 'pointer',
  },
  rejectButton: {
    padding: '0.4rem 0.8rem',
    background: '#dc3545',
    color: '#fff',
    border: 'none',
    borderRadius: '4px',
    cursor: 'pointer',
  },
  copyButton: {
    padding: '0.4rem 0.8rem',
    background: '#0070f3',
    color: '#fff',
    border: 'none',
    borderRadius: '4px',
    cursor: 'pointer',
  },
  historySection: {
    marginTop: '2rem',
  },
  runsList: {
    display: 'flex',
    flexDirection: 'column',
    gap: '0.75rem',
  },
  historyCard: {
    background: '#f9f9f9',
    padding: '0.75rem',
    borderRadius: '4px',
    border: '1px solid #eaeaea',
  },
  historyHeader: {
    display: 'flex',
    justifyContent: 'space-between',
    alignItems: 'center',
    marginBottom: '0.5rem',
  },
  historyMeta: {
    color: '#888',
    fontSize: '0.8rem',
  },
  historyCounts: {
    display: 'flex',
    gap: '1rem',
    fontSize: '0.85rem',
    color: '#333',
    marginBottom: '0.25rem',
  },
  historyReason: {
    fontSize: '0.85rem',
    color: '#d32f2f',
  },
};
