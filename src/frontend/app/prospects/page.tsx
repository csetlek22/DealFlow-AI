'use client';

import { useCallback, useEffect, useState } from 'react';
import {
  Prospect,
  ProspectDetail,
  ProspectsListParams,
  fetchProspects,
  fetchProspectDetail,
  fetchIdeas,
  Idea,
} from '../../lib/api';

// Connection state color mapping
const STATE_COLORS: Record<string, string> = {
  DISCOVERED: '#6c757d',
  QUALIFIED: '#17a2b8',
  INVITE_READY: '#ffc107',
  INVITE_SENT: '#fd7e14',
  ACCEPTED_VERIFIED: '#28a745',
  MESSAGE_READY: '#20c997',
  AWAITING_REPLY: '#007bff',
  DISCOVERY_ACTIVE: '#6610f2',
  MEETING_REQUESTED: '#e83e8c',
  QUALIFIED_OPPORTUNITY: '#28a745',
  CLOSED: '#6c757d',
  DECLINED: '#dc3545',
  OPTED_OUT: '#dc3545',
  DISCONNECTED: '#6c757d',
  REVIEW_REQUIRED: '#ffc107',
};

function getStateColor(state: string): string {
  return STATE_COLORS[state] || '#6c757d';
}

export default function ProspectsPage() {
  const [prospects, setProspects] = useState<Prospect[]>([]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [detail, setDetail] = useState<ProspectDetail | null>(null);
  const [ideas, setIdeas] = useState<Idea[]>([]);
  const [filters, setFilters] = useState<ProspectsListParams>({});
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);

  // Load ideas for filter dropdown
  useEffect(() => {
    fetchIdeas()
      .then((data) => setIdeas(data.ideas.filter((i) => i.status === 'active')))
      .catch(() => {});
  }, []);

  const loadProspects = useCallback(async () => {
    try {
      setLoading(true);
      const data = await fetchProspects(filters);
      setProspects(data.prospects);
      if (data.prospects.length > 0 && !selectedId) {
        setSelectedId(data.prospects[0].prospect_id);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to load prospects');
    } finally {
      setLoading(false);
    }
  }, [filters, selectedId]);

  useEffect(() => {
    loadProspects();
  }, []);

  useEffect(() => {
    if (!selectedId) return;
    fetchProspectDetail(selectedId)
      .then(setDetail)
      .catch(() => setDetail(null));
  }, [selectedId]);

  const handleFilterChange = <K extends keyof ProspectsListParams>(key: K, value: ProspectsListParams[K]) => {
    setFilters((prev) => {
      const next = { ...prev };
      if (value === undefined || value === '') {
        delete next[key];
      } else {
        next[key] = value;
      }
      return next;
    });
  };

  const handleApplyFilters = () => {
    loadProspects();
  };

  if (loading) return <main style={styles.main}><p>Loading prospects...</p></main>;

  return (
    <main style={styles.main}>
      <header style={styles.header}>
        <h1>Prospects</h1>
        <span style={styles.count}>{prospects.length} prospect(s)</span>
      </header>

      {error && <div style={styles.error}>{error}</div>}

      {/* Filters */}
      <div style={styles.filters}>
        <div style={styles.filterGroup}>
          <label style={styles.filterLabel}>Idea</label>
          <select
            style={styles.filterSelect}
            value={filters.idea_id || ''}
            onChange={(e) => handleFilterChange('idea_id', e.target.value || undefined)}
          >
            <option value="">All Ideas</option>
            {ideas.map((idea) => (
              <option key={idea.id} value={idea.id}>
                {idea.name}
              </option>
            ))}
          </select>
        </div>

        <div style={styles.filterGroup}>
          <label style={styles.filterLabel}>State</label>
          <select
            style={styles.filterSelect}
            value={filters.state || ''}
            onChange={(e) => handleFilterChange('state', e.target.value || undefined)}
          >
            <option value="">All States</option>
            <option value="DISCOVERED">Discovered</option>
            <option value="QUALIFIED">Qualified</option>
            <option value="INVITE_READY">Invite Ready</option>
            <option value="INVITE_SENT">Invite Sent</option>
            <option value="ACCEPTED_VERIFIED">Accepted Verified</option>
            <option value="MESSAGE_READY">Message Ready</option>
            <option value="AWAITING_REPLY">Awaiting Reply</option>
            <option value="DISCOVERY_ACTIVE">Discovery Active</option>
            <option value="MEETING_REQUESTED">Meeting Requested</option>
            <option value="QUALIFIED_OPPORTUNITY">Qualified Opportunity</option>
            <option value="CLOSED">Closed</option>
            <option value="DECLINED">Declined</option>
            <option value="OPTED_OUT">Opted Out</option>
            <option value="DISCONNECTED">Disconnected</option>
            <option value="REVIEW_REQUIRED">Review Required</option>
          </select>
        </div>

        <div style={styles.filterGroup}>
          <label style={styles.filterLabel}>Min Fit Score</label>
          <input
            type="number"
            style={styles.filterInput}
            placeholder="0"
            value={filters.min_fit_score ?? ''}
            onChange={(e) =>
              handleFilterChange('min_fit_score', e.target.value ? parseInt(e.target.value, 10) : undefined)
            }
            min="0"
            max="10"
          />
        </div>

        <button onClick={handleApplyFilters} style={styles.filterButton}>
          Apply Filters
        </button>
      </div>

      <div style={styles.layout}>
        <aside style={styles.sidebar}>
          {prospects.length === 0 ? (
            <p>No prospects found.</p>
          ) : (
            <ul style={styles.list}>
              {prospects.map((p) => (
                <li
                  key={p.prospect_id}
                  onClick={() => setSelectedId(p.prospect_id)}
                  style={{
                    ...styles.listItem,
                    ...(selectedId === p.prospect_id ? styles.listItemActive : {}),
                  }}
                >
                  <strong>{p.person_name || '(no person)'}</strong>
                  <span style={styles.meta}>{p.idea_name} - {p.organization_name}</span>
                  <div style={styles.badges}>
                    <span style={{ ...styles.stateBadge, background: getStateColor(p.state) }}>
                      {p.state.replace(/_/g, ' ')}
                    </span>
                    {p.fit_score !== null && (
                      <span style={styles.scoreBadge} title="Fit Score">
                        F:{p.fit_score}
                      </span>
                    )}
                    {p.icp_score !== null && (
                      <span style={styles.scoreBadge} title="ICP Score">
                        I:{p.icp_score}
                      </span>
                    )}
                    {p.message_count > 0 && (
                      <span style={styles.msgBadge}>{p.message_count} msgs</span>
                    )}
                  </div>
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
                {detail.idea_name} - {detail.organization_name}
              </p>

              {/* Contact info */}
              <div style={styles.contactInfo}>
                {detail.person_email && (
                  <div>
                    <strong>Email:</strong> {detail.person_email}
                  </div>
                )}
                {detail.person_linkedin_url && (
                  <div>
                    <strong>LinkedIn:</strong>{' '}
                    <a href={detail.person_linkedin_url} target="_blank" rel="noopener noreferrer">
                      Profile
                    </a>
                  </div>
                )}
              </div>

              {/* State badge */}
              <div style={styles.detailState}>
                <span style={{ ...styles.stateBadge, background: getStateColor(detail.state) }}>
                  {detail.state.replace(/_/g, ' ')}
                </span>
                {detail.do_not_contact && (
                  <span style={styles.dncBadge}>Do Not Contact</span>
                )}
              </div>

              {/* Scores */}
              <div style={styles.scores}>
                <h3>Scores</h3>
                <div style={styles.scoreGrid}>
                  <div style={styles.scoreItem}>
                    <span style={styles.scoreLabel}>Fit</span>
                    <span style={styles.scoreValue}>{detail.fit_score ?? '-'}/10</span>
                  </div>
                  <div style={styles.scoreItem}>
                    <span style={styles.scoreLabel}>ICP</span>
                    <span style={styles.scoreValue}>{detail.icp_score ?? '-'}/3</span>
                  </div>
                  <div style={styles.scoreItem}>
                    <span style={styles.scoreLabel}>Biz Need</span>
                    <span style={styles.scoreValue}>{detail.business_need_score ?? '-'}/3</span>
                  </div>
                  <div style={styles.scoreItem}>
                    <span style={styles.scoreLabel}>Recency</span>
                    <span style={styles.scoreValue}>{detail.recency_score ?? '-'}/2</span>
                  </div>
                  <div style={styles.scoreItem}>
                    <span style={styles.scoreLabel}>Signal</span>
                    <span style={styles.scoreValue}>{detail.signal_strength_score ?? '-'}/2</span>
                  </div>
                </div>
              </div>

              {/* Rationale */}
              {detail.rationale && (
                <div style={styles.rationale}>
                  <h4>Rationale</h4>
                  <p>{detail.rationale}</p>
                </div>
              )}

              {/* Messages */}
              <h3>Messages</h3>
              <div style={styles.messages}>
                {detail.messages.length === 0 ? (
                  <p>No messages yet.</p>
                ) : (
                  detail.messages.map((m) => (
                    <div
                      key={m.id}
                      style={{
                        ...styles.message,
                        ...(m.direction === 'outbound' ? styles.messageOut : styles.messageIn),
                      }}
                    >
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
            <p>Select a prospect to view details.</p>
          )}
        </section>
      </div>
    </main>
  );
}

const styles: Record<string, React.CSSProperties> = {
  main: { padding: '2rem', maxWidth: '1200px', margin: '0 auto', fontFamily: 'system-ui, sans-serif' },
  header: { display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '1rem' },
  count: { color: '#666', fontSize: '0.9rem' },
  error: { color: '#d32f2f', background: '#ffeaea', padding: '0.5rem', borderRadius: '4px', marginBottom: '1rem' },
  filters: {
    display: 'flex',
    gap: '1rem',
    alignItems: 'flex-end',
    marginBottom: '1rem',
    padding: '1rem',
    background: '#f8f9fa',
    borderRadius: '4px',
  },
  filterGroup: { display: 'flex', flexDirection: 'column', gap: '0.25rem' },
  filterLabel: { fontSize: '0.8rem', color: '#666', fontWeight: 500 },
  filterSelect: { padding: '0.5rem', border: '1px solid #ddd', borderRadius: '4px', fontSize: '0.9rem' },
  filterInput: { padding: '0.5rem', border: '1px solid #ddd', borderRadius: '4px', fontSize: '0.9rem', width: '80px' },
  filterButton: {
    padding: '0.5rem 1rem',
    background: '#0070f3',
    color: '#fff',
    border: 'none',
    borderRadius: '4px',
    cursor: 'pointer',
    fontSize: '0.9rem',
  },
  layout: { display: 'grid', gridTemplateColumns: '320px 1fr', gap: '1rem' },
  sidebar: { borderRight: '1px solid #eaeaea', paddingRight: '1rem', overflowY: 'auto' },
  list: { listStyle: 'none', padding: 0, margin: 0 },
  listItem: { padding: '0.75rem', borderBottom: '1px solid #eee', cursor: 'pointer', display: 'flex', flexDirection: 'column', gap: '0.25rem' },
  listItemActive: { background: '#f0f7ff', borderLeft: '3px solid #0070f3' },
  meta: { color: '#666', fontSize: '0.8rem' },
  badges: { display: 'flex', gap: '0.25rem', flexWrap: 'wrap', marginTop: '0.25rem' },
  stateBadge: {
    color: '#fff',
    fontSize: '0.7rem',
    padding: '0.15rem 0.4rem',
    borderRadius: '3px',
    fontWeight: 500,
  },
  scoreBadge: {
    background: '#e9ecef',
    color: '#495057',
    fontSize: '0.7rem',
    padding: '0.15rem 0.4rem',
    borderRadius: '3px',
    fontWeight: 500,
  },
  msgBadge: {
    color: '#0070f3',
    fontSize: '0.7rem',
    fontWeight: 600,
  },
  detail: { paddingLeft: '1rem' },
  contactInfo: { margin: '1rem 0', padding: '0.75rem', background: '#f8f9fa', borderRadius: '4px', fontSize: '0.9rem' },
  detailState: { margin: '1rem 0', display: 'flex', gap: '0.5rem', alignItems: 'center' },
  dncBadge: {
    background: '#dc3545',
    color: '#fff',
    fontSize: '0.75rem',
    padding: '0.2rem 0.5rem',
    borderRadius: '3px',
    fontWeight: 500,
  },
  scores: { margin: '1rem 0' },
  scoreGrid: { display: 'grid', gridTemplateColumns: 'repeat(5, 1fr)', gap: '0.5rem', marginTop: '0.5rem' },
  scoreItem: { display: 'flex', flexDirection: 'column', alignItems: 'center', padding: '0.5rem', background: '#f8f9fa', borderRadius: '4px' },
  scoreLabel: { fontSize: '0.75rem', color: '#666' },
  scoreValue: { fontSize: '1rem', fontWeight: 600, color: '#333' },
  rationale: { margin: '1rem 0', padding: '0.75rem', background: '#fff3cd', borderRadius: '4px', fontSize: '0.9rem' },
  messages: { display: 'flex', flexDirection: 'column', gap: '0.5rem' },
  message: { padding: '0.75rem', borderRadius: '6px', maxWidth: '80%' },
  messageOut: { background: '#e3f2fd', alignSelf: 'flex-end' },
  messageIn: { background: '#f5f5f5', alignSelf: 'flex-start' },
  messageHeader: { display: 'flex', justifyContent: 'space-between', gap: '0.5rem', marginBottom: '0.25rem' },
  messageMeta: { color: '#888', fontSize: '0.75rem' },
};
