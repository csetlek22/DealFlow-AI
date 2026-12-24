'use client';

import { useCallback, useEffect, useState } from 'react';
import {
  Idea,
  PlaybookResponse,
  fetchIdeas,
  createIdea,
  updateIdea,
  archiveIdea,
  fetchPlaybook,
} from '../../lib/api';

export default function IdeasPage() {
  const [ideas, setIdeas] = useState<Idea[]>([]);
  const [selectedIdea, setSelectedIdea] = useState<Idea | null>(null);
  const [playbook, setPlaybook] = useState<PlaybookResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [showCreateForm, setShowCreateForm] = useState(false);
  const [newName, setNewName] = useState('');
  const [newHypothesis, setNewHypothesis] = useState('');
  const [editingIdea, setEditingIdea] = useState<Idea | null>(null);
  const [editName, setEditName] = useState('');
  const [editHypothesis, setEditHypothesis] = useState('');
  const [playbookLoading, setPlaybookLoading] = useState(false);

  const loadIdeas = useCallback(async () => {
    try {
      const data = await fetchIdeas();
      setIdeas(data.ideas);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to load ideas');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    loadIdeas();
  }, [loadIdeas]);

  const loadPlaybook = useCallback(async (ideaId: string) => {
    setPlaybookLoading(true);
    try {
      const data = await fetchPlaybook(ideaId);
      setPlaybook(data);
    } catch (err) {
      setPlaybook(null);
    } finally {
      setPlaybookLoading(false);
    }
  }, []);

  useEffect(() => {
    if (selectedIdea) {
      loadPlaybook(selectedIdea.id);
    } else {
      setPlaybook(null);
    }
  }, [selectedIdea, loadPlaybook]);

  const handleCreate = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    try {
      await createIdea(newName, newHypothesis);
      setShowCreateForm(false);
      setNewName('');
      setNewHypothesis('');
      await loadIdeas();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to create idea');
    }
  };

  const handleEdit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!editingIdea) return;
    setError(null);
    try {
      await updateIdea(editingIdea.id, editName, editHypothesis);
      setEditingIdea(null);
      setEditName('');
      setEditHypothesis('');
      await loadIdeas();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to update idea');
    }
  };

  const handleArchive = async (id: string) => {
    setError(null);
    try {
      await archiveIdea(id);
      if (selectedIdea?.id === id) {
        setSelectedIdea(null);
      }
      await loadIdeas();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to archive idea');
    }
  };

  const startEdit = (idea: Idea) => {
    setEditingIdea(idea);
    setEditName(idea.name);
    setEditHypothesis(idea.hypothesis || '');
  };

  if (loading) return <main style={styles.main}><p>Loading ideas...</p></main>;

  return (
    <main style={styles.main}>
      <header style={styles.header}>
        <h1>Ideas</h1>
        <button onClick={() => setShowCreateForm(!showCreateForm)} style={styles.primaryButton}>
          {showCreateForm ? 'Cancel' : 'Yeni Fikir'}
        </button>
      </header>

      {error && <div style={styles.error}>{error}</div>}

      {showCreateForm && (
        <form onSubmit={handleCreate} style={styles.form}>
          <label>
            Name:
            <input
              type="text"
              value={newName}
              onChange={(e) => setNewName(e.target.value)}
              style={styles.input}
              required
            />
          </label>
          <label>
            Hypothesis:
            <textarea
              value={newHypothesis}
              onChange={(e) => setNewHypothesis(e.target.value)}
              style={styles.textarea}
            />
          </label>
          <button type="submit" style={styles.primaryButton}>
            Create
          </button>
        </form>
      )}

      {ideas.length === 0 ? (
        <p style={styles.info}>No ideas yet. Create one to get started.</p>
      ) : (
        <div style={styles.list}>
          {ideas.map((idea) => (
            <div
              key={idea.id}
              style={{
                ...styles.card,
                ...(idea.status === 'active' ? styles.cardActive : styles.cardArchived),
                ...(selectedIdea?.id === idea.id ? styles.cardSelected : {}),
              }}
              onClick={() => setSelectedIdea(idea)}
            >
              <div style={styles.cardHeader}>
                <h3>{idea.name}</h3>
                <span style={styles.statusBadge}>
                  {idea.status === 'active' ? (
                    <span style={styles.statusActive}>Active</span>
                  ) : (
                    <span style={styles.statusArchived}>Archived</span>
                  )}
                </span>
              </div>
              {idea.hypothesis && (
                <p style={styles.hypothesis}>{idea.hypothesis}</p>
              )}
              <div style={styles.cardActions}>
                <button
                  onClick={(e) => {
                    e.stopPropagation();
                    startEdit(idea);
                  }}
                  style={styles.editButton}
                >
                  Edit
                </button>
                {idea.status === 'active' && (
                  <button
                    onClick={(e) => {
                      e.stopPropagation();
                      handleArchive(idea.id);
                    }}
                    style={styles.archiveButton}
                  >
                    Archive
                  </button>
                )}
              </div>
            </div>
          ))}
        </div>
      )}

      {editingIdea && (
        <div style={styles.modal}>
          <div style={styles.modalContent}>
            <h2>Edit idea</h2>
            <form onSubmit={handleEdit} style={styles.form}>
              <label>
                Name:
                <input
                  type="text"
                  value={editName}
                  onChange={(e) => setEditName(e.target.value)}
                  style={styles.input}
                  required
                />
              </label>
              <label>
                Hypothesis:
                <textarea
                  value={editHypothesis}
                  onChange={(e) => setEditHypothesis(e.target.value)}
                  style={styles.textarea}
                />
              </label>
              <div style={styles.formActions}>
                <button type="button" onClick={() => setEditingIdea(null)} style={styles.cancelButton}>
                  Cancel
                </button>
                <button type="submit" style={styles.primaryButton}>
                  Save
                </button>
              </div>
            </form>
          </div>
        </div>
      )}

      {selectedIdea && (
        <div style={styles.playbookSection}>
          <h3>Playbook for {selectedIdea.name}</h3>
          {playbookLoading ? (
            <p>Loading playbook...</p>
          ) : playbook ? (
            <div>
              {playbook.version === null ? (
                <p>No playbook configured yet.</p>
              ) : (
                <>
                  <p><strong>Version:</strong> {playbook.version}</p>
                  <p><strong>Problem:</strong> {playbook.config.problem_hypothesis}</p>
                  {playbook.config.target_industries.length > 0 && (
                    <p><strong>Industries:</strong> {playbook.config.target_industries.join(', ')}</p>
                  )}
                  {playbook.config.job_titles.length > 0 && (
                    <p><strong>Job Titles:</strong> {playbook.config.job_titles.join(', ')}</p>
                  )}
                </>
              )}
            </div>
          ) : (
            <p>No playbook available.</p>
          )}
        </div>
      )}
    </main>
  );
}

const styles: Record<string, React.CSSProperties> = {
  main: { padding: '2rem', maxWidth: '1200px', margin: '0 auto', fontFamily: 'system-ui, sans-serif' },
  header: { display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '1.5rem' },
  error: { background: '#fee', color: '#c00', padding: '0.75rem', borderRadius: '4px', marginBottom: '1rem' },
  info: { color: '#666', fontStyle: 'italic' },
  list: { display: 'grid', gridTemplateColumns: 'repeat(auto-fill, minmax(300px, 1fr))', gap: '1rem' },
  card: { border: '1px solid #ddd', borderRadius: '8px', padding: '1rem', backgroundColor: '#fafafa', cursor: 'pointer', transition: 'box-shadow 0.2s' },
  cardActive: { backgroundColor: '#f0f8ff', borderLeft: '4px solid #0070f3' },
  cardArchived: { opacity: 0.6 },
  cardSelected: { boxShadow: '0 0 0 2px #0070f3' },
  cardHeader: { display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', marginBottom: '0.5rem' },
  cardActions: { display: 'flex', gap: '0.5rem', marginTop: '0.75rem' },
  statusBadge: { fontSize: '0.75rem' },
  statusActive: { backgroundColor: '#d4edda', color: '#155724', padding: '0.25rem 0.5rem', borderRadius: '4px', fontWeight: 600 },
  statusArchived: { backgroundColor: '#e2e3e5', color: '#383d41', padding: '0.25rem 0.5rem', borderRadius: '4px', fontWeight: 600 },
  hypothesis: { fontSize: '0.875rem', color: '#555', margin: '0.5rem 0', lineHeight: 1.4 },
  editButton: { padding: '0.25rem 0.5rem', fontSize: '0.75rem', border: '1px solid #0070f3', backgroundColor: 'white', color: '#0070f3', borderRadius: '4px', cursor: 'pointer' },
  archiveButton: { padding: '0.25rem 0.5rem', fontSize: '0.75rem', border: '1px solid #dc3545', backgroundColor: 'white', color: '#dc3545', borderRadius: '4px', cursor: 'pointer' },
  form: { display: 'flex', flexDirection: 'column', gap: '1rem', marginBottom: '1.5rem', padding: '1rem', border: '1px solid #ddd', borderRadius: '8px', backgroundColor: '#f9f9f9' },
  input: { padding: '0.5rem', border: '1px solid #ddd', borderRadius: '4px', fontSize: '1rem', width: '100%', boxSizing: 'border-box' },
  textarea: { padding: '0.5rem', border: '1px solid #ddd', borderRadius: '4px', fontSize: '1rem', minHeight: '100px', fontFamily: 'inherit', width: '100%', boxSizing: 'border-box' },
  formActions: { display: 'flex', justifyContent: 'flex-end', gap: '0.5rem', marginTop: '0.5rem' },
  primaryButton: { padding: '0.5rem 1rem', backgroundColor: '#0070f3', color: 'white', border: 'none', borderRadius: '4px', cursor: 'pointer', fontSize: '1rem' },
  cancelButton: { padding: '0.5rem 1rem', backgroundColor: 'white', color: '#666', border: '1px solid #ddd', borderRadius: '4px', cursor: 'pointer', fontSize: '1rem' },
  modal: { position: 'fixed', top: 0, left: 0, right: 0, bottom: 0, backgroundColor: 'rgba(0,0,0,0.5)', display: 'flex', alignItems: 'center', justifyContent: 'center', zIndex: 1000 },
  modalContent: { backgroundColor: 'white', padding: '2rem', borderRadius: '8px', minWidth: '400px', maxWidth: '600px', maxHeight: '80vh', overflowY: 'auto' },
  playbookSection: { marginTop: '2rem', padding: '1.5rem', border: '1px solid #ddd', borderRadius: '8px', backgroundColor: '#f9f9f9' },
};
