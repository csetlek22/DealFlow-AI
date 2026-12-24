export interface Conversation {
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
  id: string;
  direction: 'inbound' | 'outbound';
  content: string;
  authored_by: string;
  source: string;
  created_at: string;
}

export interface ConversationDetail {
  prospect_id: string;
  person_name: string | null;
  person_title: string | null;
  idea_name: string;
  organization_name: string;
  state: string;
  do_not_contact: boolean;
  person_linkedin_url: string | null;
  messages: Message[];
}

export interface Draft {
  prospect_id: string;
  id: string;
  content: string;
  created_at: string;
}

export interface SyncStatus {
  last_synced_at: string | null;
  conversation_count: number;
}

const API_BASE = 'http://localhost:8000';

export async function fetchConversations(): Promise<ConversationsResponse> {
  const response = await fetch(`${API_BASE}/api/conversations`);
  if (!response.ok) {
    throw new Error('Failed to fetch conversations');
  }
  return response.json();
}

export async function fetchConversationDetail(prospectId: string): Promise<ConversationDetail> {
  const response = await fetch(`${API_BASE}/api/conversations/${prospectId}`);
  if (!response.ok) {
    throw new Error('Failed to fetch conversation detail');
  }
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
