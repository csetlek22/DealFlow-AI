'use client';

import { useEffect, useState } from 'react';
import {
  fetchEvidence,
  fetchHypotheses,
  fetchMetrics,
  EvidenceRow,
  HypothesisSummary,
  IdeaMetrics,
} from '../../lib/api';

export default function InsightsPage() {
  const [metrics, setMetrics] = useState<IdeaMetrics[]>([]);
  const [hypotheses, setHypotheses] = useState<HypothesisSummary[]>([]);
  const [evidence, setEvidence] = useState<EvidenceRow[]>([]);
  const [filterClass, setFilterClass] = useState('');
  const [filterCategory, setFilterCategory] = useState('');
  const [filterIdeaId, setFilterIdeaId] = useState('');
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    loadData();
  }, []);

  useEffect(() => {
    if (metrics.length > 0) {
      loadEvidence();
    }
  }, [filterClass, filterCategory, filterIdeaId, metrics]);

  async function loadData() {
    try {
      setLoading(true);
      const [metricsData, hypothesesData] = await Promise.all([
        fetchMetrics(),
        fetchHypotheses(),
      ]);
      setMetrics(metricsData.ideas);
      setHypotheses(hypothesesData.hypotheses);
      setError(null);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to load data');
    } finally {
      setLoading(false);
    }
  }

  async function loadEvidence() {
    try {
      const filters: any = {};
      if (filterClass) filters.class = filterClass;
      if (filterCategory) filters.category = filterCategory;
      if (filterIdeaId) filters.idea_id = filterIdeaId;

      const data = await fetchEvidence(filters);
      setEvidence(data.evidence);
    } catch (err) {
      console.error('Failed to load evidence:', err);
    }
  }

  if (loading) {
    return <main style={styles.main}><p>Loading insights...</p></main>;
  }

  return (
    <main style={styles.main}>
      <h1>Validation Insights</h1>

      {error && <div style={styles.error}>{error}</div>}

      {/* Idea Metrics Section */}
      <section style={styles.section}>
        <h2>Idea Metrics</h2>
        {metrics.length === 0 ? (
          <p>No ideas found.</p>
        ) : (
          <div style={styles.metricsGrid}>
            {metrics.map((idea) => (
              <div key={idea.idea_id} style={styles.metricCard}>
                <h3 style={styles.metricTitle}>{idea.idea_name}</h3>
                <div style={styles.metricStatus}>
                  Status: <strong style={{ color: getHypothesisColor(idea.hypothesis_status) }}>
                    {idea.hypothesis_status}
                  </strong>
                </div>
                <div style={styles.funnelSection}>
                  <h4 style={styles.subTitle}>Funnel</h4>
                  <div style={styles.funnelRow}>
                    <span>Researched:</span>
                    <span>{idea.funnel.researched_prospects}</span>
                  </div>
                  <div style={styles.funnelRow}>
                    <span>Invitations:</span>
                    <span>{idea.funnel.invitations_sent}</span>
                  </div>
                  <div style={styles.funnelRow}>
                    <span>Accepted:</span>
                    <span>{idea.funnel.accepted_connections}</span>
                  </div>
                  <div style={styles.funnelRow}>
                    <span>Responses:</span>
                    <span>{idea.funnel.responses}</span>
                  </div>
                  <div style={styles.funnelRow}>
                    <span>Conversations:</span>
                    <span>{idea.funnel.discovery_conversations}</span>
                  </div>
                  <div style={styles.funnelRow}>
                    <span>Commercial:</span>
                    <span>{idea.funnel.commercial_signals}</span>
                  </div>
                </div>
                <div style={styles.hypothesisSection}>
                  <h4 style={styles.subTitle}>Hypothesis Support</h4>
                  <div style={styles.supportRow}>
                    <span>Support:</span>
                    <span style={{ color: '#28a745' }}>{idea.hypothesis_support.support}</span>
                  </div>
                  <div style={styles.supportRow}>
                    <span>Contradict:</span>
                    <span style={{ color: '#dc3545' }}>{idea.hypothesis_support.contradict}</span>
                  </div>
                  <div style={styles.supportRow}>
                    <span>Undetermined:</span>
                    <span>{idea.hypothesis_support.undetermined}</span>
                  </div>
                  <div style={styles.supportRow}>
                    <span>Total:</span>
                    <span><strong>{idea.hypothesis_support.total}</strong></span>
                  </div>
                </div>
              </div>
            ))}
          </div>
        )}
      </section>

      {/* Hypotheses Section */}
      <section style={styles.section}>
        <h2>Hypotheses Summary</h2>
        {hypotheses.length === 0 ? (
          <p>No hypotheses found.</p>
        ) : (
          <table style={styles.table}>
            <thead>
              <tr>
                <th style={styles.th}>Idea</th>
                <th style={styles.th}>Support</th>
                <th style={styles.th}>Contradict</th>
                <th style={styles.th}>Undetermined</th>
                <th style={styles.th}>Total</th>
              </tr>
            </thead>
            <tbody>
              {hypotheses.map((h) => (
                <tr key={h.idea_id}>
                  <td style={styles.td}>{h.idea_name}</td>
                  <td style={styles.td}>{h.support}</td>
                  <td style={styles.td}>{h.contradict}</td>
                  <td style={styles.td}>{h.undetermined}</td>
                  <td style={styles.td}><strong>{h.total}</strong></td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>

      {/* Evidence Section */}
      <section style={styles.section}>
        <h2>Evidence</h2>
        <div style={styles.filters}>
          <select
            value={filterIdeaId}
            onChange={(e) => setFilterIdeaId(e.target.value)}
            style={styles.select}
          >
            <option value="">All Ideas</option>
            {metrics.map((m) => (
              <option key={m.idea_id} value={m.idea_id}>{m.idea_name}</option>
            ))}
          </select>
          <select
            value={filterClass}
            onChange={(e) => setFilterClass(e.target.value)}
            style={styles.select}
          >
            <option value="">All Classes</option>
            <option value="customer_statement">Customer Statement</option>
            <option value="ai_inference">AI Inference</option>
            <option value="external_research">External Research</option>
            <option value="unverified_hypothesis">Unverified Hypothesis</option>
          </select>
          <select
            value={filterCategory}
            onChange={(e) => setFilterCategory(e.target.value)}
            style={styles.select}
          >
            <option value="">All Categories</option>
            <option value="problem">Problem</option>
            <option value="existing_solution">Existing Solution</option>
            <option value="workflow_cost">Workflow Cost</option>
            <option value="commercial_signal">Commercial Signal</option>
            <option value="unknown">Unknown</option>
          </select>
        </div>
        {evidence.length === 0 ? (
          <p>No evidence found.</p>
        ) : (
          <table style={styles.table}>
            <thead>
              <tr>
                <th style={styles.th}>Idea</th>
                <th style={styles.th}>Class</th>
                <th style={styles.th}>Category</th>
                <th style={styles.th}>Claim</th>
                <th style={styles.th}>Confidence</th>
                <th style={styles.th}>Supports</th>
              </tr>
            </thead>
            <tbody>
              {evidence.map((e) => (
                <tr key={e.id}>
                  <td style={styles.td}>{e.idea_name}</td>
                  <td style={styles.td}>{e.class}</td>
                  <td style={styles.td}>{e.category || '-'}</td>
                  <td style={styles.tdClaim}>{e.claim}</td>
                  <td style={styles.td}>{e.confidence}</td>
                  <td style={styles.td}>
                    {e.supports_hypothesis === 1 ? (
                      <span style={{ color: '#28a745' }}>Yes</span>
                    ) : e.supports_hypothesis === 0 ? (
                      <span style={{ color: '#dc3545' }}>No</span>
                    ) : (
                      <span style={{ color: '#666' }}>?</span>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>
    </main>
  );
}

function getHypothesisColor(status: string): string {
  switch (status) {
    case 'supported': return '#28a745';
    case 'contradicted': return '#dc3545';
    case 'unverified': return '#ffc107';
    case 'no_data': return '#666';
    case 'no_hypothesis': return '#aaa';
    default: return '#666';
  }
}

const styles: Record<string, React.CSSProperties> = {
  main: {
    padding: '2rem',
    maxWidth: '1200px',
    margin: '0 auto',
    fontFamily: 'system-ui, sans-serif',
  },
  error: {
    color: '#d32f2f',
    background: '#ffeaea',
    padding: '0.5rem',
    borderRadius: '4px',
    marginBottom: '1rem',
  },
  section: {
    marginBottom: '2rem',
  },
  metricsGrid: {
    display: 'grid',
    gridTemplateColumns: 'repeat(auto-fill, minmax(300px, 1fr))',
    gap: '1rem',
  },
  metricCard: {
    background: '#fff',
    border: '1px solid #eaeaea',
    borderRadius: '6px',
    padding: '1rem',
  },
  metricTitle: {
    margin: '0 0 0.5rem 0',
    fontSize: '1.1rem',
  },
  metricStatus: {
    marginBottom: '1rem',
    fontSize: '0.9rem',
  },
  funnelSection: {
    marginBottom: '1rem',
  },
  subTitle: {
    margin: '0 0 0.5rem 0',
    fontSize: '0.95rem',
    color: '#333',
  },
  funnelRow: {
    display: 'flex',
    justifyContent: 'space-between',
    fontSize: '0.85rem',
    marginBottom: '0.25rem',
  },
  hypothesisSection: {
    borderTop: '1px solid #eaeaea',
    paddingTop: '1rem',
  },
  supportRow: {
    display: 'flex',
    justifyContent: 'space-between',
    fontSize: '0.85rem',
    marginBottom: '0.25rem',
  },
  filters: {
    display: 'flex',
    gap: '0.75rem',
    marginBottom: '1rem',
    flexWrap: 'wrap' as const,
  },
  select: {
    padding: '0.5rem',
    border: '1px solid #ccc',
    borderRadius: '4px',
    fontSize: '0.9rem',
  },
  table: {
    width: '100%',
    borderCollapse: 'collapse' as const,
    fontSize: '0.9rem',
  },
  th: {
    textAlign: 'left' as const,
    padding: '0.5rem',
    borderBottom: '2px solid #eaeaea',
    fontWeight: 600,
  },
  td: {
    padding: '0.5rem',
    borderBottom: '1px solid #eaeaea',
    verticalAlign: 'top' as const,
  },
  tdClaim: {
    padding: '0.5rem',
    borderBottom: '1px solid #eaeaea',
    maxWidth: '400px',
    overflow: 'hidden',
    textOverflow: 'ellipsis',
    whiteSpace: 'nowrap',
  },
};
