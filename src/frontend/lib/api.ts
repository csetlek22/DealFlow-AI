export interface Conversation {
  last_direction?: 'inbound' | 'outbound' | 'unknown';
  last_inferred?: boolean;
  suggested_idea?: string | null;
  prospect_id: string;
  person_name: string | null;
  person_title: string | null;
  idea_name: string;
  organization_name: string;
  state: string;
  do_not_contact: boolean;
  last_message_preview: string | null;
  message_count: number;
}

export interface ConversationsResponse {
  conversations: Conversation[];
  total: number;
}

export interface Message {
  sender?: string;
  inferred?: boolean;
  id: string;
  direction: 'inbound' | 'outbound' | 'unknown';
  content: string;
  authored_by: string;
  source: string;
  created_at: string;
}

export interface ConversationDetail {
  preview?: string;
  prospect_id: string;
  person_name: string | null;
  person_title: string | null;
  idea_id: string;
  idea_name: string;
  organization_name: string;
  state: string;
  do_not_contact: boolean;
  person_linkedin_url: string | null;
  conversation_url?: string | null;
  messages: Message[];
}

export interface Draft {
  prospect_id: string;
  id: string;
  content: string;
  created_at: string;
}

export interface SyncStatus {
  scoped_imports?: boolean;
  last_scan?: {import_id:string; saved:number} | null;
  fresh_inbox?: boolean;
  message_count?: number;
  processing?: boolean;
  model_enabled?: boolean;
  last_review?: {drafts?: number; classified?: number; error?: string};
  last_synced_at: string | null;
  conversation_count: number;
}

export interface FailedSync {
  id: string;
  conversation_url: string;
  error_reason: string;
  retry_count: number;
  last_attempted_at: string;
  created_at: string;
}

export interface FailedSyncsResponse {
  failed_syncs: FailedSync[];
  total: number;
}

export interface RetryFailedSyncResponse {
  id: string;
  conversation_url: string;
  error_reason: string;
  retry_count: number;
  status: string;
}

const API_BASE = 'http://localhost:8000';

export async function searchMessages(text: string, signal: AbortSignal, importId?: string): Promise<string[]> {
  const response = await fetch(API_BASE + '/api/conversations/search', {
    method: 'POST', headers: {'Content-Type':'application/json'}, signal,
    body: JSON.stringify({text, import_id: importId}),
  });
  if (!response.ok) throw new Error('Mesaj araması başarısız oldu.');
  return (await response.json()).ids;
}

function conversationScope(importId?: string) {
  return importId ? '?new_only=true&import_id=' + encodeURIComponent(importId) : '';
}

export async function fetchConversations(importId?: string): Promise<ConversationsResponse> {
  const response = await fetch(`${API_BASE}/api/conversations` + conversationScope(importId), {cache:'no-store'});
  if (!response.ok) {
    throw new Error('Failed to fetch conversations');
  }
  const result = await response.json();
  if (importId && result.import_id !== importId) {
    throw new Error('Sunucu bu aktarımı ayıramadı. DealFlow sunucusunu yeniden başlatın.');
  }
  return result;
}

export async function fetchConversationDetail(prospectId: string, importId?: string): Promise<ConversationDetail> {
  const response = await fetch(`${API_BASE}/api/conversations/${prospectId}` + conversationScope(importId), {cache:'no-store'});
  if (!response.ok) {
    throw new Error('Failed to fetch conversation detail');
  }
  return response.json();
}

export async function suggestIdea(id: string): Promise<{idea_id: string | null}> {
  const response = await fetch(API_BASE + '/api/conversations/' + id + '/suggest-idea', {method: 'POST'});
  if (!response.ok) throw new Error('Idea classification unavailable');
  return response.json();
}

export async function fetchDraft(prospectId: string): Promise<Draft> {
  const response = await fetch(`${API_BASE}/api/conversations/${prospectId}/draft`);
  if (!response.ok) {
    throw new Error('No draft available');
  }
  return response.json();
}

export async function fetchSyncStatus(): Promise<SyncStatus> {
  const response = await fetch(`${API_BASE}/api/sync/status`);
  if (!response.ok) {
    throw new Error('Failed to fetch sync status');
  }
  return response.json();
}

export async function fetchFailedSyncs(): Promise<FailedSyncsResponse> {
  const response = await fetch(`${API_BASE}/api/failed-syncs`);
  if (!response.ok) {
    throw new Error('Failed to fetch failed syncs');
  }
  return response.json();
}

export async function retryFailedSync(id: string): Promise<RetryFailedSyncResponse> {
  const response = await fetch(`${API_BASE}/api/failed-syncs/${id}/retry`, {
    method: 'POST',
  });
  if (!response.ok) {
    throw new Error('Failed to retry sync');
  }
  return response.json();
}

export interface ReclassifyResponse {
  prospect_id: string;
  old_idea_id: string;
  new_idea_id: string;
}

export async function reclassifyConversation(prospectId: string, ideaId: string): Promise<ReclassifyResponse> {
  const response = await fetch(`${API_BASE}/api/conversations/${prospectId}/reclassify`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ idea_id: ideaId }),
  });
  if (!response.ok) {
    const err = await response.json();
    throw new Error(err.error || 'Failed to reclassify conversation');
  }
  return response.json();
}

// Ideas API

export interface Idea {
  id: string;
  name: string;
  status: 'active' | 'archived';
  hypothesis: string;
  created_at: string;
  updated_at: string;
  archived_at: string | null;
}

export interface IdeasResponse {
  ideas: Idea[];
  total: number;
}

export interface PlaybookConfig {
  problem_hypothesis: string;
  target_industries: string[];
  job_titles: string[];
  company_size: string;
  geography: string;
  qualification_criteria: string[];
  discovery_questions: string[];
  required_evidence: string[];
  invitation_guidelines: string;
  invitation_note_max_chars: number;
  language: string;
  tone: string;
  disqualification_criteria: string[];
  success_criteria: string[];
}

export interface PlaybookResponse {
  idea_id: string;
  version: number | null;
  config: PlaybookConfig;
}

export async function fetchIdeas(): Promise<IdeasResponse> {
  const response = await fetch(`${API_BASE}/api/ideas`);
  if (!response.ok) {
    throw new Error('Failed to fetch ideas');
  }
  return response.json();
}

export async function createIdea(name: string, hypothesis: string = ''): Promise<{ id: string; idea: Idea }> {
  const response = await fetch(`${API_BASE}/api/ideas`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ name, hypothesis }),
  });
  if (!response.ok) {
    const error = await response.json();
    throw new Error(error.error || 'Failed to create idea');
  }
  return response.json();
}

export async function updateIdea(id: string, name?: string, hypothesis?: string): Promise<{ id: string; idea: Idea }> {
  const response = await fetch(`${API_BASE}/api/ideas/${id}`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ name, hypothesis }),
  });
  if (!response.ok) {
    const error = await response.json();
    throw new Error(error.error || 'Failed to update idea');
  }
  return response.json();
}

export async function archiveIdea(id: string): Promise<{ id: string; idea: Idea }> {
  const response = await fetch(`${API_BASE}/api/ideas/${id}/archive`, {
    method: 'POST',
  });
  if (!response.ok) {
    const error = await response.json();
    throw new Error(error.error || 'Failed to archive idea');
  }
  return response.json();
}

export async function fetchPlaybook(ideaId: string): Promise<PlaybookResponse> {
  const response = await fetch(`${API_BASE}/api/ideas/${ideaId}/playbook`);
  if (!response.ok) {
    throw new Error('Failed to fetch playbook');
  }
  return response.json();
}

// Prospects API

export interface Prospect {
  prospect_id: string;
  person_name: string | null;
  person_title: string | null;
  idea_name: string;
  organization_name: string;
  state: string;
  do_not_contact: boolean;
  person_linkedin_url: string | null;
  fit_score: number | null;
  icp_score: number | null;
  business_need_score: number | null;
  recency_score: number | null;
  signal_strength_score: number | null;
  message_count: number;
}

export interface ProspectsResponse {
  prospects: Prospect[];
  total: number;
}

export interface ProspectDetail {
  prospect_id: string;
  person_name: string | null;
  person_title: string | null;
  person_email: string | null;
  person_linkedin_url: string | null;
  idea_name: string;
  organization_name: string;
  state: string;
  do_not_contact: boolean;
  dnc_reason: string | null;
  fit_score: number | null;
  icp_score: number | null;
  business_need_score: number | null;
  recency_score: number | null;
  signal_strength_score: number | null;
  rationale: string | null;
  review_reason: string | null;
  messages: Message[];
}

export interface ProspectsListParams {
  idea_id?: string;
  state?: string;
  min_fit_score?: number;
}

export async function fetchProspects(params: ProspectsListParams = {}): Promise<ProspectsResponse> {
  const queryParams = new URLSearchParams();
  if (params.idea_id) queryParams.append('idea_id', params.idea_id);
  if (params.state) queryParams.append('state', params.state);
  if (params.min_fit_score !== undefined) queryParams.append('min_fit_score', String(params.min_fit_score));

  const url = queryParams.toString()
    ? `${API_BASE}/api/prospects?${queryParams.toString()}`
    : `${API_BASE}/api/prospects`;

  const response = await fetch(url);
  if (!response.ok) {
    throw new Error('Failed to fetch prospects');
  }
  return response.json();
}

export async function fetchProspectDetail(prospectId: string): Promise<ProspectDetail> {
  const response = await fetch(`${API_BASE}/api/prospects/${prospectId}`);
  if (!response.ok) {
    throw new Error('Failed to fetch prospect detail');
  }
  return response.json();
}

// Settings API (T12 / spec #26)

export interface ModelProviderSettings {
  provider: string;
  api_key: string;
  base_url: string;
  model: string;
}

export interface ExtensionConfig {
  selectors: Record<string, string>;
  version: number;
}

export interface Settings {
  model_provider: ModelProviderSettings;
  extension_config: ExtensionConfig;
  playbook_defaults: Record<string, unknown>;
}

export interface UpdateSettingsPayload {
  model_provider?: Partial<ModelProviderSettings>;
}

export async function fetchSettings(): Promise<Settings> {
  const response = await fetch(`${API_BASE}/api/settings`);
  if (!response.ok) {
    throw new Error('Failed to fetch settings');
  }
  return response.json();
}

export async function updateSettings(payload: UpdateSettingsPayload): Promise<{ success: boolean }> {
  const response = await fetch(`${API_BASE}/api/settings`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  if (!response.ok) {
    throw new Error('Failed to update settings');
  }
  return response.json();
}

export async function fetchExtensionConfig(): Promise<ExtensionConfig> {
  const response = await fetch(`${API_BASE}/api/settings/extension-config`);
  if (!response.ok) {
    throw new Error('Failed to fetch extension config');
  }
  return response.json();
}

export async function updateExtensionConfig(selectors: Record<string, string>): Promise<ExtensionConfig> {
  const response = await fetch(`${API_BASE}/api/settings/extension-config`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ selectors }),
  });
  if (!response.ok) {
    throw new Error('Failed to update extension config');
  }
  return response.json();
}

// Daily Run API (T6 / spec #26)

export type RunStatus = 'running' | 'completed' | 'stopped' | 'failed';

export interface DailyRun {
  id: string;
  started_at: string;
  ended_at: string | null;
  status: RunStatus;
  phase: string;
  stop_reason: string | null;
  read_count: number;
  write_count: number;
  unmatched_count: number;
}

export interface DailyRunsResponse {
  runs: DailyRun[];
  total: number;
}

export interface StagedDraft {
  conversation_url?: string | null;
  id: string;
  run_id: string;
  prospect_id: string;
  idea_id: string;
  content: string;
  language: string;
  draft_version: number;
  status: string;
  escalation_reason: string | null;
  person_name: string | null;
  person_linkedin_url: string | null;
  idea_name: string;
  prospect_state: string;
  created_at: string;
}

export interface LatestDailyRunResponse {
  run: DailyRun | null;
  drafts: StagedDraft[];
  approved?: StagedDraft[];
  escalated?: StagedDraft[];
}

export interface StartRunResponse {
  run: DailyRun;
}

export interface DraftDecisionResponse {
  id: string;
  status: string;
}

export async function fetchDailyRuns(): Promise<DailyRunsResponse> {
  const response = await fetch(`${API_BASE}/api/daily-runs`);
  if (!response.ok) {
    throw new Error('Failed to fetch daily runs');
  }
  return response.json();
}

export async function fetchLatestDailyRun(): Promise<LatestDailyRunResponse> {
  const response = await fetch(`${API_BASE}/api/daily-runs/latest`);
  if (!response.ok) {
    throw new Error('Failed to fetch latest daily run');
  }
  return response.json();
}

export async function startDailyRun(): Promise<StartRunResponse> {
  const response = await fetch(`${API_BASE}/api/daily-runs/start`, {
    method: 'POST',
  });
  if (!response.ok) {
    throw new Error('Failed to start daily run');
  }
  return response.json();
}

export async function approveSelected(ids: string[]): Promise<{ approved: string[]; blocked: { reason: string }[] }> {
  const response = await fetch(API_BASE + '/api/daily-runs/approve-selected', {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(ids),
  });
  if (!response.ok) throw new Error('Review queue changed. Refresh and retry.');
  return response.json();
}

export async function approveDraft(
  runId: string,
  draftId: string
): Promise<DraftDecisionResponse> {
  const response = await fetch(`${API_BASE}/api/daily-runs/${runId}/approve/${draftId}`, {
    method: 'POST',
  });
  if (!response.ok) {
    const err = await response.json();
    throw new Error(err.error || 'Failed to approve draft');
  }
  return response.json();
}

export async function rejectDraft(
  runId: string,
  draftId: string
): Promise<DraftDecisionResponse> {
  const response = await fetch(`${API_BASE}/api/daily-runs/${runId}/reject/${draftId}`, {
    method: 'POST',
  });
  if (!response.ok) {
    const err = await response.json();
    throw new Error(err.error || 'Failed to reject draft');
  }
  return response.json();
}

// Outreach Queue API (T10 / spec #26)

export interface OutreachQueueItem {
  prospect_id: string;
  idea_id: string;
  organization_id: string;
  person_id: string | null;
  state: string;
  rationale: string | null;
  idea_name: string;
  idea_hypothesis: string;
  organization_name: string;
  organization_industry: string | null;
  person_name: string | null;
  person_title: string | null;
  person_linkedin_url: string | null;
  do_not_contact: boolean;
  dnc_reason: string | null;
  outreach_id: string | null;
  note: string | null;
  char_count: number | null;
  language: string | null;
  sent_at: string | null;
  sent_by: string | null;
  accepted_at: string | null;
  accepted_by: string | null;
  acceptance_method: string | null;
  max_chars: number;
  playbook_language: string;
  guidelines: string;
  tone: string;
}

export interface OutreachQueueResponse {
  items: OutreachQueueItem[];
  total: number;
}

export interface SaveNoteResponse {
  prospect_id: string;
  note: string;
}

export interface SendResponse {
  prospect_id: string;
  state: string;
}

export interface AcceptResponse {
  prospect_id: string;
  state: string;
}

export async function fetchOutreachQueue(): Promise<OutreachQueueResponse> {
  const response = await fetch(`${API_BASE}/api/outreach-queue`);
  if (!response.ok) {
    throw new Error('Failed to fetch outreach queue');
  }
  return response.json();
}

export async function saveOutreachNote(
  prospectId: string,
  note: string,
  language: string = 'en'
): Promise<SaveNoteResponse> {
  const response = await fetch(`${API_BASE}/api/outreach-queue/${prospectId}/note`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ note, language }),
  });
  if (!response.ok) {
    const err = await response.json();
    throw new Error(err.error || 'Failed to save note');
  }
  return response.json();
}

export async function sendOutreach(prospectId: string): Promise<SendResponse> {
  const response = await fetch(`${API_BASE}/api/outreach-queue/${prospectId}/send`, {
    method: 'POST',
  });
  if (!response.ok) {
    const err = await response.json();
    throw new Error(err.error || 'Failed to send invitation');
  }
  return response.json();
}

export async function acceptOutreach(
  prospectId: string,
  acceptanceMethod: string = 'manual'
): Promise<AcceptResponse> {
  const response = await fetch(`${API_BASE}/api/outreach-queue/${prospectId}/accept`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ acceptance_method: acceptanceMethod }),
  });
  if (!response.ok) {
    const err = await response.json();
    throw new Error(err.error || 'Failed to record acceptance');
  }
  return response.json();
}

// Validation Insights API (T11 / spec #26)

export interface FunnelMetrics {
  researched_prospects: number;
  invitations_sent: number;
  accepted_connections: number;
  responses: number;
  discovery_conversations: number;
  commercial_signals: number;
}

export interface RateMetric {
  numerator: number;
  denominator: number;
  value: number | null;
}

export interface EvidenceSummary {
  by_class: Record<string, number>;
  by_category: Record<string, number>;
  quality: Record<string, number>;
}

export interface IdeaMetrics {
  idea_id: string;
  idea_name: string;
  status: string;
  hypothesis: string;
  problem_hypothesis: string;
  funnel: FunnelMetrics;
  rates: Record<string, RateMetric>;
  sample_size: number;
  hypothesis_status: string;
  hypothesis_support: { support: number; contradict: number; undetermined: number; total: number };
  evidence: EvidenceSummary;
}

export interface MetricsResponse {
  ideas: IdeaMetrics[];
}

export interface EvidenceRow {
  id: string;
  prospect_id: string;
  class: string;
  claim: string;
  source: string;
  confidence: string;
  extraction_method: string;
  supports_hypothesis: number | null;
  category: string;
  created_at: string;
  idea_id: string;
  idea_name: string;
}

export interface EvidenceListResponse {
  evidence: EvidenceRow[];
  total: number;
}

export interface HypothesisSummary {
  idea_id: string;
  idea_name: string;
  support: number;
  contradict: number;
  undetermined: number;
  total: number;
}

export interface HypothesesResponse {
  hypotheses: HypothesisSummary[];
}

export async function fetchMetrics(): Promise<MetricsResponse> {
  const response = await fetch(`${API_BASE}/api/metrics`);
  if (!response.ok) {
    throw new Error('Failed to fetch metrics');
  }
  return response.json();
}

export async function fetchEvidence(
  filters: { idea_id?: string; class?: string; category?: string } = {}
): Promise<EvidenceListResponse> {
  const params = new URLSearchParams();
  if (filters.idea_id) params.append('idea_id', filters.idea_id);
  if (filters.class) params.append('class', filters.class);
  if (filters.category) params.append('category', filters.category);

  const url = params.toString()
    ? `${API_BASE}/api/evidence?${params.toString()}`
    : `${API_BASE}/api/evidence`;

  const response = await fetch(url);
  if (!response.ok) {
    throw new Error('Failed to fetch evidence');
  }
  return response.json();
}

export async function fetchHypotheses(): Promise<HypothesesResponse> {
  const response = await fetch(`${API_BASE}/api/hypotheses`);
  if (!response.ok) {
    throw new Error('Failed to fetch hypotheses');
  }
  return response.json();
}
